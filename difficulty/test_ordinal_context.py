"""End-to-end checks against real street geometry and an actual voxel grid."""
from copy import deepcopy
from dataclasses import replace
from itertools import accumulate
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from common.world_context import WorldContext
from dataset_tools.validation import check_path, world_geometry
from instruction import InstructionConfig, generate_from_data, verify_instructions
from instruction.config import VISIBILITY_DEFAULTS
from instruction.validation import check_sentence_windows
from route_generation import RouteConfig
from .environment import route_environment
from .pipeline import generate
from .profiles import make_plan


class RouteDiversityTest(unittest.TestCase):
    def test_side_approach_keeps_the_fourth_windmill_and_batch_alignment(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "wind_mid"
            options = dict(seed=44, difficulty="medium", style="taiga", ordinal_mode="on",
                           ordinal_template="windmill", ordinal_count=4, num_routes=2, num_variants=2)

            def run(mode, reuse):
                receipt = generate(root, make_plan(**options, route_diversity=mode), reuse_world=reuse)
                data = json.loads(Path(receipt["routes_path"]).read_bytes())["routes"]
                prompts = json.loads(Path(receipt["instructions_path"]).read_bytes())["routes"]
                report = json.loads(Path(receipt["report_path"]).read_bytes())
                self.assertEqual(report["sampling_config"]["route_diversity"], mode)
                for route, record, stats in zip(data, prompts, report["difficulty"]["routes"], strict=True):
                    self.assertEqual(route["route_id"], record["route_id"])
                    self.assertEqual(stats["path"]["num_steps"], route["num_steps"])
                    self.assertEqual(stats["instruction"]["ordinals"][0]["rank"], 4)
                    self.assertTrue(all("fourth timber-framed windmill" in i["text"]
                                        for i in record["instructions"]))
                return data, prompts, report.get("diversity")

            original, prior, disabled = run("off", False)
            data, prompts, report = run("prefer", True)
            self.assertIsNone(disabled)
            self.assertEqual((data[0], prompts[0]), (original[0], prior[0]))
            self.assertLess(report["after"]["max_directed_overlap"],
                            report["before"]["max_directed_overlap"])
            self.assertEqual(report["after"]["starts"], 2)
            self.assertEqual((data, prompts, report), run("prefer", True))


class OrdinalWorldTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name) / "wind"
        cls.plan = make_plan("easy", seed=42, num_routes=2, num_variants=2, style="plains",
                             ordinal_mode="on", ordinal_template="windmill", ordinal_count=4)
        cls.result = generate(cls.root, cls.plan)
        cls.routes = json.loads(Path(cls.result["routes_path"]).read_bytes())
        cls.saved = json.loads(Path(cls.result["instructions_path"]).read_bytes())

    def test_both_directions_count_the_same_four_visible_buildings(self):
        context = WorldContext.load(self.root)
        members = {k for k, b in context.buildings.items() if b.get("ordinal_member")}
        self.assertEqual(len(members), 4)
        self.assertEqual(len({context.buildings[k]["template_id"] for k in members}), 1)
        self.assertNotIn("the house", {b["building_ref"] for b in context.buildings.values()})
        sides = set()
        views = context.visibility(VISIBILITY_DEFAULTS, cache_ratios=False)
        for route, row in zip(self.routes["routes"], self.saved["routes"]):
            cue, = [e for e in row["events"] if e["metadata"].get("building_ordinal")
                    and e["metadata"]["landmark"]["status"] == "selected"]
            meta = cue["metadata"]
            self.assertEqual(set(meta["counted_building_ids"]), members)
            self.assertEqual(meta["building_ordinal"], 4)
            sides.add(meta["ordinal_side"])
            steps = meta["counted_building_indices"]
            self.assertEqual(steps, sorted(set(steps)))
            self.assertEqual(steps[-1], cue["route_index"])
            for i, bid in enumerate(meta["counted_building_ids"]):
                path = route["path_world"]
                self.assertEqual(tuple(path[steps[i]][::2]), context.scene.frontages[bid])
                span = views.visible_span(bid, path, meta["count_from_index"], steps[i])
                self.assertIsNotNone(span)
                self.assertEqual(span, meta["counted_visible_spans"][i])
            for variant in row["instructions"]:
                noun = meta["ordinal_name"]
                self.assertIn(noun, {"windmill with white sails", "red brick windmill"})
                self.assertIn(f"the fourth {noun} on your " + meta["ordinal_side"], variant["text"])
                self.assertIn(f"count each {noun} on your " + meta["ordinal_side"], variant["text"])
        self.assertEqual(sides, {"left", "right"})

    def test_context_scope_config_keys_and_fresh_replay(self):
        w = WorldContext.load(self.root)
        cfg = RouteConfig.from_world(w, **self.plan["route"])
        self.assertIs(w.anchors, w.anchors)
        self.assertIs(w.graph(), w.graph())
        self.assertIsNot(w.graph(), w.graph(1))
        self.assertIs(w.road_index(cfg), w.road_index(replace(cfg, seed=90)))
        self.assertIsNot(w.road_index(cfg), w.road_index(replace(cfg, bypass_side="right")))
        self.assertIs(w.spatial, w.scene.spatial)
        self.assertIs(w.entrances, w.scene.entrances)
        junctions = w.junctions
        for route in self.routes["routes"]:
            self.assertIsNone(route_environment(w.scene, route, "easy")[1])
            self.assertIs(w.junctions, junctions)
        self.assertEqual(w.environment["junctions"], len(junctions))
        self.assertIs(w.environment, w.environment)
        geometry, obstacles = world_geometry(w)
        self.assertIs(geometry, w.geometry)
        self.assertIs(obstacles, w.obstacles)
        viewer = w.visibility(VISIBILITY_DEFAULTS)
        self.assertIs(viewer, w.visibility(dict(reversed(list(VISIBILITY_DEFAULTS.items())))))
        self.assertIsNot(viewer, w.visibility(dict(VISIBILITY_DEFAULTS, pitch=8)))
        self.assertIsNot(viewer, w.visibility(VISIBILITY_DEFAULTS, cache_ratios=False))
        instruction = InstructionConfig(**self.saved["config"])
        batch = generate_from_data(w, self.routes, instruction)
        self.assertEqual(batch.routes, self.saved["routes"])
        w.release_visibility()
        self.assertIsNot(viewer, w.visibility(VISIBILITY_DEFAULTS))
        self.assertEqual(verify_instructions(instruction)["num_instructions"], 4)

    def test_wrong_settings_and_forged_evidence_fail(self):
        with self.assertRaisesRegex(ValueError, "settings"):
            generate(self.root, make_plan("easy", seed=42, style="plains"), reuse_world=True)
        config = InstructionConfig(**self.saved["config"])
        with self.assertRaisesRegex(ValueError, "Ordinal mode"):
            generate_from_data(WorldContext.load(self.root), self.routes, replace(config, ordinal_mode="off"))
        with TemporaryDirectory() as tmp:
            cfg = replace(config, output_dir=Path(tmp))
            data = json.loads(Path(self.result["instructions_path"]).read_bytes())
            event = next(e for e in data["routes"][0]["events"] if "building_ordinal" in e["metadata"])
            event["metadata"]["counted_building_ids"].reverse()
            cfg.output_path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "counted_building_ids"):
                verify_instructions(cfg)

    def test_road_ids_must_bind_to_the_actual_trajectory(self):
        context = WorldContext.load(self.root)
        geometry = world_geometry(context)
        route = deepcopy(self.routes["routes"][0])
        check_path(geometry, route)
        segments = context.manifest["road_network"]["segments"]
        other = next(s["segment_id"] for s in segments if s["segment_id"] not in route["road_segment_ids"])
        for wrong in (other, "not_in_world"):
            with self.subTest(wrong=wrong):
                route["road_segment_ids"][1] = wrong
                with self.assertRaisesRegex(ValueError, "road segment 2"):
                    check_path(geometry, route)

    def test_equal_length_ordinal_substitution_is_not_a_valid_label(self):
        route = self.routes["routes"][0]
        row = self.saved["routes"][0]
        variant = deepcopy(row["instructions"][0])
        self.assertIn("the fourth ", variant["text"])
        for part in [variant, *variant["sentences"]]:
            part["text"] = part["text"].replace("the fourth ", "the second ")
        ends = list(accumulate(route["edge_distances"]))
        with self.assertRaisesRegex(ValueError, "ordinal landmark text"):
            check_sentence_windows(route, variant, row["events"], ends, False)
