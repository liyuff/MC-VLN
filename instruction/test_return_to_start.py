"""Exercise instruction generation, capture and verification on a three-step bend."""

from copy import deepcopy
import json
from math import cos, radians, sin
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from capture import CaptureConfig, Observation, Pose, capture_from_data
from dataset_tools import load_sample, verify_dataset
from dataset_tools.validation import world_geometry
from . import InstructionConfig, generate_from_data


RETURN_TEXT = "Turn around and retrace your steps to the starting point, then stop."


class GridBackend:
    """Execute camera changes and unit forward actions independently of the planned path."""

    def describe(self):
        return {"name": "grid", "render_size": [8, 6]}

    def reset_route(self, route, *, initial_yaw, initial_pitch):
        self.x, self.y, self.z = route["path_world"][0]
        self.yaw = initial_yaw
        self.frame = 0
        return self.observe()

    def step(self, action):
        self.frame += 1
        self.yaw += action["camera"][1]
        if action["forward"]:
            self.x -= round(sin(radians(self.yaw)))
            self.z += round(cos(radians(self.yaw)))
        return self.observe(action)

    def observe(self, action=None):
        pose = Pose(self.x, self.y, self.z, self.yaw, 0)
        image = Image.new("RGB", (8, 6), (self.x, self.z, self.frame))
        return Observation(image, pose, self.frame, executed_action=action)


class ReturnToStartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "map_a"
        self.output = Path(tmp.name) / "dataset"
        self.route = dict(
            world_id="map_a", route_id="r0", num_steps=3,
            anchor_ids=["a", "b", "c"], edge_distances=[2, 1],
            start_anchor_id="a", goal_anchor_id="c", road_segment_ids=["a-b", "b-c"],
            path_grid=[[0, 0], [1, 0], [2, 0], [2, 1]],
            path_world=[[0, 5, 0], [1, 5, 0], [2, 5, 0], [2, 5, 1]],
        )
        self.manifest = {
            "seed": 42, "topology": "plaza_grid",
            "world": {"feet_y": 5, "bounds": {"min": [0, 0, 0], "size": [3, 16, 2]}},
            "files": {"world_dir": "world", "voxels_path": "voxels.npz"},
            "road_network": {"nodes": [
                {"id": "b", "kind": "intersection", "world_pos": [2, 5, 0]},
                {"id": "c", "kind": "endpoint", "world_pos": [2, 5, 1]},
            ]},
        }

    def generate(self, **options):
        config = InstructionConfig(self.folder, seed=42, **options)
        return generate_from_data(self.manifest, [self.route], config=config)

    def test_one_way_is_still_default_and_saved_separately(self):
        original = deepcopy(self.route)
        one_way = self.generate()
        self.assertEqual(one_way.save(), self.folder / "instructions/instructions.json")
        saved = one_way.output_path.read_bytes()
        returning = self.generate(return_to_start=True)
        self.assertEqual(returning.save(), self.folder / "instructions/return_to_start.json")
        self.assertEqual(one_way.output_path.read_bytes(), saved)
        self.assertEqual(self.route, original)
        self.assertEqual(self.generate(return_to_start=False).routes, one_way.routes)
        self.assertEqual(one_way.routes[0]["goal_anchor_id"], "c")
        self.assertEqual(one_way.routes[0]["events"][-1]["type"], "ARRIVE")
        self.assertEqual(len(one_way.instructions[0]["sentences"]), 2)
        self.assertNotIn(RETURN_TEXT, one_way.instructions[0]["text"])

    def test_return_capture_rejects_one_way_or_mismatched_instructions(self):
        config = CaptureConfig(self.folder, output_dir=self.output, return_to_start=True)
        returning = self.generate(return_to_start=True)
        self.assertEqual(config.instructions_path, returning.output_path)
        bad = returning.to_dict()
        bad["routes"][0]["turnaround_anchor_id"] = "b"
        for labels in (self.generate().to_dict(), bad):
            with self.subTest(task=labels["routes"][0].get("task")):
                with self.assertRaises(ValueError):
                    capture_from_data([self.route], labels, config, backend=GridBackend())
                self.assertFalse((self.output / "index.jsonl").exists())

    def assert_turnaround(self, data):
        self.assertEqual(data["task"], "return_to_start")
        self.assertEqual(data["turnaround_index"], 3)
        self.assertEqual(data["turnaround_anchor_id"], "c")

    def test_every_variant_has_one_return_sentence_and_no_early_stop(self):
        result = self.generate(return_to_start=True, num_variants=3)
        record = result.routes[0]
        self.assert_turnaround(record)
        self.assertEqual(record["goal_anchor_id"], "a")
        self.assertEqual(record["num_steps"], 6)
        events = record["events"]
        types = [e["type"] for e in events]
        self.assertNotIn("ARRIVE", types)
        self.assertEqual(types[-2:], ["WAYPOINT", "RETURN_TO_START"])
        self.assertEqual(events[-1]["path_span"], [3, 6])
        self.assertEqual(result.num_instructions, 3)
        for inst in result.instructions:
            with self.subTest(variant=inst["variant_id"]):
                self.assert_turnaround(inst)
                sentences = inst["sentences"]
                self.assertEqual([s["path_span"] for s in sentences], [[0, 2], [2, 3], [3, 6]])
                self.assertEqual(sentences[-2]["group_id"], "WAYPOINT")
                outbound = " ".join(s["text"] for s in sentences[:-1])
                self.assertNotRegex(outbound.lower(), r"\b(stop|halt|finish|end your walk)\b")
                self.assertEqual(inst["text"], outbound + " " + RETURN_TEXT)
                last = sentences[-1]
                self.assertEqual(last["group_id"], "RETURN_TO_START")
                self.assertEqual(last["event_ids"], [events[-1]["event_id"]])
                self.assertEqual(last["text"], RETURN_TEXT)
                self.assertEqual(inst["text"][slice(*last["char_span"])], RETURN_TEXT)

    def capture(self):
        (self.folder / "world/region").mkdir(parents=True)
        (self.folder / "world/level.dat").write_bytes(b"level")
        (self.folder / "world/region/r.0.0.mca").write_bytes(b"region")
        (self.folder / "voxels.npz").write_bytes(b"voxels")
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

        # Only the binary save is a stub. Use the copied manifest for path validation.
        def load_geometry(path, wid):
            self.assertEqual(path.name, wid)
            return world_geometry(json.loads((path / "manifest.json").read_bytes()))

        decoder = patch("dataset_tools.validation.verify_world", side_effect=load_geometry)
        decoder.start()
        self.addCleanup(decoder.stop)
        original = deepcopy(self.route)
        labels = self.generate(return_to_start=True).to_dict()
        config = CaptureConfig(self.folder, output_dir=self.output, return_to_start=True,
                               render_width=8, render_height=6, max_yaw_step=90, max_steps=20)
        result = capture_from_data([self.route], labels, config, backend=GridBackend())
        self.assertEqual(result.num_completed, 1)
        self.assertEqual(self.route, original)
        verify_dataset(self.output)
        return load_sample(self.output, "episode_000001")

    def test_capture_includes_turn_frames_in_the_return_sentence(self):
        sample = self.capture()
        route = sample["route"]
        self.assert_turnaround(route)
        self.assert_turnaround(sample["instruction"])
        self.assertEqual(route["num_steps"], 6)
        self.assertEqual(route["start_anchor_id"], route["goal_anchor_id"])
        for key in ("path_world", "path_grid"):
            outbound = self.route[key]
            self.assertEqual(route[key], outbound + outbound[-2::-1])
        timing = sample["alignment"]
        point = timing["route_points"][3]
        arrival = point["arrival_frame"]
        self.assertEqual(timing["turnaround_frame"], arrival)
        self.assertEqual(point["departure_frame"] - arrival, 2)
        self.assertEqual(timing["sentences"][-2]["frame_span"][1], arrival)
        last = timing["sentences"][-1]
        self.assertEqual(last["frame_span"], [arrival, sample["capture"]["num_frames"]])
        self.assertEqual(last["action_span"], [arrival, sample["capture"]["num_actions"]])
        self.assertEqual(timing["events"][-1]["frame_span"], last["frame_span"])

    def test_walkable_shortcut_is_not_retracing_the_route(self):
        sample = self.capture()
        route = sample["route"]
        # Keep length, continuity and endpoints intact, but bypass the original corner.
        route["path_grid"][4] = [1, 1]
        route["path_world"][4] = [1, 5, 1]
        (sample["route_dir"] / "route.json").write_text(json.dumps(route), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Return does not retrace path_grid"):
            verify_dataset(self.output)
