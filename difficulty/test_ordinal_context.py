"""End-to-end checks against real street geometry and an actual voxel grid."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from common.world_context import WorldContext
from dataset_tools.validation import world_geometry
from instruction import InstructionConfig, generate_from_data, verify_instructions
from instruction.config import VISIBILITY_DEFAULTS
from route_generation import RouteConfig
from .environment import route_environment
from .pipeline import generate
from .profiles import make_plan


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
                self.assertIn("the fourth windmill on your " + meta["ordinal_side"], variant["text"])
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
