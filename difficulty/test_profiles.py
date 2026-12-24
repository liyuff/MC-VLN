"""The combined entry point must preserve each independent axis."""
from contextlib import redirect_stdout
from io import StringIO
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dataset_tools.writer import DatasetWriter
from instruction.config import InstructionConfig
from route_generation.config import RouteConfig
from .__main__ import main
from .profiles import AXES, LEVELS, make_plan
from .pipeline import _map_fingerprint, _world


class CombinedProfileTests(unittest.TestCase):
    def test_explicit_gap_mode(self):
        for level in LEVELS:
            for mode in ("pit", "lava", "gaps"):
                plan = make_plan(level, seed=0, obstacle_mode=mode, obstacle_hint="off")
                self.assertEqual(plan["world"]["obstacle_mode"], mode)
                self.assertEqual(plan["route"]["required_obstacles"], ("jump",))
                self.assertGreaterEqual(plan["route"]["min_obstacles"], 2 if mode == "gaps" else 1)
                self.assertEqual(plan["instruction"]["obstacle_hint"], "off")
        with self.assertRaises(ValueError):
            make_plan(obstacle_mode="gaps", bypass_side="left")
        with self.assertRaises(ValueError):
            make_plan(obstacle_mode="invalid")

    def test_all_axis_combinations_resolve(self):
        for values in product(LEVELS, repeat=len(AXES)):
            route, text, env, obs, memory = values
            axes = dict(zip(AXES, values))
            p = make_plan(seed=0, overrides=axes)
            self.assertEqual(p["levels"], axes)
            self.assertEqual(p["world"]["building_count"], (36, 50, 60)[LEVELS.index(env)])
            self.assertEqual(p["world"]["building_gap"], 4)
            self.assertEqual(p["world"]["template_reuse"], (0.0, 0.15, 0.30)[LEVELS.index(env)])
            self.assertEqual(p["world"]["road_geometry"] == "orthogonal", route == "easy")
            cfg = RouteConfig("manifest.json", (0, 1, 0), "demo", 1, **p["route"])
            self.assertEqual(cfg.min_steps, (60, 110, 200)[LEVELS.index(route)])
            self.assertEqual(cfg.min_obstacles, LEVELS.index(obs))
            self.assertEqual(cfg.seed, 0)
            prompt = InstructionConfig(".", **p["instruction"])
            self.assertEqual(prompt.instruction_difficulty, text)
            self.assertEqual(prompt.min_road_relation_decisions, LEVELS.index(text))
            self.assertEqual(prompt.return_to_start, memory == "hard")
            self.assertEqual(p["path_limits"]["min_peak_decisions"], (0, 2, 3)[LEVELS.index(memory)])
            self.assertEqual(p["instruction_limits"]["min_road_relation_turns"], int(text == "hard"))
            self.assertEqual(p["instruction"]["obstacle_hint"], "on" if obs == "medium" else "off")

    def test_dry_run_and_overrides(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp)/"missing"
            stdout = StringIO()
            with redirect_stdout(stdout):
                main(["--difficulty", "easy", "--memory-difficulty", "hard",
                      "--instruction-difficulty", "hard", "--granularity", "anchor",
                      "--seed", "0", "--route-seed", "3", "--map-dir", str(target),
                      "--road-relation-probability", "0.4", "--plan-only"])
            self.assertFalse(target.exists())
            p = json.loads(stdout.getvalue())
            self.assertEqual(p["instruction"]["granularity"], "anchor")
            self.assertEqual(p["instruction"]["road_relation_probability"], .4)
            self.assertEqual(p["instruction"]["seed"], 0)
            self.assertEqual(p["route"]["seed"], 3)
            self.assertEqual(p["world"]["obstacle_mode"], "none")
            self.assertTrue(p["instruction"]["return_to_start"])

    def test_invalid_input(self):
        for args in (dict(difficulty="typo"), dict(overrides={"foo": "easy"}),
                     dict(overrides={"instruction": "bad"}), dict(num_routes=0),
                     dict(max_sampling_attempts=-1), dict(seed=2**64),
                     dict(difficulty="easy", bypass_side="left"),
                     dict(difficulty="easy", obstacle_hint="on"),
                     dict(min_road_relation_turns=2), dict(road_relation_probability=1.1),
                     dict(min_road_relation_decisions=-1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                make_plan(**args)

    def test_world_reuse_requires_same_files_and_parameters(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"world/region").mkdir(parents=True)
            for filename in ("manifest.json", "voxels.npz", "world/level.dat", "world/region/r.0.0.mca"):
                (root/filename).write_bytes(b"abc")
            opts = make_plan("easy", seed=42)["world"]
            (root/"difficulty_world.json").write_text(json.dumps(
                dict(options=opts, files=_map_fingerprint(root))), encoding="utf8")
            _world(root, opts, True)
            with self.assertRaises(FileExistsError):
                _world(root, opts, False)
            with self.assertRaises(ValueError):
                _world(root, dict(opts, seed=123), True)
            for name in ("world/level.dat", "world/region/r.0.0.mca", "world/region/r.0.1.mca"):
                with self.subTest(name=name):
                    (root/name).write_bytes(b"changed")
                    with self.assertRaisesRegex(ValueError, "World settings or files changed"):
                        _world(root, opts, True)
                    (root/name).unlink()
                    if name != "world/region/r.0.1.mca":
                        with self.assertRaisesRegex(ValueError, "World settings or files changed"):
                            _world(root, opts, True)
                        (root/name).write_bytes(b"abc")
            (root/"voxels.npz").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                _world(root, opts, True)

    def test_labels_are_separate_with_shared_outbound_key(self):
        with TemporaryDirectory() as tmp, patch("dataset_tools.writer.checks.check_path"):
            writer = DatasetWriter(Path(tmp)/"dataset")
            ids = dict(world_id="source", route_id="route_1")
            route = dict(ids, path_world=[[0, 1, 0], [1, 1, 0]], anchor_ids=["a", "b"],
                         path_grid=[[0, 0], [1, 0]], num_steps=1,
                         edge_distances=[1], difficulty=make_plan("easy")["levels"])
            def store(text, **settings):
                prompt = dict(ids, language="en", variant_id=0, instruction_id="v0", text=text, **settings)
                return writer.prepare(("world_1", "source", None), route, [prompt], {}, {})[1]["route_id"]

            r1 = store("Go straight.")
            r2 = store("Continue ahead.")
            self.assertNotEqual(r1, r2)
            self.assertEqual(writer.outbound[r1], writer.outbound[r2])
            self.assertEqual(store("Go straight."), r1)
            # Standalone instruction runs do not add difficulty to the source route.
            del route["difficulty"]
            r3 = store("Take the road closest to the park.", instruction_difficulty="medium")
            r4 = store("Choose the road nearest to the park.", instruction_difficulty="medium")
            self.assertNotEqual(r3, r4)
            self.assertEqual(writer.outbound[r1], writer.outbound[r3])
            self.assertEqual(writer.outbound[r3], writer.outbound[r4])
