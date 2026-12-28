"""Signed 45-degree transitions, independent of the world builder."""
import unittest
from dataclasses import replace
from math import sqrt

from . import InstructionConfig, InstructionGenerationError, generate_from_data
from .relations import landmark_side
from .return_to_start import return_route
from .test_visibility import village
from .validation import check_events


class DiagonalTests(unittest.TestCase):
    def setUp(self):
        path = ([[i, 5, 0] for i in range(7)]
                + [[6+i, 5, i] for i in range(1, 7)]
                + [[12+i, 5, 6] for i in range(1, 7)])
        self.route = dict(route_id="r", world_id="test", path_world=path, num_steps=18,
                          anchor_ids=list("abcd"), road_segment_ids=["ab", "bc", "cd"],
                          start_anchor_id="a", goal_anchor_id="d", edge_distances=[6]*3,
                          length_blocks=12+6*sqrt(2), diagonal_segments=1)
        points = {k: path[i*6] for i, k in enumerate("abcd")}
        points["e"] = [16, 5, 0]
        nodes = [dict(id=k, world_pos=v, kind="intersection" if k in "bc" else "endpoint")
                 for k, v in points.items()]
        roads = [dict(id=a+b, from_node=a, to_node=b, axis="diag" if a+b == "bc" else "x",
                      centerline=[points[a], points[b]]) for a, b in ("ab", "bc", "cd", "be")]
        self.manifest = dict(road_network=dict(nodes=nodes, segments=roads, geometry="diagonal"))
        self.config = InstructionConfig(".", seed=42, num_variants=4, landmark_mode="semantic")

    def test_signed_turns_and_round_trip(self):
        for returning in (False, True):
            config = replace(self.config, return_to_start=returning)
            record = generate_from_data(self.manifest, self.route, config).routes[0]
            enter, leave = [e for e in record["events"] if e["type"] == "JUNCTION"]
            self.assertEqual([enter["metadata"]["turn_angle_degrees"],
                              leave["metadata"]["turn_angle_degrees"]], [45, -45])
            self.assertEqual(enter["slots"]["junction_kind"], "junction")
            self.assertEqual(leave["slots"]["junction_kind"], "bend")
            for variant in record["instructions"]:
                self.assertEqual(len(variant["sentences"]), 3 + int(returning))
                a, b = variant["sentences"][:2]
                self.assertEqual(a["slots"]["diagonal_transition"], "enter")
                self.assertEqual(b["slots"]["diagonal_transition"], "exit")
                self.assertIn("right", a["text"])
                self.assertIn("left", b["text"])
                self.assertIn("diagonal road", a["text"])
                self.assertNotIn("T-junction", a["text"])
            if returning:
                result = return_route(self.route, record)
                self.assertEqual(result["diagonal_segments"], 2)
                self.assertEqual(result["length_blocks"], 2*self.route["length_blocks"])
                self.assertEqual(result["num_steps"], 36)

    def test_landmark_precedes_an_uninterrupted_diagonal_maneuver(self):
        self.manifest["buildings"] = [
            dict(instance_id="tower", building_ref="the brick water tower",
                 footprint_xz=[4, -5, 7, -2], entrances=[])]
        for mode in ("anchor", "natural"):
            cfg = replace(self.config, granularity=mode)
            row = generate_from_data(self.manifest, self.route, cfg).routes[0]
            old = generate_from_data(self.manifest, self.route, replace(cfg, variant_version=1)).routes[0]
            self.assertEqual(row["events"], old["events"])
            for current, previous in zip(row["instructions"], old["instructions"], strict=True):
                a, b = current["sentences"][0], previous["sentences"][0]
                self.assertEqual(a["event_span"], b["event_span"])
                self.assertEqual(a["path_span"], b["path_span"])
                self.assertEqual(a["slots"]["direction"], "right")
                self.assertIn("the brick water tower on your left", a["text"])
                self.assertRegex(a["text"], r"on your left, (bear|turn slightly) right onto the diagonal road\.$")
                self.assertIn("on your left onto the diagonal road.", b["text"])

    def test_sharp_turn_or_wrong_angle_must_fail(self):
        record = generate_from_data(self.manifest, self.route, self.config).routes[0]
        turn = next(e for e in record["events"] if e["type"] == "JUNCTION")
        turn["metadata"]["turn_angle_degrees"] = 90
        with self.assertRaisesRegex(ValueError, "45-degree"):
            check_events(self.route["path_world"], record["events"], False)
        for p in self.route["path_world"][7:]:
            p[0] = 12 - p[0]
        with self.assertRaisesRegex(InstructionGenerationError, "45-degree"):
            generate_from_data(self.manifest, self.route, self.config)

    def test_diagonal_side_and_full_footprint(self):
        heading = ((-1, -1), (0, 0), (1, 1))
        self.assertEqual(landmark_side(*heading, (-3, 3), (-4, 2, -2, 4)), "right")
        self.assertEqual(landmark_side(*heading[::-1], (-3, 3), (-4, 2, -2, 4)), "left")
        self.assertIsNone(landmark_side(*heading, (-1, 1), (-3, -1, 1, 3)))

    def test_contiguous_diagonal_visibility_uses_true_length(self):
        index = village()
        index.visible_ratio = lambda key, pos, yaw: 1 if yaw == -45 else 0
        path = [(i, 1, i) for i in range(5)]
        self.assertIsNone(index.visible_span("inn", path, 0, 3))
        self.assertEqual(index.visible_span("inn", path, 0, 4), [0, 3])
        self.assertIsNone(index.visible_span("inn", path[::2], 0, 2))
