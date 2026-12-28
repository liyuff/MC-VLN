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

    def test_crossroads_compare_two_other_mains_and_say_to_turn(self):
        roads = self.manifest["road_network"]
        roads["nodes"].append(dict(id="e", world_pos=[0, 1, 12]))
        roads["segments"].append(dict(id="be", from_node="b", to_node="e"))
        for segment in roads["segments"]:
            segment["kind"] = "main"
        # The excluded straight road is actually closer to the bakery than either turn.
        self.manifest["buildings"][0]["footprint_xz"] = [-10, 11, -9, 13]
        record = self.output()
        cue = record["instructions"][0]["sentences"][0]
        self.assertEqual(cue["group_id"], "NEAREST_ROAD")
        self.assertIn("turn onto", cue["text"].lower())
        self.assertNotRegex(cue["text"].lower(), r"\b(left|right)\b")
        info = next(e["metadata"]["road_relation"] for e in record["events"]
                    if "road_relation" in e["metadata"])
        self.assertEqual(info["excluded_straight_segment_id"], "be")
        self.assertEqual(set(info["distances"]), {"bc", "bd"})
        self.assertEqual(info["outgoing_segment_id"], "bc")
        info["distances"]["be"] = 99
        with self.assertRaisesRegex(ValueError, "nearest-road"):
            check_record(self.route, record, self.cfg)

    def test_lone_side_road_cannot_satisfy_the_minimum(self):
        roads = self.manifest["road_network"]
        roads["nodes"][-1]["world_pos"] = [0, 1, 12]
        for segment in roads["segments"]:
            segment["kind"] = "main"
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_road_relation_decisions"):
            self.output()
        self.cfg.min_road_relation_decisions = 0
        self.cfg.road_relation_probability = 1
        variant = self.output()["instructions"][0]
        self.assertEqual(variant["road_relation_counts"], dict(eligible=0, selected=0, filled=0))
        self.assertNotIn("NEAREST_ROAD", [s["group_id"] for s in variant["sentences"]])

    def test_straight_main_gets_no_nearest_cue_but_v1_replays_it(self):
        roads = self.manifest["road_network"]
        roads["nodes"][2]["world_pos"] = [0, 1, 10]
        for segment in roads["segments"]:
            segment["kind"] = "main"
        self.route["path_world"] = [[0, 1, z] for z in range(-12, 11)]
        self.manifest["buildings"][0]["footprint_xz"] = [-4, 7, -2, 9]
        self.cfg.min_road_relation_decisions = 0
        self.cfg.road_relation_probability = 1
        self.assertEqual(self.output()["instructions"][0]["road_relation_counts"]["eligible"], 0)
        self.cfg.road_choice_version = 1
        self.assertEqual(self.output()["instructions"][0]["sentences"][0]["group_id"], "NEAREST_ROAD")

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

    def test_custom_radius_uses_the_nearest_footprint_edge(self):
        self.cfg.min_road_relation_decisions = 0
        self.cfg.road_relation_probability = 1
        for node in self.manifest["road_network"]["nodes"]:
            node["world_pos"][0] += 7
        for point in self.route["path_world"]:
            point[0] += 7
        # 7 - (-1e-16) rounds to exactly 7. The footprint is in the negative cell.
        self.manifest["buildings"][0]["footprint_xz"] = [-42, 0, -1e-16, 1]
        for radius, expected in ((6., 0), (7., 1), (24., 1)):
            with self.subTest(radius=radius):
                self.cfg.visibility["landmark_max_distance"] = radius
                variant = self.output()["instructions"][0]
                self.assertEqual(variant["road_relation_counts"]["eligible"], expected)

    def test_gap_hint_does_not_replace_nearest_road_decision(self):
        from world_generation.obstacles import template_fields

        roads = self.manifest["road_network"]
        # Extend the approach to fit the obstacle clearance; preserve the T and its exits.
        self.route["path_world"] = [[0, 5, z] for z in range(-32, 1)] + [[-x, 5, 0] for x in range(1, 11)]
        self.route["edge_distances"] = [32, 10]
        for node in roads["nodes"]:
            node["world_pos"][1] = 5
        roads["nodes"][0]["world_pos"] = [0, 5, -32]
        for segment in roads["segments"]:
            segment["segment_id"] = segment.pop("id")
        roads["segments"][0].update(axis="z", kind="main", width=3,
                                     centerline=[[0, 5, -32], [0, 5, 0]])
        center = [0, 5, -16]
        site = dict(obstacle_id="o1", road_segment_id="ab", kind="jump", center=center, axis="z",
                    **template_fields(center, "z", "jump", "lava_trench"))
        roads.update(surface_y=4, obstacle_mode="lava", obstacles=[site])
        self.route["obstacles"] = [dict(site, path_index=16, direction=[0, 1], side=None, reference_side=None)]
        hidden = self.output()
        self.cfg.obstacle_hint = "on"
        shown = self.output()
        self.assertEqual(hidden["events"], shown["events"])
        a, b = (r["instructions"][0]["sentences"][0] for r in (hidden, shown))
        self.assertEqual((a["group_id"], b["group_id"]), ("NEAREST_ROAD", "NEAREST_ROAD"))
        self.assertNotRegex(a["text"].lower(), "sprint|lava|jump")
        self.assertEqual(b["text"].lower(), "jump across the lava trench, then " + a["text"].lower())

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
