"""Road-comparison presets, option overrides, CLI and saved settings."""

from contextlib import redirect_stdout
import io
import json
from tempfile import TemporaryDirectory
import unittest

from .__main__ import main
from .config import InstructionConfig, ROAD_DEFAULTS


class RoadOptionTests(unittest.TestCase):
    def test_presets_and_legacy_defaults(self):
        base = InstructionConfig(".", seed=42)
        self.assertIsNone(base.instruction_difficulty)
        self.assertFalse(set(ROAD_DEFAULTS).intersection(base.to_dict()))
        for mode, probability, minimum in (("easy", 0, 0), ("medium", 0.3, 1), ("hard", 0.7, 2)):
            with self.subTest(mode=mode):
                config = InstructionConfig(".", instruction_difficulty=mode)
                self.assertEqual(config.road_relation_probability, probability)
                self.assertEqual(config.min_road_relation_decisions, minimum)
                self.assertEqual(config.road_min_distance_gap, 3)
                self.assertEqual(config.road_max_landmark_distance, 12)
                self.assertEqual(InstructionConfig(**json.loads(json.dumps(config.to_dict()))), config)

    def test_explicit_zero_overrides_and_independent_activation(self):
        config = InstructionConfig(".", instruction_difficulty="hard", road_relation_probability=0,
                                   min_road_relation_decisions=0)
        self.assertEqual(config.road_relation_probability, 0)
        self.assertEqual(config.min_road_relation_decisions, 0)
        config = InstructionConfig(".", road_relation_probability=0.6)
        self.assertEqual(config.road_relation_probability, 0.6)
        self.assertEqual(config.min_road_relation_decisions, 0)
        self.assertIsNotNone(config.instruction_difficulty)

    def test_invalid_options(self):
        invalid = {
            "instruction_difficulty": ["unknown", True],
            "road_relation_probability": [-0.1, 1.1, float("nan"), True],
            "min_road_relation_decisions": [-1, 1.2, True],
            "road_min_distance_gap": [-1, float("inf"), False],
            "road_max_landmark_distance": [0, float("nan"), True],
        }
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    InstructionConfig(".", **{key: value})

    def test_cli_and_replay_ignore_different_live_difficulty(self):
        with TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            config = InstructionConfig(folder)
            config.routes_path.parent.mkdir(parents=True)
            path = [[x, 5, 0] for x in range(9)]
            route = dict(world_id="w", route_id="r", path_world=path, num_steps=8,
                         anchor_ids=["a", "b", "c"], edge_distances=[4, 4])
            nodes = [dict(id=name, kind="intersection" if name == "b" else "endpoint",
                          world_pos=path[i*4]) for i, name in enumerate("abc")]
            manifest = dict(road_network=dict(nodes=nodes), buildings=[])
            config.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
            config.routes_path.write_text(json.dumps(route), encoding="utf8")
            args = ["--map-dir", folder, "--seed", "12", "--json-stdout"]
            for options in ([], ["--difficulty", "easy", "--road-min-distance-gap", "4.5",
                                 "--road-max-landmark-distance", "9", "--road-relation-probability", "0.25",
                                 "--min-road-relation-decisions", "0"]):
                with self.subTest(options=options):
                    self.assertEqual(main(args + options), 0)
                    saved = config.output_path.read_bytes()
                    settings = json.loads(saved)["config"]
                    if options:
                        self.assertEqual(settings["instruction_difficulty"], "easy")
                        self.assertEqual(settings["road_relation_probability"], 0.25)
                        self.assertEqual(settings["min_road_relation_decisions"], 0)
                        self.assertEqual(settings["road_min_distance_gap"], 4.5)
                        self.assertEqual(settings["road_max_landmark_distance"], 9)
                    else:
                        self.assertFalse(set(ROAD_DEFAULTS).intersection(settings))
                    self.assertEqual(main(args + ["--verify-only", "--instruction-difficulty", "hard"]), 0)
                    self.assertEqual(config.output_path.read_bytes(), saved)
