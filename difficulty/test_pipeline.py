"""Exercise profiled generation with the reviewed template library and a real voxel grid."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from instruction import InstructionConfig, InstructionGenerationError, RouteContext, SceneContext, generate_instructions
from instruction import generator, visibility
from common.obstacle_labels import ObstacleIndex
from common.route_batches import route_inputs
from dataset_tools.validation import check_path, world_geometry
from instruction.return_to_start import return_route
from . import pipeline
from .pipeline import generate
from .profiles import make_plan


class ProfilePipelineTests(unittest.TestCase):
    def test_shared_indexes_stop_at_batch_and_verification_boundaries(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "medium"
            plan = make_plan("medium", seed=620100, route_seed=42, instruction_seed=42, num_routes=2)
            with (
                patch.object(SceneContext, "__init__", autospec=True, side_effect=SceneContext.__init__) as scenes,
                patch.object(ObstacleIndex, "__init__", autospec=True, side_effect=ObstacleIndex.__init__) as obstacles,
                patch.object(generator, "load_templates", wraps=generator.load_templates) as templates,
                patch.object(visibility, "VisibilityIndex", wraps=visibility.VisibilityIndex) as views,
                patch.object(RouteContext, "build", wraps=RouteContext.build) as analyses,
                patch.object(pipeline, "path_stats", wraps=pipeline.path_stats) as paths,
                patch.object(pipeline, "route_environment", wraps=pipeline.route_environment) as environments,
                patch.object(generator, "extract_events", wraps=generator.extract_events) as renders,
            ):
                first = generate(root, plan)
                second = generate(root, plan, reuse_world=True)

            # Each batch shares one set of indexes across candidates and builds
            # fresh ones in verify_instructions, which also loads its own templates.
            self.assertEqual((scenes.call_count, obstacles.call_count, templates.call_count), (4, 4, 2))
            self.assertEqual([call.kwargs.get("cache_ratios", False) for call in views.call_args_list],
                             [True, False, True, False])
            # Each attempt is analyzed once. Only the four published routes
            # should be analyzed again, independently, during disk verification.
            self.assertEqual(analyses.call_count, paths.call_count + 4)
            contexts = {id(call.args[1]): call.kwargs["route_context"] for call in paths.call_args_list}
            for call in environments.call_args_list:
                self.assertIs(call.kwargs["route_context"], contexts[id(call.args[1])])
            replays = []
            for call in renders.call_args_list:
                candidate = id(call.args[0])
                if candidate in contexts:
                    self.assertIs(call.kwargs["route_context"], contexts[candidate])
                else:
                    self.assertIsNone(call.kwargs["route_context"])
                    replays.append(call)
            self.assertEqual(len(replays), 4)
            for key in ("routes_path", "instructions_path"):
                a, b = (json.loads(Path(r[key]).read_bytes())["routes"] for r in (first, second))
                self.assertEqual(len(a), 2)
                self.assertEqual(a, b)

    def test_world_reuse_keeps_mode_and_allows_hint_changes(self):
        with TemporaryDirectory() as tmp:
            options = dict(difficulty="easy", seed=620100, route_seed=73, instruction_seed=42)
            active = make_plan(**options, interaction_mode="on")
            plain = make_plan(**options, interaction_mode="off", interaction_types="button",
                              button_side="left", min_interactions=2, interaction_hint="mixed")
            for name, plan, incompatible in (("on", active, plain), ("off", plain, active)):
                root = Path(tmp) / name
                first = generate(root, plan)
                manifest = json.loads((root / "manifest.json").read_bytes())
                gates = manifest.get("interactions", [])
                self.assertEqual(bool(gates), name == "on")
                with self.assertRaisesRegex(ValueError, "World settings"):
                    generate(root, incompatible, reuse_world=True)
                if gates:
                    self.assertEqual(manifest["spec"]["max_trigger_distance"], 5)
                    for gate in gates:
                        if gate["kind"] in ("pressure_plate", "lever"):
                            forward, side = (0, 2) if gate["axis"] == "x" else (2, 0)
                            door, control = gate["center"], gate["trigger"]
                            self.assertIn(abs(door[forward] - control[forward]), range(2, 6))
                            self.assertEqual(abs(door[side] - control[side]), 2)
                    changed = make_plan(**options, interaction_mode="on", max_trigger_distance=12)
                    with self.assertRaisesRegex(ValueError, "World settings"):
                        generate(root, changed, reuse_world=True)
                self.assertFalse((root / "routes" / "batch_000002").exists())
                second_plan = (make_plan(**options, interaction_types="wooden_door,pressure_plate,button,lever",
                                         interaction_hint="off") if gates else make_plan(**options))
                second = generate(root, second_plan, reuse_world=True)
                routes = [json.loads(Path(r["routes_path"]).read_bytes())["routes"][0] for r in (first, second)]
                self.assertEqual(*routes)
                labels = [json.loads(Path(r["instructions_path"]).read_bytes())["routes"][0]
                          for r in (first, second)]
                if gates:
                    # Individual remote doors choose their controls independently.
                    kinds = {g["kind"] for g in gates}
                    self.assertTrue({"button", "wooden_door"} <= kinds)
                    self.assertTrue(kinds & {"pressure_plate", "lever"})
                    self.assertTrue(routes[0]["interactions"])
                    self.assertEqual(labels[0]["events"], labels[1]["events"])
                    self.assertIn("door", labels[0]["instructions"][0]["text"])
                    self.assertNotIn("door", labels[1]["instructions"][0]["text"])
                else:
                    self.assertEqual(*labels)
                    self.assertNotIn("interaction", json.dumps([routes, labels, first["routes"]]))

    def test_gaps_hint_switch_preserves_path_and_both_directions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "gaps"
            outputs = []
            for hint in ("on", "off"):
                plan = make_plan("medium", seed=620100, route_seed=42, instruction_seed=42,
                                 obstacle_mode="gaps", obstacle_hint=hint,
                                 overrides={"memory": "hard"}, num_variants=2)
                receipt = generate(root, plan, reuse_world=bool(outputs))
                route, = json.loads(Path(receipt["routes_path"]).read_bytes())["routes"]
                record, = json.loads(Path(receipt["instructions_path"]).read_bytes())["routes"]
                geometry = world_geometry(json.loads((root/"manifest.json").read_bytes()))
                check_path(geometry, route)
                check_path(geometry, return_route(route, record))
                self.assertEqual({o["template_id"] for o in route["obstacles"]},
                                 {"road_pit", "lava_trench"})
                for variant in record["instructions"]:
                    self.assertEqual(variant["obstacle_hint"], hint == "on")
                    for term in ("deep pit", "lava trench"):
                        self.assertEqual(variant["text"].lower().count(term), int(hint == "on"))
                outputs.append((route, record["events"]))
            self.assertEqual(*outputs)

    def test_combined_requirements_and_failed_batch_isolation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "easy"
            plan = make_plan("easy", seed=620100, route_seed=73, instruction_seed=42,
                             num_variants=2, overrides={"instruction": "hard", "memory": "hard"})
            receipt = generate(root, plan)
            routes = Path(receipt["routes_path"])
            prompts = Path(receipt["instructions_path"])
            saved = prompts.read_bytes()
            record = json.loads(saved)["routes"][0]
            row = receipt["routes"][0]
            self.assertEqual(receipt["num_instructions"], 2)
            self.assertEqual(record["task"], "return_to_start")
            self.assertEqual(record["num_steps"], 2 * row["path"]["num_steps"])
            self.assertGreaterEqual(row["path"]["peak_decisions"], 3)
            self.assertGreaterEqual(row["instruction"]["nearest_turns"], 1)
            self.assertEqual(row["obstacle"]["count"], 0)
            for variant in record["instructions"]:
                cues = [s for s in variant["sentences"] if s["group_id"] == "NEAREST_ROAD"]
                self.assertGreaterEqual(len(cues), 2)
                self.assertTrue(all("the house." not in s["text"] for s in cues))
            self.assertTrue((routes.parent / ".complete").is_file())

            # Re-rendering an impossible profile must not fall back to a generic route.
            cfg = InstructionConfig(root, routes_path=routes, return_to_start=True,
                                    instruction_difficulty="hard", min_road_relation_decisions=999)
            with self.assertRaisesRegex(InstructionGenerationError, "reuse-world"):
                generate_instructions(cfg)
            impossible = make_plan("easy", seed=620100, min_road_relation_decisions=999,
                                   max_sampling_attempts=2)
            with self.assertRaisesRegex(ValueError, "0/1 routes qualified"):
                generate(root, impossible, reuse_world=True)
            failed = root / "routes" / "batch_000002"
            self.assertEqual({p.name for p in failed.iterdir()}, {"generation_report.json"})
            self.assertEqual(json.loads((failed / "generation_report.json").read_bytes())["failed_routes"], 1)
            self.assertEqual(route_inputs(root)[0], routes)
            self.assertEqual(prompts.read_bytes(), saved)
