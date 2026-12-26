"""A spur endpoint is not an instruction to keep searching for a main T-junction."""
import unittest
from unittest.mock import patch

from . import InstructionConfig, generate_from_data
from .return_to_start import RETURN_CUE
from .validation import check_record


class DestinationPathTest(unittest.TestCase):
    def setUp(self):
        points = {"a": (0, -12), "b": (0, 0), "c": (-4, 0), "d": (0, 8)}
        self.roads = dict(
            nodes=[dict(id=k, world_pos=[x, 5, z]) for k, (x, z) in points.items()],
            segments=[dict(id="ab", from_node="a", to_node="b", kind="main"),
                      dict(id="bd", from_node="b", to_node="d", kind="main"),
                      dict(id="bc", from_node="b", to_node="c", kind="spur", target_building_id="p")])
        self.entry = dict(id="front", role="street_connection", approach_world_pos=[-4, 5, 0],
                          connected_road_segment_id="bc")
        self.target = dict(id="p", building_ref="the palm trees", worldgen_tier="core_building",
                           entrances=[self.entry], footprint_xz=[-10, -4, -5, 4])
        self.world = dict(road_network=self.roads, buildings=[self.target])
        self.route = dict(world_id="w", route_id="r", anchor_ids=list("abc"),
                          road_segment_ids=["ab", "bc"], edge_distances=[12, 4],
                          start_anchor_id="a", goal_anchor_id="c", goal_building_id="p",
                          path_world=[[0, 5, z] for z in range(-12, 1)] + [[-x, 5, 0] for x in range(1, 5)])
        self.cfg = InstructionConfig(".", seed=42, landmark_mode="voxel")
        vis = patch(__package__ + ".visibility.VisibilityIndex")
        self.view = vis.start().return_value.visible_span
        self.addCleanup(vis.stop)
        self.view.side_effect = lambda bid, path, start, end: [start, end - 1] if end - start >= 4 else None

    def generate(self):
        return generate_from_data(self.world, self.route, self.cfg).routes[0]

    def test_named_spur_and_stop_are_aligned_to_separate_intervals(self):
        self.cfg.num_variants = 4
        for granularity in ("anchor", "decision"):
            self.cfg.granularity = granularity
            out = self.generate()
            for variant in out["instructions"]:
                self.assertEqual(variant["text"],
                                 "Turn right onto the short path leading to the palm trees and stop there.")
                first, last = variant["sentences"]
                self.assertEqual([first["path_span"], last["path_span"]], [[0, 12], [12, 16]])
                self.assertEqual(first["landmark_mentions"][0]["expected_visible_span"], [0, 11])
                self.assertEqual(first["landmark_mentions"][0]["role"], "decision")
                self.assertEqual(last["landmark_mentions"][0]["role"], "destination")
        out["events"][-1]["metadata"]["stop_after_turn"] = "wrong"
        with self.assertRaisesRegex(ValueError, "spur stop"):
            check_record(self.route, out, self.cfg)

    def test_road_node_turnaround_uses_its_connected_target(self):
        del self.route["goal_building_id"]
        self.cfg.return_to_start = True
        self.target["building_ref"] = "the footbridge"
        out = self.generate()
        self.assertEqual(out["instructions"][0]["text"],
                         "Turn right onto the short path leading to the footbridge. "
                         "Continue to the end of the path. " + RETURN_CUE)
        self.assertEqual(out["turnaround_index"], 16)

    def test_hidden_or_ambiguous_spur_does_not_invent_a_cue(self):
        del self.route["goal_building_id"]
        self.view.side_effect = lambda bid, path, start, end: [12, 15] if end > 12 else None
        first = self.generate()["instructions"][0]["sentences"][0]
        self.assertEqual(first["text"], "Turn right onto the short path.")
        self.assertFalse(first["landmark_mentions"])
        self.view.side_effect = None
        self.view.return_value = [0, 11]
        self.world["buildings"].append(dict(id="other", building_ref="the palm trees",
                                            footprint_xz=[-12, 7, -8, 11]))
        self.assertEqual(self.generate()["instructions"][0]["sentences"][0], first)

    def test_door_still_requires_stopping_in_front(self):
        self.entry["door_world_positions"] = [[-6, 5, 0]]
        first, last = self.generate()["instructions"][0]["sentences"]
        self.assertEqual(first["group_id"], "SPUR_TURN")
        self.assertEqual(last["group_id"], "ARRIVE_IN_FRONT")
        self.assertIn("in front of the entrance", last["text"])

    def test_ordinary_t_and_old_replay_keep_the_original_junction(self):
        self.cfg.spur_turn_version = 1
        old = self.generate()
        self.assertIn("T-junction", old["instructions"][0]["text"])
        self.cfg.spur_turn_version = 2
        self.entry["connected_road_segment_id"] = "other"
        self.assertEqual(self.generate(), old)
        self.entry["connected_road_segment_id"] = "bc"
        self.roads["segments"][-1]["kind"] = "main"
        self.assertEqual(self.generate(), old)
