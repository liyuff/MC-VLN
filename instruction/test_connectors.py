"""A road edge may begin or end outside its printed road segment."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from . import InstructionConfig, extract_events, generate_from_data
from .generator import _LandmarkShortfall
from .return_to_start import RETURN_CUE, return_route
from .validation import check_connector_turns, check_record, check_sentence_windows


class EntranceTurns(unittest.TestCase):
    def setUp(self):
        # The first eleven moves belong to ONE road edge, with a right turn at step 4.
        path = [[x, 5, 7] for x in range(4, 0, -1)] + [[0, 5, z] for z in range(7, -6, -1)]
        positions = {"n": (0, 10), "cross": (0, 0), "end": (0, -5),
                     "east": (8, 0), "west": (-8, 0)}
        roads = [(a, "cross") for a in ("n", "east", "west")] + [("cross", "end")]
        entry = dict(entrance_id="side", approach_world_pos=path[0], is_primary=False,
                     role="exterior_candidate")
        self.world = dict(
            road_network=dict(
                nodes=[dict(id=k, world_pos=[x, 5, z]) for k, (x, z) in positions.items()],
                segments=[dict(id=a+b, from_node=a, to_node=b, kind="main",
                               axis="x" if a in ("east", "west") else "z") for a, b in roads]),
            buildings=[dict(instance_id="mill", building_ref="the windmill", entrances=[entry],
                            footprint_xz=[5, 5, 12, 9])])
        door = dict(anchor_id="door", source_kind="building", source_id="mill",
                    anchor_type="building_approach", world_pos=path[0])
        others = [dict(anchor_id=k, source_kind="road_node", source_id=k, anchor_type="intersection",
                       world_pos=[0, 5, positions[k][1]]) for k in ("cross", "end")]
        self.route = dict(world_id="snow", route_id="case", num_steps=len(path)-1,
                          start_anchor_id="door", goal_anchor_id="end", anchors=[door, *others],
                          anchor_ids=["door", "cross", "end"], road_segment_ids=["ncross", "crossend"],
                          path_world=path, edge_distances=[11, 5])
        self.cfg = InstructionConfig(".", seed=4, num_variants=2, landmark_mode="semantic")

    def render(self):
        return generate_from_data(self.world, self.route, self.cfg).routes[0]

    def test_on_ramp_has_its_own_interval_and_does_not_move_the_graph(self):
        original = deepcopy(self.route)
        for granularity in ("anchor", "natural"):
            for back in (False, True):
                self.cfg.granularity = granularity
                self.cfg.return_to_start = back
                record = self.render()
                event = record["events"][1]
                self.assertEqual((event["type"], event["route_index"]), ("CONNECTOR_TURN", 4))
                for item in record["instructions"]:
                    first, second = item["sentences"][:2]
                    self.assertEqual(first["text"], "Walk to the road and turn right onto it.")
                    self.assertEqual(first["path_span"], [0, 4])
                    self.assertEqual(second["path_span"], [4, 11])
                    self.assertIn("straight", second["text"].lower())
                    if back:
                        self.assertEqual(item["sentences"][-1]["text"], RETURN_CUE)
                        full = return_route(self.route, record)
                        ends = check_sentence_windows(full, item, record["events"], [11, 16, 32], True)
                        self.assertEqual(ends, [4, 11, 16, 32])
                self.assertEqual(self.route, original)

    def test_reverse_approach_needs_a_visible_destination_before_the_turn(self):
        for key in ("anchor_ids", "anchors", "path_world", "edge_distances", "road_segment_ids"):
            self.route[key].reverse()
        self.route.update(start_anchor_id="end", goal_anchor_id="door")
        self.cfg.landmark_mode = "voxel"
        with patch(__package__ + ".visibility.VisibilityIndex") as vis:
            view = vis.return_value.visible_span
            view.side_effect = lambda bid, path, start, end: [start, end - 1] if end > start + 2 else None
            rec = self.render()
            event, = [e for e in rec["events"] if e["type"] == "CONNECTOR_TURN"]
            self.assertEqual((event["route_index"], event["slots"]["direction"]), (12, "left"))
            cue = rec["instructions"][0]["sentences"][-2]
            self.assertIn("the windmill", cue["text"])
            self.assertEqual(cue["path_span"], [5, 12])
            view.side_effect = lambda bid, path, start, end: [13, 15] if end == 16 else None
            with self.assertRaisesRegex(_LandmarkShortfall, "unidentified_entrance_turn"):
                self.render()

    def test_old_labels_replay_but_cannot_mask_an_omitted_turn(self):
        self.cfg.connector_turn_version = 1
        archived = self.render()
        self.assertEqual(archived["instructions"][0]["sentences"][0]["path_span"], [0, 11])
        with self.assertRaisesRegex(ValueError, "Missing or extra"):
            check_connector_turns(self.route, archived["events"])
        self.cfg.connector_turn_version = 2
        with self.assertRaisesRegex(ValueError, "Missing or extra"):
            check_record(self.route, archived, self.cfg)
        rec = self.render()
        rec["events"][1]["slots"]["direction"] = "left"
        with self.assertRaisesRegex(ValueError, "disagrees with path"):
            check_record(self.route, rec, self.cfg)

    def test_complex_dogleg_is_resampled_instead_of_claiming_a_straight_road(self):
        self.route["path_world"][4] = [1, 5, 6]
        with self.assertRaisesRegex(_LandmarkShortfall, "ambiguous_entrance_connector"):
            self.render()

    def test_shared_anchors_keep_the_same_maneuver_in_planned_mode(self):
        expected = self.render()
        lookup = {a["anchor_id"]: a for a in self.route.pop("anchors")}
        data = dict(routes=[self.route], anchors=lookup)
        found = generate_from_data(self.world, data, self.cfg).routes[0]
        self.assertEqual(found, expected)
        self.assertNotIn("anchors", self.route)
        events = extract_events(self.route, self.world, anchors=lookup, planned=True)
        self.assertEqual([e.route_index for e in events if e.type == "CONNECTOR_TURN"], [4])
        self.assertFalse(any(e.type == "CONNECTOR_TURN" for e in
                             extract_events(self.route, self.world, anchors=lookup, planned=True,
                                            connector_turns=False)))

    def test_shared_entrance_reuses_geometry_without_splitting_the_graph(self):
        from . import RouteContext
        from .generator import _InstructionBatch

        expected = self.render()
        lookup = {a["anchor_id"]: a for a in self.route.pop("anchors")}
        original = deepcopy(self.route)
        batch = _InstructionBatch(self.world, self.cfg)
        context = RouteContext.build(batch.scene, self.route, anchors=lookup)
        for _ in range(2):
            found = batch.generate(self.route, anchors=lookup, route_context=context).routes[0]
            self.assertEqual(found, expected)
            self.assertEqual([e["route_index"] for e in found["events"] if e["type"] == "CONNECTOR_TURN"], [4])
            self.assertEqual(context.edge_ends, (11, 16))
            self.assertEqual(self.route, original)
        lookup["door"]["world_pos"] = [42, 5, 7]
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            batch.generate(self.route, anchors=lookup, route_context=context)

    def test_dictionary_anchors_and_mirrored_direction(self):
        self.route["anchors"] = {a["anchor_id"]: a for a in self.route["anchors"]}
        for p in self.route["path_world"]:
            p[0] = -p[0]
        self.assertEqual(self.render()["events"][1]["slots"]["direction"], "left")
