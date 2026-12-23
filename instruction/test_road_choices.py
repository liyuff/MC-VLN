"""Behavioral checks for nearest-road language on a finite T junction."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from . import InstructionConfig, generate_from_data, InstructionGenerationError
from .road_choices import winning_gap
from .validation import check_record


class NearestCueTests(unittest.TestCase):
    def setUp(self):
        self.cfg = InstructionConfig(".", seed=7, instruction_difficulty="medium",
                                     road_relation_probability=0, landmark_mode="voxel")
        points = {"a": (0, -12), "b": (0, 0), "c": (-10, 0), "d": (10, 0)}
        self.manifest = dict(road_network=dict(
            nodes=[dict(id=k, world_pos=[x, 1, z]) for k, (x, z) in points.items()],
            segments=[dict(id=i+j, from_node=i, to_node=j) for i,j in ("ab", "bc", "bd")]),
            buildings=[dict(id="bakery", building_ref="the bakery", worldgen_tier="core_building",
                            footprint_xz=[-9, 2, -7, 4])])
        self.route = dict(world_id="w", route_id="r", anchor_ids=list("abc"),
                          road_segment_ids=["ab", "bc"], edge_distances=[12, 10],
                          path_world=[[0, 1, z] for z in range(-12,1)]+[[-x,1,0] for x in range(1,11)])
        # Stub only the voxel query. Real grids are covered separately by the batch runs.
        visibility = patch(__package__ + ".visibility.VisibilityIndex")
        self.visible = visibility.start().return_value.visible_span
        self.addCleanup(visibility.stop)
        self.visible.side_effect = lambda bid, path, a, b: [a, b-1] if b-a >= 4 else None

    def output(self):
        return generate_from_data(self.manifest, self.route, self.cfg).routes[0]

    def test_limit_ties_and_tolerance(self):
        for near, far, minimum, accepted in ((12, 15, 3, True), (12.1, 16, 3, False),
                                             (3, 5.99, 3, False), (3, 3, 0, False),
                                             (4, 1, 0, False)):
            self.assertEqual(winning_gap({"a":near, "b":far}, "a", minimum, 12) is not None,
                             accepted)
        self.assertIsNone(winning_gap({"a":1}, "a", 0, 12))

    def test_floor_and_deterministic_variants(self):
        self.cfg.num_variants = 3
        a = self.output()
        self.assertEqual(a, self.output())
        for variant in a["instructions"]:
            self.assertEqual(variant["road_relation_counts"], dict(eligible=1, selected=1, filled=1))
            sentence = variant["sentences"][0]
            self.assertEqual(sentence["group_id"], "NEAREST_ROAD")
            self.assertEqual(sentence["slots"]["direction"], "right")
            self.assertIn("the bakery", sentence["text"])
            self.assertNotRegex(sentence["text"], r"\b(left|right)\b")
            self.assertEqual(sentence["landmark_mentions"][0]["building_id"], "bakery")

    def test_invisible_duplicate_wrong_or_close_falls_back(self):
        self.cfg.min_road_relation_decisions = 0
        self.cfg.road_relation_probability = 1
        b = self.manifest["buildings"][0]
        for box in ([7,2,9,4], [-1,1,1,3], [-2,2,-1,3]):
            b["footprint_xz"] = box
            self.assertNotIn("NEAREST_ROAD", [s["group_id"] for s in self.output()["instructions"][0]["sentences"]])
        b["footprint_xz"] = [-9,2,-7,4]
        self.manifest["buildings"].append(dict(b,id="other",footprint_xz=[7,2,9,4]))
        self.assertEqual(self.output()["instructions"][0]["road_relation_counts"]["selected"],0)
        self.manifest["buildings"].pop()
        self.visible.side_effect = lambda *args: None
        self.assertEqual(self.output()["instructions"][0]["road_relation_counts"]["selected"],0)

    def test_no_silent_downgrade(self):
        self.cfg.min_road_relation_decisions = 2
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_road_relation_decisions"):
            self.output()
        self.cfg.landmark_mode = "semantic"
        with self.assertRaisesRegex(ValueError, "voxels.npz"):
            self.output()

    def test_ordinal_house_needs_its_number_and_side(self):
        # This template uses "the house" only as the base for a numbered cue.
        self.manifest["buildings"][0].update(building_ref="the house", ordinal_house=True)
        self.cfg.min_road_relation_decisions = 0
        self.cfg.road_relation_probability = 1
        variant = self.output()["instructions"][0]
        self.assertEqual(variant["road_relation_counts"]["eligible"], 0)
        self.assertNotIn("closest to the house", variant["text"])

    def test_keep_ordinal_turn_that_identifies_the_destination(self):
        from .test_house_instructions import street
        self.manifest, self.route = street()
        self.manifest["buildings"].append(dict(
            instance_id="bakery", building_ref="the bakery", worldgen_tier="core_building",
            footprint_xz=[18, 3, 18, 5]))
        # The bakery becomes visible only on the final approach to the turn.
        self.visible.side_effect = lambda bid, path, a, b: (
            [a, b-1] if b-a >= 4 and (bid != "bakery" or a >= 11) else None)
        self.cfg.min_road_relation_decisions = 0
        self.cfg.road_relation_probability = 1
        self.cfg.road_min_distance_gap = 1
        text = self.output()["instructions"][0]["text"]
        self.assertIn("the second house on your right", text)
        self.assertIn("that house", text)

    def test_bad_distance_or_label_rejected(self):
        a = self.output()
        for part in ("road", "distance", "name"):
            bad = deepcopy(a)
            evidence = next(e["metadata"]["road_relation"] for e in bad["events"]
                            if e["metadata"].get("road_relation"))
            if part == "road":
                evidence["outgoing_segment_id"] = "bd"
            elif part == "name":
                evidence["building_ref"] = "the station"
            else:
                evidence["distances"]["bd"] = 0
            with self.assertRaisesRegex(ValueError, "nearest-road"):
                check_record(self.route, bad, self.cfg)
