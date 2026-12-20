"""A turn by a building is not necessarily a choice between two similar roads."""

from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest

from . import (InstructionConfig, InstructionGenerationError, generate_from_data,
               load_templates, verify_instructions)
from .decisions import LandmarkDecisions


class DecisionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = InstructionConfig(folder.name, seed=42)
        # East to b, south to c, east to d. Continuing past b offers another
        # right at e, whereas c is the only left on the second approach.
        points = dict(a=(0, 8), b=(8, 8), c=(8, 20), d=(20, 20), e=(20, 8),
                      f=(20, 13), g=(25, 8), h=(0, 20))
        nodes = [dict(id=k, world_pos=[x, 1, z]) for k, (x, z) in points.items()]
        self.roads = [dict(id=a+b, from_node=a, to_node=b)
                      for a, b in ("ab", "bc", "cd", "be", "ef", "eg", "ch")]
        self.buildings = [
            dict(id="hall", building_ref="the town hall", worldgen_tier="core_building",
                 footprint_xz=[10, 4, 12, 6]),
            dict(id="barn", building_ref="the barn", worldgen_tier="core_building",
                 footprint_xz=[4, 22, 6, 24]),
        ]
        self.manifest = dict(buildings=self.buildings, road_network=dict(nodes=nodes, segments=self.roads))
        path = ([[x, 1, 8] for x in range(9)] + [[8, 1, z] for z in range(9, 21)]
                + [[x, 1, 20] for x in range(9, 21)])
        self.route = dict(world_id="w", route_id="r", anchor_ids=list("abcd"), path_world=path,
                          edge_distances=[8, 12, 12], road_segment_ids=["ab", "bc", "cd"],
                          landmark_requirements=dict(min_landmark_decisions=2,
                                                     min_landmark_dependent_junctions=1))

    def preview(self):
        return LandmarkDecisions.from_manifest(self.manifest).preview(self.route)

    def test_approach_side_is_independent_of_turn_direction(self):
        self.roads[0]["centerline"] = [[8, 8], [0, 8]]
        for mode in ("anchor", "decision"):
            config = replace(self.config, num_variants=4, granularity=mode)
            for variant in generate_from_data(self.manifest, self.route, config).instructions:
                right, left = variant["sentences"][:2]
                self.assertEqual(right["slots"]["direction"], "right")
                self.assertIn("just before you reach the town hall on your left.", right["text"])
                self.assertEqual(left["slots"]["direction"], "left")
                self.assertIn("just before you reach the barn on your right.", left["text"])
                self.assertEqual(variant["landmark_counts"], self.preview())

    def test_passed_overlapping_and_unknown_footprints(self):
        self.route.pop("landmark_requirements")

        def first():
            out = generate_from_data(self.manifest, self.route, self.config)
            return out.instructions[0]["sentences"][0]["text"]

        self.buildings[0]["footprint_xz"] = [1, 4, 5, 6]
        self.assertTrue(first().startswith("Go past the town hall on your left, then "))
        self.buildings[0]["footprint_xz"] = [7.6, 4, 7.9, 6]
        self.assertIn("just after you pass the town hall on your left.", first())
        self.buildings[0]["footprint_xz"] = [1, 4, 9, 6]
        self.assertIn("when you are alongside the town hall on your left.", first())
        self.buildings[0]["footprint_xz"] = [10, 6, 12, 10]
        self.assertIn("just before you reach the town hall.", first())
        del self.buildings[0]["footprint_xz"]
        self.buildings[0]["center"] = [11, 1, 5]
        self.assertIn(" by the town hall.", first())

    def test_old_planned_turns_replay_without_new_slots(self):
        self.config.routes_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.routes_path.write_text(json.dumps(self.route), encoding="utf8")
        self.config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf8")
        old = generate_from_data(self.manifest, self.route, self.config, templates=load_templates(version="v2"))
        self.assertIn(" by the town hall.", old.instructions[0]["text"])
        self.assertNotIn("turn_locator", old.instructions[0]["sentences"][0]["slots"])
        old.save()
        self.assertEqual(verify_instructions(self.config)["num_routes"], 1)

    def test_final_text_must_use_landmark_without_other_locator(self):
        templates = load_templates(self.config.templates_path)
        for text, reason in (("Turn {direction}.", "too_few_landmark_decisions"),
                             ("Turn {direction} just after you pass {landmark_ref} on your left.",
                              "too_few_landmark_dependent"),
                             ("Turn {direction} at the second junction by {landmark_ref}.",
                              "too_few_landmark_dependent")):
            templates["edge_templates"]["TURN_BY"] = [text]
            with self.subTest(text=text), self.assertRaisesRegex(InstructionGenerationError, reason):
                generate_from_data(self.manifest, self.route, self.config, templates=templates)
