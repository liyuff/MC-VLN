"""Small on-disk fixtures for saved expert frames and model decisions."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import replay


def write(file, *rows):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def pose(x):
    return dict(x=x, y=5, z=0, yaw=-90, pitch=0)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.dataset, self.runs = root / "dataset", root / "api_runs"
        self.run_id = "daily/test"
        self.folder = self.runs / self.run_id
        self.index = dict(episode_id="episode_000002", capture_id="capture_000007",
                          world_id="world_000003", route_id="route_000004")
        self.id = self.index["episode_id"]

    def recording(self):
        write(self.dataset / "index.jsonl", self.index)
        write(self.dataset / "worlds/world_000003/manifest.json", {"seed": 42})
        route = self.dataset / "routes/route_000004"
        write(route / "route.json", {"path_world": [[0, 5, 0], [1, 5, 0]]})
        write(route / "instruction.json", dict(text="Go.", sentences=[dict(path_span=[0, 1])]))
        cap = self.dataset / "captures/capture_000007"
        write(cap / "alignment.json", dict(frame_count=2, sentences=[dict(frame_span=[0, 2])]))
        write(cap / "validation.json", {"landmark_quality": {"review_event_ids": ["ev3"]}})
        write(cap / "states.jsonl", *(dict(frame_id=i, pose=pose(i)) for i in range(2)))
        write(cap / "actions.jsonl", dict(from_frame_id=0, to_frame_id=1,
                                         action=dict(forward=1, jump=1, camera=[0, -10])))
        (cap / "frames").mkdir()
        (cap / "frames/000001.png").touch()
        return cap

    def test_episode_uses_index_and_outgoing_action(self):
        self.assertEqual(replay.episodes(self.dataset), [])
        cap = self.recording()
        self.assertEqual(replay.episodes(self.dataset)[0]["id"], self.id)
        data = replay.episode(self.dataset, self.id)
        self.assertEqual(data["manifest"]["seed"], 42)
        self.assertEqual(data["instruction"]["text"], "Go.")
        self.assertEqual(data["alignment"]["sentences"][0]["frame_span"], [0, 2])
        first, last = data["frames"]
        self.assertIn("jump", first["action"])
        self.assertIn("-10", first["action"])
        self.assertEqual(last, dict(position=[1, 5, 0], yaw=-90, action="结束"))
        self.assertEqual(replay.image_path(self.dataset, "episode", self.id, 1), cap / "frames/000001.png")
        with self.assertRaises(FileNotFoundError):
            replay.image_path(self.dataset, "episode", self.id, 0)
        write(cap / "actions.jsonl")
        with self.assertRaises(ValueError):
            replay.episode(self.dataset, self.id)
        ref = replay.reference(self.dataset, self.id)
        self.assertEqual(ref, {key: data[key] for key in ("manifest", "route", "instruction")})

    def test_decisions_match_observation_before_motion(self):
        self.assertEqual(replay.runs(self.runs), [])
        summary = dict(episode=self.id, model="test", scored=True, success=False, ending="budget",
                       calls=1, sim_steps=2, final_distance=5.1)
        write(self.folder / "summary.json", summary)
        write(self.runs / "in-progress/summary.json")
        write(self.folder / "trajectory.jsonl", *(dict(sim_step=i, pose=pose(i), forward=int(i > 0))
                                                   for i in range(3)))
        write(self.folder / "decisions.jsonl", dict(step=1, sim_step=0, action="forward", ticks=2,
                                                   elapsed_ms=15, jpeg="private", api_key="secret"))
        for name in ("step_000001.jpg", "final.jpg"):
            (self.folder / name).touch()
        self.assertEqual(replay.runs(self.runs), [dict(id=self.run_id, episode_id=self.id, model="test",
                                                      scored=True, success=False, reason="budget")])
        result = replay.run(self.runs, self.run_id)
        self.assertEqual(result["summary"], summary)
        steps = result["steps"]
        self.assertEqual([s["image"] for s in steps], [True, False, True])
        self.assertEqual(steps[0]["detail"]["ticks"], 2)
        self.assertNotIn("secret", str(result))
        self.assertNotIn("private", str(result))
        self.assertEqual(steps[1]["action"], "forward")
        self.assertEqual(steps[2]["position"], [2, 5, 0])
        for index, name in [(0, "step_000001.jpg"), (2, "final.jpg")]:
            self.assertEqual(replay.image_path(self.runs, "run", self.run_id, index), self.folder / name)
        with self.assertRaises(FileNotFoundError):
            replay.image_path(self.runs, "run", self.run_id, 1)

    def test_unscored_error_without_trajectory(self):
        write(self.folder / "summary.json", dict(episode=self.id, ending="error", scored=False,
                                                 success=None, error="ValueError", MCVLN_API_KEY="private"))
        result = replay.run(self.runs, self.run_id)
        self.assertIsNone(result["success"])
        self.assertEqual(result["steps"], [])
        self.assertNotIn("private", str(result))
        write(self.folder / "trajectory.jsonl", dict(sim_step=0, pose=pose(0)))
        self.assertEqual(len(replay.run(self.runs, self.run_id)["steps"]), 1)

    def test_reject_untrusted_ids(self):
        for name in ("", ".", "..", "a/../b", "/abs", "C:/abs", r"..\data"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                replay.run(self.runs, name)
        with self.assertRaises(ValueError):
            replay.image_path(self.dataset, "episode", self.id, -1)
        write(self.dataset / "index.jsonl", dict(self.index, capture_id="../../other"))
        with self.assertRaises(ValueError):
            replay.episodes(self.dataset)

    def test_frame_lookups_reuse_metadata_until_file_changes(self):
        cap = self.recording()
        (cap / "frames/000000.png").touch()
        index = self.dataset / "index.jsonl"
        decisions = self.folder / "decisions.jsonl"
        write(self.folder / "summary.json", dict(episode=self.id, sim_steps=3))
        first = dict(step=1, sim_step=0, action="forward", ticks=1)
        write(decisions, first)
        for n in (1, 2):
            (self.folder / f"step_{n:06d}.jpg").touch()
        with patch.object(replay, "_rows", wraps=replay._rows) as rows:
            for i in (0, 1):
                replay.image_path(self.dataset, "episode", self.id, i)
                replay.image_path(self.runs, "run", self.run_id, 0)
            self.assertEqual(rows.call_count, 2)
            # Same-size index edit, and an appended decision.
            stamp = index.stat().st_mtime_ns + 2_000_000_000
            write(index, dict(self.index, capture_id="capture_000008"))
            os.utime(index, ns=(stamp, stamp))
            write(decisions, first, dict(step=2, sim_step=1, action="stop", ticks=0))
            with self.assertRaises(FileNotFoundError):
                replay.image_path(self.dataset, "episode", self.id, 1)
            image = replay.image_path(self.runs, "run", self.run_id, 1)
            self.assertEqual(image.name, "step_000002.jpg")
            self.assertEqual(rows.call_count, 4)

    def test_image_link_cannot_leave_root(self):
        write(self.dataset / "index.jsonl", self.index)
        with self.assertRaises(FileNotFoundError):
            replay.image_path(self.dataset, "episode", self.id, 0)
        link = self.dataset / "captures/capture_000007/frames"
        link.parent.mkdir(parents=True)
        outside = self.dataset.parent / "outside"
        outside.mkdir()
        (outside / "000000.png").touch()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            replay.image_path(self.dataset, "episode", self.id, 0)
