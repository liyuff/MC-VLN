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
    def test_interaction_mode_resolves_effective_settings(self):
        kinds = "wooden_door,pressure_plate,button,lever"
        for level in LEVELS:
            plain = make_plan(level, seed=0, obstacle_mode="gaps", obstacle_hint="on")
            disabled = make_plan(level, seed=0, obstacle_mode="gaps", obstacle_hint="on",
                                 interaction_mode="off", interaction_types="button", button_side="left",
                                 min_interactions=4, max_interactions=0, required_interactions=["wooden_door"],
                                 interaction_hint="partial")
            self.assertEqual(plain, disabled)
            self.assertNotIn("interaction", json.dumps(plain))
            enabled = make_plan(level, seed=0, interaction_mode="on")
            self.assertEqual(enabled, make_plan(level, seed=0, interaction_types=kinds))
            self.assertEqual(enabled["world"]["interaction_types"], kinds)
            self.assertEqual(enabled["world"]["button_side"], "random")
            self.assertEqual(enabled["route"]["min_interactions"], 1)
            self.assertEqual(enabled["route"]["max_interactions"], 2)
            self.assertEqual(enabled["instruction"]["interaction_hint"], "explicit")
        selected = make_plan(interaction_mode="on", interaction_types=["button"], button_side="right",
                             required_interactions=["button"], interaction_hint="off")
        self.assertEqual(selected["world"]["interaction_types"], "button")
        self.assertEqual(selected["world"]["button_side"], "right")
        self.assertEqual(selected["instruction"]["interaction_hint"], "off")
        self.assertEqual(selected["route"]["required_interactions"], ("button",))
        for settings in (dict(interaction_mode="yes"), dict(interaction_types="invalid"),
                         dict(interaction_types="wooden_door", button_side="left"),
                         dict(interaction_mode="on", min_interactions=2, max_interactions=1),
                         dict(interaction_types="button", required_interactions=["pressure_plate"])):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                make_plan(**settings)

    def test_trigger_distance_only_affects_worlds_with_remote_controls(self):
        for kinds in ("pressure_plate", "lever", "button,lever", "pressure_plate,lever"):
            defaults = make_plan(seed=32, interaction_types=kinds)
            self.assertEqual(defaults["world"]["max_trigger_distance"], 5)
            for limit in (2, 3, 4, 5, 8, 12, 100000):
                plan = make_plan(seed=32, interaction_types=kinds, max_trigger_distance=limit)
                self.assertEqual(plan, dict(defaults, world=dict(defaults["world"], max_trigger_distance=limit)))
        for invalid in (None, 1, 0, -1, True, 5.0, "12"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "max_trigger_distance"):
                make_plan(interaction_mode="on", max_trigger_distance=invalid)
        self.assertEqual(make_plan(seed=32, interaction_types="lever", interaction_mode="off",
                                   max_trigger_distance=0), make_plan(seed=32))
        for kinds in (None, "wooden_door", "button", "wooden_door,button"):
            self.assertEqual(make_plan(seed=32, interaction_types=kinds, max_trigger_distance=15),
                             make_plan(seed=32, interaction_types=kinds))

    def test_interaction_cli_and_obstacles_are_independent(self):
        def preview(*args):
            stdout = StringIO()
            with redirect_stdout(stdout):
                main(["--seed", "32", "--plan-only", "--obstacle-mode", "lava", *args])
            return json.loads(stdout.getvalue())

        plain = preview()
        self.assertEqual(preview("--interaction-mode", "off", "--interaction-types", "wooden_door",
                                 "--button-side", "right", "--interaction-hint", "mixed",
                                 "--required-interactions", "button", "--min-interactions", "3",
                                 "--max-interactions", "0", "--max-trigger-distance", "1"), plain)
        active = preview("--interaction-mode", "on", "--interaction-hint", "off")
        self.assertEqual(active["world"]["obstacle_mode"], "lava")
        self.assertEqual(active["world"]["interaction_types"], "wooden_door,pressure_plate,button,lever")
        self.assertEqual(active["world"]["max_trigger_distance"], 5)
        closest = preview("--interaction-types", "lever", "--max-trigger-distance", "2")
        self.assertEqual(closest["world"]["max_trigger_distance"], 2)
        remote = preview("--interaction-types", "pressure_plate,lever", "--required-interactions", "lever",
                         "--interaction-hint", "mixed", "--max-trigger-distance", "14")
        self.assertEqual(remote["world"]["max_trigger_distance"], 14)
        self.assertEqual(remote["world"]["interaction_types"], "pressure_plate,lever")
        self.assertEqual(remote["route"]["required_interactions"], ["lever"])
        self.assertEqual(remote["instruction"]["interaction_hint"], "mixed")
        self.assertEqual(active["instruction"]["interaction_hint"], "off")
        self.assertEqual(preview("--interaction-types", "button")["world"]["interaction_types"], "button")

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
