"""Offline checks of the integrated Studio. Never load a game or a model client."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from . import batches, replay
from .export import export_batch
from .scene import build_scene, SceneCache
from .server import _preview_path, Server, workspace_id

try:
    import numpy as np
except ImportError:
    np = None


def save(file, *records):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(d) + "\n" for d in records), encoding="utf-8")


class StudioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.stage = self.root / "staging"
        self.world = self.stage / "project/map_42"
        self.batch = self.world / "routes/batch_000001"
        save(self.world / "manifest.json", {"seed": 42})
        save(self.batch / "routes.json", {"routes": [{"route_id": "r1"}]})
        save(self.batch / "instructions/instructions.json", {"routes": [{"route_id": "r1"}]})
        (self.batch / ".complete").touch()
        self.id = batches.list_batches(self.stage)[0]["id"]

    def test_export_preserves_hashes_and_limits_scope(self):
        save(self.batch / "generation_report.json", {"actual": True})
        save(self.batch / "instruction_versions/version_000001/instructions.json",
             {"config": {"map_dir": "local"}, "routes": [{"route_id": "r1", "text": "New"}]})
        (self.batch / "instruction_versions/version_000001/.complete").touch()
        save(self.world / "routes/batch_000002/routes.json", {"routes": []})
        save(self.world / "secrets.json", {"secret": "not part of the bundle"})
        save(self.world / "world/region/extra.json", {"private": True})
        region = self.world / "world/region/r.-1.7.mca"
        region.write_bytes(b"region")
        save(self.world / "world/region/r.2.1.mca.bak", {})
        version = next(b for b in batches.list_batches(self.stage) if b["version"] != "original")
        with ZipFile(BytesIO(export_batch(self.stage, version["id"]))) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len(z.namelist()), 8)
            self.assertIn("map_42/world/region/r.-1.7.mca", z.namelist())
            self.assertTrue(all(n.startswith("map_42/") and ".." not in n for n in z.namelist()))
            self.assertFalse(any("secrets" in n or "batch_000002" in n or n.endswith(".bak") for n in z.namelist()))
            for n in z.namelist():
                self.assertEqual(z.read(n), (self.world.parent / n).read_bytes())
            z.extractall(self.root / "received")
        rows = batches.list_batches(self.root / "received")
        self.assertEqual({r["version"] for r in rows}, {"original", "version_000001"})
        with ZipFile(BytesIO(export_batch(self.stage, self.id))) as z:
            self.assertFalse(any("version_" in n for n in z.namelist()))

    def test_export_incomplete_and_unsafe_requests(self):
        for bad in ("../map_42", self.id + "/..", "", "C:/temp"):
            with self.assertRaises(ValueError):
                export_batch(self.stage, bad)
            with self.assertRaises(ValueError):
                SceneCache().get(self.stage, bad)
        (self.batch / ".complete").unlink()
        with self.assertRaises(ValueError):
            export_batch(self.stage, self.id)
        with self.assertRaises(ValueError):
            SceneCache().get(self.stage, self.id)

    def test_export_excludes_redirected_region(self):
        elsewhere = self.root / "other"
        elsewhere.mkdir()
        (elsewhere / "r.0.1.mca").touch()
        region = self.world / "world/region"
        region.parent.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(elsewhere), str(region))
            self.addCleanup(region.rmdir)
        else:
            region.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(ValueError):
            export_batch(self.stage, self.id)

    def test_scene_cache_reloads_when_version_changes(self):
        voxels = self.world / "voxels.npz"
        voxels.write_bytes(b"one")
        cache = SceneCache()
        with patch("dev_ui.scene.build_scene", side_effect=[b"one", b"two"]) as build:
            self.assertEqual(cache.get(self.stage, self.id), b"one")
            self.assertEqual(cache.get(self.stage, self.id), b"one")
            voxels.write_bytes(b"second")
            self.assertEqual(cache.get(self.stage, self.id), b"two")
            self.assertEqual(build.call_count, 2)
        voxels.unlink()
        with self.assertRaises(FileNotFoundError):
            cache.get(self.stage, self.id)

    @unittest.skipIf(np is None, "NumPy required to build a mesh")
    def test_voxel_format_and_internal_occlusion(self):
        path = self.world / "voxels.npz"
        grid = np.zeros((4, 3, 3), dtype=np.uint16)
        grid[1:3, 1, 1] = 1
        np.savez(path, grid=grid, origin=[-4, 4, -2], palette=["minecraft:air", "minecraft:stone"])
        blob = build_scene(path)
        self.assertEqual(struct.unpack_from("<4sI", blob), (b"VX01", 10))
        self.assertEqual(len(blob), 8 + 10 * 12)
        self.assertEqual(struct.unpack_from("<hhh", blob, 8), (-3, 5, -1))
        self.assertEqual(list(self.world.glob("*.bin")), [])

    @unittest.skipIf(np is None, "NumPy required to check a mesh")
    def test_scene_rejects_bad_bundle_or_unsafe_coordinates(self):
        path = self.world / "voxels.npz"
        grid = np.ones((2, 2, 2), dtype=np.int16)
        path.write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            build_scene(path)
        for bad, origin in ((grid * -1, [0]*3), (grid * 2, [0]*3), (grid.astype(object), [0]*3),
                            (grid, [65536, 0, 1]), (grid[0], [0]*3), (grid * 0, [0]*3)):
            with self.subTest(shape=bad.shape, origin=origin), self.assertRaises(ValueError):
                np.savez(path, grid=bad, origin=origin, palette=["minecraft:air", "minecraft:stone"])
                build_scene(path)

    def test_camera_does_not_edit_the_route(self):
        route = {"path_world": [[i, 5, 0] for i in range(9)], "obstacles": []}
        old = json.dumps(route)
        path = _preview_path(route)
        self.assertEqual(len(path), 9)
        self.assertEqual(list(path[0]), [0, 5, 0])
        self.assertEqual(old, json.dumps(route))
        self.assertIsNone(_preview_path({"path_world": []}))


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "experiments"
        self.exp = self.archive / "B-resume"
        self.trial = self.exp / "trial"
        self.id = "B-resume/trial"
        self.summary = dict(scored=True, valid=True, simulation_steps=1, decisions=1, ending="stop")
        self.stats = dict(self.summary, sr=0, ne=8.5, osr=1, rar=0.6, headers={"key": "private"})
        self.session = dict(world_id="map_7", route_id="r1", steps=1, episode="e", model="old",
                            memory_mode="decision4", batch_id="batch", api_key="secret",
                            instruction_sha256=sha256(b"Go.").hexdigest())
        self.route = dict(world_id="map_7", route_id="r1", path_world=[[0, 5, 0], [1, 5, 0]])
        self.text = dict(world_id="map_7", route_id="r1", text="Go.")
        save(self.exp / "task/route.json", self.route)
        save(self.exp / "task/instruction.json", self.text)
        save(self.trial / "session.json", self.session)
        save(self.trial / "summary.json", self.summary)
        save(self.trial / "metrics.json", self.stats)
        save(self.trial / "decisions.jsonl", dict(step=1, sim_step=0, action="W", action_sim_step=0))
        save(self.trial / "trajectory.jsonl",
             *(dict(sim_step=i, pose=dict(x=i, y=5, z=0, yaw=90)) for i in (0, 1)))
        (self.trial / "step_000001.jpg").write_bytes(b"first")
        (self.trial / "final.jpg").write_bytes(b"last")

    def load(self):
        return replay.run(self.archive, self.id)

    def test_split_score_and_images_without_recomputing(self):
        result = self.load()
        self.assertIs(result["success"], False)
        self.assertEqual(result["summary"]["score_source"], "metrics.sr")
        self.assertEqual(result["summary"]["ne"], 8.5)
        self.assertEqual(result["model"], "old")
        self.assertEqual(result["steps"][0]["detail"]["action_sim_step"], 0)
        self.assertEqual(result["reference_source"], "task")
        self.assertNotIn("private", str(result))
        self.assertNotIn("secret", str(result))
        self.assertEqual(replay.image_path(self.archive, "run", self.id, 1).name, "final.jpg")
        self.assertEqual(replay.image_path(self.archive, "run", self.id, 0).name, "step_000001.jpg")
        save(self.trial / "summary.json", dict(self.summary, sr=1))
        self.assertTrue(self.load()["success"])
        self.assertNotIn("ne", self.load()["summary"])

    def test_stale_scores_and_pauses_are_not_scored_as_failures(self):
        for key, value in (("scored", False), ("valid", False), ("simulation_steps", 4),
                           ("decisions", 8), ("ending", "budget"), ("model", "alien")):
            with self.subTest(key=key):
                save(self.trial / "metrics.json", dict(self.stats, **{key: value}))
                self.assertIsNone(self.load()["success"])
        save(self.trial / "metrics.json", self.stats)
        for override in (dict(scored=False, ending="manual_pause"), dict(valid=False, success=True)):
            save(self.trial / "summary.json", {**self.summary, **override})
            self.assertFalse(self.load()["scored"])
            self.assertIsNone(self.load()["success"])

    def test_reuse_only_identical_outbound_and_session(self):
        sibling = self.archive / "A-original"
        save(sibling / "trial/session.json", self.session)
        world = sibling / "map_7"
        save(world / "manifest.json", {"seed": 7})
        path = world / "routes/batch_000001/routes.json"
        save(path, dict(routes=[self.route]))
        self.assertEqual(self.load()["manifest"], {"seed": 7})
        save(path, dict(routes=[dict(self.route, path_world=[[2, 5, 0], [1, 5, 0]])]))
        self.assertNotIn("manifest", self.load())
        save(path, dict(routes=[self.route]))
        save(sibling / "trial/session.json", dict(self.session, batch_id="another"))
        self.assertNotIn("manifest", self.load())
        save(self.exp / "task/instruction.json", dict(self.text, text="Wrong."))
        self.assertNotIn("route", self.load())

    def test_archive_discovery_is_opt_in_shallow_and_isolated(self):
        dataset, stage, output = (self.root / s for s in ("data", "stage", "runs"))
        save(self.archive / "unrelated/summary.json", self.summary)
        with Server(0, dataset, stage, output) as normal:
            self.assertEqual(normal.get("/api/runs", ""), [])
            with self.assertRaises(ValueError):
                normal.run_location("history:" + self.id)
        self.assertNotEqual(workspace_id(dataset, stage, output), workspace_id(dataset, stage, output, self.archive))
        with Server(0, dataset, stage, output, self.archive) as server:
            rows = server.get("/api/runs", "")
            self.assertEqual([r["id"] for r in rows], ["history:" + self.id])
            self.assertTrue(rows[0]["archived"])
            result = server.get("/api/run", rows[0]["id"])
            self.assertEqual(result["id"], rows[0]["id"])
            self.assertEqual(result["route"], self.route)
            self.assertEqual(server.commands.runs, output)
            for bad in ("../trial", "A/trial/../trial", "unrelated", r"..\trial", "B-resume/other"):
                with self.assertRaises(ValueError):
                    server.run_location("history:" + bad)
        for folder in (stage, output, dataset, output / "bad", self.root):
            with self.assertRaises(ValueError):
                Server(0, dataset, stage, output, folder)
