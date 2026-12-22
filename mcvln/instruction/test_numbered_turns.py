"""Ordinal landmarks and footprint-based turn language must agree."""

from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest

from . import (InstructionConfig, InstructionGenerationError, generate_from_data,
               load_templates, verify_instructions)
from .decisions import LandmarkDecisions
from .test_house_instructions import street


class NumberedTurnTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = InstructionConfig(directory.name, seed=42, landmark_mode="semantic")
        self.world, self.route = street()

        # The correct right turn is at x=20. The next right, at x=32, is
        # beside a different house sharing the exact same base name.
        roads = self.world["road_network"]
        next(n for n in roads["nodes"] if n["id"] == "e")["world_pos"] = [32, 5, 0]
        for key, pos in (("g", [36, 5, 0]), ("h", [32, 5, 3])):
            roads["nodes"].append(dict(id=key, world_pos=pos))
            roads["segments"].append(dict(id="e"+key, from_node="e", to_node=key))
        self.world["buildings"] = [
            dict(instance_id="h"+str(i), building_ref="the house", ordinal_house=True,
                 worldgen_tier="core_building", footprint_xz=[x-2, 4, x+2, 8])
            for i, x in enumerate((6, 20, 32), 1)
        ]
        self.route["landmark_requirements"] = dict(min_landmark_decisions=1,
                                                   min_landmark_dependent_junctions=1)

    def test_ordinal_identifies_one_of_two_right_turns(self):
        preview = LandmarkDecisions.from_manifest(self.world).preview(self.route)
        self.assertEqual(preview["landmark_dependent_junctions"], 1)
        self.assertEqual(preview["decisions"][0]["alternative_node_id"], "e")
        for mode in ("anchor", "decision"):
            config = replace(self.config, num_variants=3, granularity=mode)
            result = generate_from_data(self.world, self.route, config)
            second = next(e for e in result.routes[0]["events"] if e["metadata"].get("house_ordinal") == 2)
            self.assertEqual(second["metadata"]["house_reference"], "frontage")
            self.assertEqual(second["metadata"]["counted_house_ids"], ["h1", "h2"])
            self.assertEqual(second["slots"]["turn_relation"], "alongside")
            for variant in result.instructions:
                cue = next(s for s in variant["sentences"] if s["group_id"] == "TURN_BY")
                self.assertIn("when you are alongside the second house on your right.", cue["text"])
                self.assertEqual(cue["text"].count("on your right"), 1)
                self.assertEqual(variant["landmark_counts"], preview)

    def test_old_numbered_turns_replay_without_a_second_side(self):
        self.config.routes_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.routes_path.write_text(json.dumps(self.route), encoding="utf8")
        self.config.manifest_path.write_text(json.dumps(self.world), encoding="utf8")
        old = generate_from_data(self.world, self.route, self.config, templates=load_templates(version="v2"))
        cue = next(s for s in old.instructions[0]["sentences"] if s["group_id"] == "TURN_BY")
        self.assertIn(" by the second house on your right.", cue["text"])
        self.assertNotIn("turn_locator", cue["slots"])
        old.save()
        self.assertEqual(verify_instructions(self.config)["num_routes"], 1)

    def test_spurious_locator_invalidates_a_numbered_turn(self):
        templates = load_templates()
        templates["edge_templates"]["TURN_BY"] = ["Turn {direction} just before you reach {landmark_ref}."]
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_landmark_dependent"):
            generate_from_data(self.world, self.route, self.config, templates=templates)
