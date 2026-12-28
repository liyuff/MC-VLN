"""Tiny split-dataset fixtures. Only the Minecraft save decoder is stubbed."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from capture import CaptureConfig, Observation, Pose, RouteFollower, capture_from_data
from .validation import world_geometry
from .validation import verify_capture
from . import WorldPreflight, build_dataset, load_sample, verify_dataset


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class FrameIntegrityTests(unittest.TestCase):
    def test_ordered_parallel_digest_and_invalid_frames(self):
        from .validation import _frame_digest
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            expected = hashlib.sha256()
            for i in range(71):
                name = folder / f"{i:06d}.png"
                Image.new("RGB", (8, 6), (50, 90, i)).save(name)
                expected.update(hashlib.sha256(name.read_bytes()).digest())
            for cpus in (1, 4):
                with self.subTest(cpus=cpus), patch("os.cpu_count", return_value=cpus):
                    self.assertEqual(_frame_digest(folder, 71, 8, 6), expected.hexdigest())
            Image.new("RGB", (6, 8)).save(folder / "000064.png")
            with self.assertRaisesRegex(ValueError, "Invalid image 64"):
                _frame_digest(folder, 71, 8, 6)
            (folder / "000064.png").write_bytes((folder / "000001.png").read_bytes()[:41])
            with self.assertRaises(OSError):
                _frame_digest(folder, 71, 8, 6)


class TinyBackend:
    def describe(self):
        return {"name": "fixture", "render_size": [8, 6], "world_source": "/old/world"}

    def observe(self, action=None):
        image = Image.new("RGB", (8, 6), (self.step_id, 20, 30))
        pose = Pose(*self.path[self.step_id], -90, 0)
        return Observation(image, pose, self.step_id, executed_action=action)

    def reset_route(self, route, **kwargs):
        self.path = route["path_world"]
        self.step_id = 0
        return self.observe()

    def step(self, action):
        self.step_id += 1
        return self.observe(action)


class DatasetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "dataset"
        self.map_dir = self.make_world("map_a", 42)
        decoder = patch("dataset_tools.validation.verify_world",
                        side_effect=lambda path, wid: world_geometry(read(path / "manifest.json")))
        decoder.start()
        self.addCleanup(decoder.stop)

    def make_world(self, name, seed):
        folder = self.root / name
        (folder / "world/region").mkdir(parents=True)
        (folder / "world/level.dat").write_bytes(str(seed).encode())
        (folder / "world/region/r.0.0.mca").write_bytes(b"region")
        (folder / "voxels.npz").write_bytes(b"fixture")
        write(folder / "manifest.json", {
            "seed": seed, "topology": "plaza_grid", "world": {"feet_y": 5,
                "bounds": {"min": [0, 0, 0], "size": [3, 16, 2]}}, "road_network": {},
            "files": {"world_dir": "world", "voxels_path": "voxels.npz"},
        })
        return folder

    @staticmethod
    def example(folder, lane=0):
        ids = dict(world_id=folder.name, route_id=f"r{lane}")
        route = dict(ids, num_steps=2, anchor_ids=["a", "b", "c"], edge_distances=[1, 1],
                     start_anchor_id="a", goal_anchor_id="c", road_segment_ids=["a-b", "b-c"],
                     path_grid=[[i, lane] for i in range(3)], path_world=[[i, 5, lane] for i in range(3)])
        events = [dict(event_id=str(i), type="FOLLOW", route_index=i, path_span=[i, i+1],
                       metadata={"edge_index": i}) for i in range(2)]
        sentences = [dict(sentence_id=str(i), event_ids=[str(i)], event_span=[i, i+1],
                          path_span=[i, i+1], char_span=[4*i, 4*i+3], text="Go.") for i in range(2)]
        inst = dict(ids, language="en", variant_id=0, instruction_id=f"{folder.name}/r{lane}/v000",
                    text="Go. Go.", sentences=sentences)
        return route, dict(ids, events=events, instructions=[inst])

    def legacy_batch(self, folder, batch="capture", color=0):
        """Model one completed pre-migration input, independent of the new writer."""
        src = folder / batch
        item = src / "r0"
        (item / "frames").mkdir(parents=True)
        config = CaptureConfig(folder, output_dir=src, render_width=8, render_height=6)
        route, prompts = self.example(folder)
        follower = RouteFollower(route["path_world"], config)
        with (item / "states.jsonl").open("w", encoding="utf-8") as states, \
                (item / "actions.jsonl").open("w", encoding="utf-8") as actions:
            for i, point in enumerate(route["path_world"]):
                pose = Pose(*point, -90, 0)
                decision = follower.update(pose, i)
                filename = f"frames/{i:06d}.png"
                Image.new("RGB", (8, 6), (color, 0, i)).save(item / filename)
                state = dict(frame_id=i, sim_step=i, image_path=filename, pose=pose.to_dict(), game_tick=None,
                             terminated=False, truncated=False, progress=decision.to_dict())
                print(json.dumps(state), file=states)
                if not decision.done:
                    transition = dict(step_id=i, from_frame_id=i, to_frame_id=i+1, repeat=1, action=decision.action)
                    print(json.dumps(transition), file=actions)
        summary = dict(world_id=folder.name, route_id="r0", status="completed", num_frames=3,
                       num_actions=2, reason="route_finished",
                       instruction_ids=[prompts["instructions"][0]["instruction_id"]])
        write(item / "episode.json", dict(
            summary, schema_version=1, capture_id=f"{folder.name}/r0", config=config.to_dict(),
            route=route, instructions=prompts["instructions"], events=prompts["events"],
            alignment=follower.alignment(prompts["events"], 3), backend=TinyBackend().describe(),
            frames_dir="frames", states_path="states.jsonl", actions_path="actions.jsonl",
            transition_convention="frame_t -- action_t --> frame_t+1",
            time_convention={"unit": "environment_step", "ticks_per_step": None},
            coordinate_convention={"position": "player_feet_xyz", "angles": "degrees",
                                   "camera_order": ["pitch", "yaw"], "route_offset": [0, 0, 0]},
        ))
        write(src / "index.json", dict(schema_version=1, num_routes=1, num_completed=1, num_failed=0,
                                      episodes=[dict(summary, episode_path="r0/episode.json")]))
        return src

    def test_capture_writes_shared_world_and_portable_samples(self):
        routes, prompts = zip(*(self.example(self.map_dir, lane) for lane in (0, 1)))
        config = CaptureConfig(self.map_dir, output_dir=self.output, render_width=8, render_height=6)
        result = capture_from_data(routes, {"routes": prompts}, config, backend=TinyBackend())
        self.assertEqual(result.index_path, self.output / "index.jsonl")
        self.assertEqual(result.num_completed, 2)
        self.assertEqual({p.name for p in self.output.iterdir()},
                         {"worlds", "routes", "captures", "splits", "index.jsonl"})
        self.assertFalse(list(self.output.rglob("episode.json")))
        self.assertFalse(list(self.output.rglob("walkable_map.json")))
        moved = self.output.rename(self.root / "moved")
        verify_dataset(moved)
        index = rows(moved / "index.jsonl")
        self.assertEqual([r["episode_id"] for r in index], ["episode_000001", "episode_000002"])
        self.assertEqual(len({r["world_id"] for r in index}), 1)
        self.assertEqual(len({r["route_id"] for r in index}), 2)
        self.assertEqual(len({r["capture_id"] for r in index}), 2)
        sample = load_sample(moved, "episode_000001")
        self.assertEqual(sample["index"], index[0])
        self.assertEqual(sample["instruction"]["text"], "Go. Go.")
        self.assertEqual(sample["route"]["path_world"], routes[0]["path_world"])
        self.assertEqual([s["frame_span"] for s in sample["alignment"]["sentences"]], [[0, 1], [1, 3]])
        self.assertEqual(sample["capture"]["num_frames"], 3)
        self.assertEqual(sample["capture"]["num_actions"], 2)
        self.assertTrue((sample["capture_dir"] / "frames/000002.png").is_file())
        self.assertTrue((sample["world_dir"] / "save/level.dat").is_file())
        self.assertEqual(read(sample["world_dir"] / "manifest.json")["files"]["world_dir"], "save")
        self.assertEqual(read(self.map_dir / "manifest.json")["files"]["world_dir"], "world")

    def test_legacy_grid_is_ignored_and_never_republished(self):
        path = self.map_dir / "walkable_map.json"
        path.write_bytes(b"stale")
        self.live_batch("dataset", self.map_dir)
        sample = load_sample(self.output, "episode_000001")
        self.assertFalse((sample["world_dir"] / "walkable_map.json").exists())
        self.assertEqual(path.read_bytes(), b"stale")
        self.assertEqual(verify_dataset(self.output)["episodes"], 1)

    def test_reject_path_through_declared_footprint(self):
        self.live_batch("dataset", self.map_dir)
        sample = load_sample(self.output, "episode_000001")
        path = sample["world_dir"] / "manifest.json"
        data = read(path)
        data["buildings"] = [dict(footprint_xz=dict(min=[1, 0], max=[1, 0]))]
        write(path, data)
        with self.assertRaisesRegex(ValueError, "Invalid route point 1"):
            verify_dataset(self.output)

    def test_load_rejects_changed_references_before_rollout(self):
        self.live_batch("dataset", self.map_dir)
        sample = load_sample(self.output, "episode_000001")
        for folder, filename in (("route_dir", "route.json"), ("route_dir", "instruction.json"),
                                 ("world_dir", "manifest.json"), ("capture_dir", "alignment.json")):
            path = sample[folder] / filename
            original = path.read_bytes()
            with self.subTest(name=filename):
                try:
                    path.write_bytes(original + b" ")
                    with self.assertRaisesRegex(ValueError, filename):
                        load_sample(self.output, "episode_000001")
                    with self.assertRaisesRegex(ValueError, "Validation report mismatch"):
                        verify_dataset(self.output)
                finally:
                    path.write_bytes(original)

    def test_legacy_load_replays_validation_and_does_not_rewrite_reports(self):
        self.live_batch("dataset", self.map_dir)
        sample = load_sample(self.output, "episode_000001")
        cap = sample["capture_dir"]
        data = sample["capture"]
        data.pop("reference_version")
        write(cap / "capture.json", data)
        old = verify_capture(self.output, sample["index"])
        self.assertNotIn("route.json", old["sha256"])
        write(cap / "validation.json", old)
        self.assertEqual(load_sample(self.output, "episode_000001")["capture"], data)
        self.assertEqual(read(cap / "validation.json"), old)
        prompt = sample["instruction"]
        prompt["text"] = "Wrong."
        write(sample["route_dir"] / "instruction.json", prompt)
        with self.assertRaisesRegex(ValueError, "Instruction text mismatch"):
            load_sample(self.output, "episode_000001")

    def test_batch_preflight_reuses_only_identical_selected_worlds(self):
        other = self.make_world("map_b", 43)
        batches = [self.legacy_batch(self.map_dir), self.legacy_batch(other),
                   self.legacy_batch(self.map_dir, "another", color=128)]
        build_dataset([self.map_dir, other, self.map_dir], self.output, capture_dirs=batches)
        first, second, third = ("episode_000001", "episode_000002", "episode_000003")
        from . import validation
        with patch.object(validation, "verify_world", wraps=validation.verify_world) as verify:
            preflight = WorldPreflight.prepare(self.output, [first, third])
            for eid in first, third:
                data = load_sample(self.output, eid, preflight=preflight)
                self.assertEqual(data["capture"]["reference_version"], 2)
            self.assertEqual(verify.call_count, 1)
            load_sample(self.output, second, preflight=preflight)
            self.assertEqual(verify.call_count, 2)
            WorldPreflight.prepare(self.output, first)
            self.assertEqual(verify.call_count, 3)
        with self.assertRaisesRegex(ValueError, "Unknown episodes"):
            WorldPreflight.prepare(self.output, ["episode_999999"])
        folder = data["world_dir"]
        for name in ("save/level.dat", "voxels.npz", "save/region/r.0.0.mca"):
            file = folder / name
            original = file.read_bytes()
            with self.subTest(name=name):
                try:
                    file.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                    with self.assertRaisesRegex(ValueError, "changed after validation"):
                        load_sample(self.output, first, preflight=preflight)
                finally:
                    file.write_bytes(original)
        (folder / "save/region/r.0.0.mca").unlink()
        with self.assertRaisesRegex(ValueError, "save changed"):
            WorldPreflight.prepare(self.output, [first])

    def test_prior_reference_version_still_decodes_the_save(self):
        self.live_batch("dataset", self.map_dir)
        sample = load_sample(self.output, "episode_000001")
        cap = sample["capture_dir"]
        write(cap / "capture.json", dict(sample["capture"], reference_version=1))
        report = verify_capture(self.output, sample["index"])
        self.assertNotIn("save", report["sha256"])
        write(cap / "validation.json", report)
        with patch("dataset_tools.validation.verify_world", side_effect=ValueError("missing chunk")):
            with self.assertRaisesRegex(ValueError, "missing chunk"):
                load_sample(self.output, "episode_000001")
        self.assertEqual(read(cap / "validation.json"), report)

    def test_missing_region_stops_both_transports_before_backend_or_request(self):
        from api_eval import server
        from io import BytesIO
        from unittest.mock import Mock

        self.live_batch("dataset", self.map_dir)
        (self.output / "worlds/world_000001/save/region/r.0.0.mca").unlink()
        stream, model = BytesIO(), Mock()
        with patch.object(server, "create_backend") as backend:
            for mode in ("direct", "stream"):
                args = server.parse_args(["--mock", "--model", "offline", "--dataset", str(self.output),
                                          "--episode", "episode_000001", "--out", str(self.root / mode)])
                with self.assertRaisesRegex(ValueError, "save changed"):
                    if mode == "direct":
                        server.evaluate(args, model)
                    else:
                        server.run(args, BytesIO(), stream)
                self.assertFalse((args.out / "decisions.jsonl").exists())
                self.assertFalse(read(args.out / "summary.json")["scored"])
            backend.assert_not_called()
            model.assert_not_called()
            self.assertEqual(stream.getvalue(), b"")

    def test_same_local_route_id_in_two_worlds_and_repeated_recording(self):
        other = self.make_world("map_b", 43)
        batches = [self.legacy_batch(self.map_dir), self.legacy_batch(other),
                   self.legacy_batch(self.map_dir, "another", color=128)]
        build_dataset([self.map_dir, other, self.map_dir], self.output, capture_dirs=batches)
        verify_dataset(self.output)
        a, b, c = rows(self.output / "index.jsonl")
        for field in ("world_id", "route_id", "instruction_id"):
            self.assertNotEqual(a[field], b[field])
            self.assertEqual(a[field], c[field])
        self.assertNotEqual(a["capture_id"], c["capture_id"])
        for key, count in (("worlds", 2), ("routes", 2), ("captures", 3)):
            self.assertEqual(len(list((self.output / key).iterdir())), count)
        for batch, entry in zip(batches, (a, b, c)):
            source = batch / "r0/frames/000001.png"
            dest = self.output / "captures" / entry["capture_id"] / "frames/000001.png"
            self.assertEqual(dest.read_bytes(), source.read_bytes())

    def test_incomplete_or_unsafe_input_not_published(self):
        path = self.legacy_batch(self.map_dir) / "index.json"
        source = read(path)
        for patch_fields in ({"status": "aborted"}, {"episode_path": "../manifest.json"}):
            with self.subTest(patch_fields=patch_fields):
                write(path, dict(source, episodes=[dict(source["episodes"][0], **patch_fields)]))
                with self.assertRaises((ValueError, OSError)):
                    build_dataset([self.map_dir], self.output)
                self.assertFalse((self.output / "index.jsonl").exists())

    def test_refuses_overwrite_and_missing_variant(self):
        self.legacy_batch(self.map_dir)
        with self.assertRaises(ValueError):
            build_dataset([self.map_dir], self.output, variant_id=99)
        self.assertFalse((self.output / "index.jsonl").exists())
        existing = self.root / "existing"
        existing.mkdir()
        write(existing / "index.jsonl", {"preserve": True})
        with self.assertRaises(FileExistsError):
            build_dataset([self.map_dir], existing)
        self.assertTrue(read(existing / "index.jsonl")["preserve"])

    def test_missing_frame_and_truncated_actions(self):
        self.legacy_batch(self.map_dir)
        build_dataset([self.map_dir], self.output)
        verify_dataset(self.output)
        folder = self.output / "captures/capture_000001"
        path = folder / "actions.jsonl"
        content = path.read_bytes()
        path.write_bytes(content.splitlines(keepends=True)[0])
        with self.assertRaises((ValueError, OSError)):
            verify_dataset(self.output)
        path.write_bytes(content)
        (folder / "frames/000001.png").unlink()
        with self.assertRaises((ValueError, OSError)):
            verify_dataset(self.output)

    def test_rejects_world_leakage_into_unseen_split(self):
        routes, prompts = zip(*(self.example(self.map_dir, lane) for lane in (0, 1)))
        config = CaptureConfig(self.map_dir, output_dir=self.output, render_width=8, render_height=6)
        capture_from_data(routes, {"routes": prompts}, config, backend=TinyBackend())
        a, b = rows(self.output / "index.jsonl")
        write(self.output / "splits/train.json", [a["episode_id"]])
        write(self.output / "splits/val_unseen.json", [b["episode_id"]])
        with self.assertRaises(ValueError):
            verify_dataset(self.output)

    def test_split_preview_and_publish_leave_recordings_and_index_unchanged(self):
        from .partition import partition_dataset
        routes, prompts = zip(*(self.example(self.map_dir, lane) for lane in (0, 1)))
        config = CaptureConfig(self.map_dir, output_dir=self.output, render_width=8, render_height=6)
        capture_from_data(routes, {"routes": prompts}, config, backend=TinyBackend())
        snapshot = {p: p.read_bytes() for p in self.output.rglob("*") if p.is_file()}
        options = dict(seed=11, val_unseen_worlds=0, test_worlds=0)
        preview = partition_dataset(self.output, **options)
        self.assertFalse(preview["applied"])
        self.assertEqual({p: p.read_bytes() for p in snapshot}, snapshot)
        result = partition_dataset(self.output, apply=True, **options)
        self.assertTrue(result["applied"])
        self.assertEqual(preview["assignment_sha256"], result["assignment_sha256"])
        self.assertEqual(result["episodes"], dict(train=1, val_seen=1, val_unseen=0, test=0))
        for p, content in snapshot.items():
            saved = Path(result["previous_splits"]) / p.name if p.parent.name == "splits" else p
            self.assertEqual(saved.read_bytes(), content)
        self.assertFalse(partition_dataset(self.output, apply=True, **options)["applied"])
        audit = verify_dataset(self.output, overlap=.8, audit=True)
        self.assertEqual(audit["episodes"], 2)
        self.assertEqual(audit["distinct_outbound_paths"], 2)
        self.assertEqual(audit["splits"], result["episodes"])
        self.assertEqual(sum(c["episodes"] for c in audit["cameras"]), 2)
        self.assertEqual(len(audit["review"]), 2)

    def live_batch(self, name, world, *, lane=0, seed=0, unseen=False):
        output = self.root / name
        route, prompts = self.example(world, lane)
        config = CaptureConfig(world, output_dir=output, render_width=8, render_height=6, seed=seed)
        capture_from_data([route], {"routes": [prompts]}, config, backend=TinyBackend())
        if unseen:
            write(output / "splits/train.json", [])
            write(output / "splits/val_unseen.json", ["episode_000001"])
        verify_dataset(output)
        return output

    def test_merge_reindexes_two_worlds_and_preserves_splits(self):
        from . import merge_datasets

        a = self.live_batch("a", self.map_dir)
        b = self.live_batch("b", self.make_world("map_b", 43), unseen=True)
        self.assertEqual(rows(a / "index.jsonl"), rows(b / "index.jsonl"))
        merged = merge_datasets([a, b], self.output)
        self.assertEqual(merged, rows(self.output / "index.jsonl"))
        for key in ("episode_id", "world_id", "route_id", "instruction_id", "capture_id"):
            self.assertNotEqual(merged[0][key], merged[1][key])
        self.assertEqual(read(self.output / "splits/train.json"), [merged[0]["episode_id"]])
        self.assertEqual(read(self.output / "splits/val_unseen.json"), [merged[1]["episode_id"]])
        verify_dataset(self.output)
        with self.assertRaises(FileExistsError):
            merge_datasets([b, a], self.output)
        self.assertEqual(merged, rows(self.output / "index.jsonl"))

    def test_merge_repeat_route_keeps_original_source_and_distinct_captures(self):
        from . import merge_datasets

        batches = [self.live_batch(f"batch_{s}", self.map_dir, seed=s) for s in (11, 20)]
        first, second = merge_datasets(batches, self.output)
        self.assertEqual(first["route_id"], second["route_id"])
        self.assertNotEqual(first["capture_id"], second["capture_id"])
        self.assertEqual(verify_dataset(self.output), dict(worlds=1, routes=1, captures=2, episodes=2))
        for row, seed in ((first, 11), (second, 20)):
            capture = load_sample(self.output, row["episode_id"])["capture"]
            self.assertEqual(capture["config"]["seed"], seed)
            self.assertEqual(capture["source"]["world_id"], "map_a")
            self.assertEqual(capture["source"]["route_id"], "r0")
            self.assertEqual(capture["source"]["instruction_id"], "map_a/r0/v000")

    def test_merge_rejects_shared_world_leaking_into_unseen(self):
        from . import merge_datasets

        train = self.live_batch("seen", self.map_dir)
        unseen = self.live_batch("unseen", self.map_dir, lane=1, unseen=True)
        with self.assertRaises(ValueError):
            merge_datasets([train, unseen], self.output)
        self.assertFalse((self.output / "index.jsonl").exists())
        verify_dataset(train)
        verify_dataset(unseen)

    def test_capture_output_defaults_to_project_and_resolves_overrides_from_cwd(self):
        from .paths import DEFAULT_DATASET

        self.assertEqual(DEFAULT_DATASET, Path(__file__).resolve().parents[1] / "dataset")
        self.assertEqual(CaptureConfig(self.map_dir).output_dir, DEFAULT_DATASET)
        config = CaptureConfig(self.map_dir, output_dir="custom/data")
        self.assertEqual(config.output_dir, (Path.cwd() / "custom/data").resolve())
        self.assertEqual(config.world_dir, self.map_dir / "world")

    def test_first_capture_preserves_staging_and_refuses_implicit_overwrite(self):
        staging = self.output / ".staging"
        staging.mkdir(parents=True)
        world = self.map_dir.rename(staging / self.map_dir.name)
        route, prompts = self.example(world)
        config = CaptureConfig(world, output_dir=self.output, render_width=8, render_height=6)
        capture_from_data([route], {"routes": [prompts]}, config, backend=TinyBackend())
        index = (self.output / "index.jsonl").read_bytes()
        with self.assertRaises(FileExistsError):
            capture_from_data([route], {"routes": [prompts]}, config, backend=TinyBackend())
        self.assertEqual((self.output / "index.jsonl").read_bytes(), index)
        self.assertEqual((world / "world/level.dat").read_bytes(), b"42")
        self.assertEqual(verify_dataset(self.output)["episodes"], 1)

    def test_template_versions_share_a_path_without_overwriting_labels(self):
        route, prompts = self.example(self.map_dir)
        for i, version in enumerate(("v2", "v3", "v4", "v4")):
            prompts["instructions"][0]["template_version"] = version
            config = CaptureConfig(self.map_dir, output_dir=self.output, render_width=8,
                                   render_height=6, append=bool(i))
            capture_from_data([route], {"routes": [prompts]}, config, backend=TinyBackend())
        a, b, c, d = rows(self.output / "index.jsonl")
        self.assertEqual(len({a["route_id"], b["route_id"], c["route_id"]}), 3)
        self.assertEqual(c["route_id"], d["route_id"])
        verify_dataset(self.output)

    def test_live_append_preserves_unseen_world_and_reuses_training_route(self):
        self.live_batch("dataset", self.map_dir, unseen=True)
        previous = load_sample(self.output, "episode_000001")
        other = self.make_world("map_b", 43)
        route, prompts = self.example(other)
        for seed in (11, 22):
            config = CaptureConfig(other, output_dir=self.output, render_width=8, render_height=6,
                                   seed=seed, append=True)
            capture_from_data([route], {"routes": [prompts]}, config, backend=TinyBackend())
        a, b, c = rows(self.output / "index.jsonl")
        self.assertEqual(a, previous["index"])
        self.assertEqual(load_sample(self.output, a["episode_id"])["capture"], previous["capture"])
        self.assertNotEqual(a["world_id"], b["world_id"])
        self.assertEqual(b["route_id"], c["route_id"])
        self.assertNotEqual(b["capture_id"], c["capture_id"])
        self.assertEqual(read(self.output / "splits/val_unseen.json"), ["episode_000001"])
        self.assertEqual(read(self.output / "splits/train.json"), ["episode_000002", "episode_000003"])
        self.assertEqual(verify_dataset(self.output), dict(worlds=2, routes=2, captures=3, episodes=3))

    def test_build_append_keeps_original_frames_and_source_ids(self):
        first = self.legacy_batch(self.map_dir, color=40)
        second = self.legacy_batch(self.map_dir, "repeat", color=90)
        build_dataset([self.map_dir], self.output)
        build_dataset([self.map_dir], self.output, capture_dirs=[second], append=True)
        self.assertEqual(verify_dataset(self.output), dict(worlds=1, routes=1, captures=2, episodes=2))
        for number, src in enumerate((first, second), 1):
            sample = load_sample(self.output, f"episode_{number:06d}")
            self.assertEqual(sample["capture"]["source"],
                             dict(world_id="map_a", route_id="r0", instruction_id="map_a/r0/v000"))
            self.assertEqual((sample["capture_dir"] / "frames/000001.png").read_bytes(),
                             (src / "r0/frames/000001.png").read_bytes())

    def test_failed_append_does_not_publish_partial_batch(self):
        self.live_batch("dataset", self.map_dir)
        index = (self.output / "index.jsonl").read_bytes()
        splits = {p: p.read_bytes() for p in (self.output / "splits").glob("*.json")}
        other = self.make_world("map_b", 43)
        self.legacy_batch(other)
        damaged = self.legacy_batch(self.map_dir)
        (damaged / "r0/frames/000001.png").unlink()
        with self.assertRaises((ValueError, OSError)):
            build_dataset([other, self.map_dir], self.output, append=True)
        self.assertEqual((self.output / "index.jsonl").read_bytes(), index)
        for path, content in splits.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(verify_dataset(self.output), dict(worlds=1, routes=1, captures=1, episodes=1))

    def test_index_publish_failure_rolls_back_captures_and_splits(self):
        self.live_batch("dataset", self.map_dir)
        original = {p: p.read_bytes() for p in self.output.rglob("*") if p.is_file()}
        other = self.make_world("map_b", 43)
        self.legacy_batch(other)
        replace = Path.replace

        def fail_index(path, target):
            if target == self.output / "index.jsonl":
                raise PermissionError("index unavailable")
            return replace(path, target)

        with patch.object(Path, "replace", fail_index), self.assertRaises(PermissionError):
            build_dataset([other], self.output, append=True)
        self.assertEqual(original, {p: p.read_bytes() for p in self.output.rglob("*") if p.is_file()})
        self.assertEqual(verify_dataset(self.output)["captures"], 1)
