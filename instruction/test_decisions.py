"""A turn by a building is not necessarily a choice between two similar roads."""

from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from . import (InstructionConfig, InstructionGenerationError, generate_from_data,
               generate_instructions, load_templates, verify_instructions)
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

    def test_two_turns_one_alternative_in_every_variant(self):
        expected = self.preview()
        self.assertEqual(expected["landmark_decisions"], 2)
        self.assertEqual(expected["landmark_dependent_junctions"], 1)
        self.assertEqual([d["alternative_node_id"] for d in expected["decisions"]], ["e", None])
        for returning in (False, True):
            config = replace(self.config, num_variants=3, return_to_start=returning, granularity="decision")
            result = generate_from_data(self.manifest, self.route, config)
            for variant in result.instructions:
                self.assertEqual(variant["landmark_counts"], expected)

    def test_alternative_must_be_connected_straight_and_offer_same_turn(self):
        self.roads[3]["centerline"] = [[8, 8], [10, 8], [10, 7], [18, 7], [18, 8], [20, 8]]
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 0)
        del self.roads[3]["centerline"]
        self.manifest["road_network"]["nodes"][5]["world_pos"][2] = 3  # left only at e
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 0)
        self.roads.pop(3)  # b becomes a forced bend
        self.assertEqual(self.preview()["landmark_decisions"], 1)

    def test_prop_or_building_beside_both_roads_cannot_disambiguate(self):
        self.buildings[0]["worldgen_tier"] = "prop"
        self.assertEqual(self.preview()["landmark_decisions"], 2)
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 0)
        self.buildings[0]["worldgen_tier"] = "core_building"
        self.buildings[0]["footprint_xz"][2] = 18
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 0)
        self.route["landmark_preview"] = dict(landmark_decisions=2, landmark_dependent_junctions=1)
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_landmark_dependent"):
            generate_from_data(self.manifest, self.route, self.config)

    def test_same_name_farther_down_the_road_makes_the_choice_ambiguous(self):
        nodes = self.manifest["road_network"]["nodes"]
        nodes.extend([dict(id="i", world_pos=[42, 1, 8]), dict(id="j", world_pos=[42, 1, 15]),
                      dict(id="k", world_pos=[49, 1, 8])])
        self.roads.extend(dict(id=a+b, from_node=a, to_node=b) for a, b in ("gi", "ij", "ik"))
        self.buildings.append(dict(id="other", building_ref="the town hall", center=[44, 1, 5]))
        self.assertEqual(self.preview()["landmark_decisions"], 2)
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 0)

    def test_special_building_vs_freestanding_sculpture(self):
        self.buildings[0].update(worldgen_tier="special_landmark", structure_kind="complete_building")
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 1)
        self.buildings[0].update(structure_kind="standalone_landmark")
        self.assertEqual(self.preview()["landmark_dependent_junctions"], 0)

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

    def test_blocked_turn_does_not_overwrite_an_existing_batch(self):
        grid = np.zeros((32, 8, 32), dtype=np.uint16)
        for item in self.buildings:
            x, z, end_x, end_z = item["footprint_xz"]
            item["bbox"] = dict(min=[x, 1, z], max=[end_x, 4, end_z])
            grid[x:end_x+1, 1:5, z:end_z+1] = 1
        grid[:, :, 7] = 1  # opaque wall between the approach and the town hall
        self.assertEqual(self.preview()["landmark_decisions"], 2)
        np.savez(self.config.map_dir / "voxels.npz", grid=grid, origin=[0, 0, 0],
                 surface_y=0, block_names=["minecraft:air", "minecraft:stone"])
        self.config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf8")
        self.config.routes_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.routes_path.write_text(json.dumps(self.route), encoding="utf8")
        self.config.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.output_path.write_bytes(b"previous")
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_landmark_decisions"):
            generate_instructions(self.config)
        self.assertEqual(self.config.output_path.read_bytes(), b"previous")

    def test_no_bypass_through_legacy_mode(self):
        with self.assertRaisesRegex(InstructionGenerationError, "planned instructions"):
            generate_from_data(self.manifest, self.route, self.config, legacy=True)

    def test_confirmations_and_ambiguous_names_do_not_count(self):
        self.buildings.append(dict(id="hill", building_ref="the hill", center=[4, 1, 5]))
        self.assertEqual(self.preview()["landmark_decisions"], 2)
        self.buildings.append(dict(id="other", building_ref="the town hall", center=[8, 1, -6]))
        self.assertEqual(self.preview()["landmark_decisions"], 1)
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_landmark_decisions"):
            generate_from_data(self.manifest, self.route, self.config)
