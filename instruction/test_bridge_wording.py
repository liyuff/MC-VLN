"""A crossing is an outbound action, independent of landmark and turn counts."""

from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from . import InstructionConfig, generate_from_data
from . import test_numbered_turns, test_road_choices
from .test_granularity_validation import _reindex
from .test_natural import street
from .validation import check_record
from .wording import _preview_allowed, _straight_run


def add_bridge(world, segment, x):
    world["road_network"]["bridge"] = dict(road_segment_id=segment, axis="x", center=[x, 5, 0],
                                           bbox_xz=dict(min=[x-1, -3], max=[x+1, 3]))


def side_roads(count, bridge_index):
    path = [[i, 5, 0] for i in range(6*(count+1)+1)]
    main = "abcdef"[:count+2]
    nodes = [dict(id=k, world_pos=path[6*i]) for i, k in enumerate(main)]
    branches = "ghij"[:count]
    nodes += [dict(id=k, world_pos=[6*i, 5, -4]) for i, k in enumerate(branches, 1)]
    edges = list(zip(main, main[1:])) + list(zip(main[1:], branches))
    roads = [dict(id=a+b, from_node=a, to_node=b) for a, b in edges]
    world = dict(road_network=dict(nodes=nodes, segments=roads))
    route = dict(world_id="w", route_id="r", anchor_ids=list(main), path_world=path,
                 edge_distances=[6]*(count+1), num_steps=len(path)-1,
                 road_segment_ids=[a+b for a, b in edges[:count+1]])
    add_bridge(world, route["road_segment_ids"][bridge_index], 6*bridge_index+3)
    return world, route


class BridgeWordingTests(TestCase):
    def setUp(self):
        self.cfg = InstructionConfig(".", seed=42, num_variants=3, landmark_mode="semantic",
                                     granularity="natural", wording_set="expanded", return_to_start=True)

    def test_merged_landmarks_follow_their_actual_positions(self):
        for segment, center, sequence in (("ab", 4, ("bridge", "your left", "your right")),
                                          ("bc", 26, ("your left", "bridge", "your right"))):
            world, route = street()
            add_bridge(world, segment, center)
            row = generate_from_data(world, route, self.cfg).routes[0]
            for v in row["instructions"]:
                cue = v["sentences"][0]
                self.assertEqual(cue["group_id"], "STRAIGHT_RUN")
                self.assertEqual(v["text"].count("bridge"), 1)
                positions = [cue["text"].index(term) for term in sequence]
                self.assertEqual(positions, sorted(positions))
                self.assertNotIn("bridge", v["sentences"][-1]["text"])
            # Adding the bridge must not affect classic generation.
            cfg = replace(self.cfg, wording_set="classic")
            original = generate_from_data(world, route, cfg)
            del world["road_network"]["bridge"]
            self.assertEqual(original.routes, generate_from_data(world, route, cfg).routes)

    def test_approach_before_during_and_after_bridge(self):
        for at in (17, 26, 35):
            world, route = street()
            world["buildings"] = [dict(instance_id="field", building_ref="the sports field",
                                       footprint_xz=[at-1, 4, at+1, 6])]
            add_bridge(world, "bc", 26)
            cfg = replace(self.cfg, granularity="anchor")
            row = generate_from_data(world, route, cfg).routes[0]
            for v in row["instructions"]:
                cue = v["sentences"][1]
                text = cue["text"]
                self.assertEqual(cue["slots"]["approach_ref"], "the sports field on your right")
                self.assertEqual(v["text"].count("bridge"), 1)
                self.assertEqual(text.count("sports field"), 1)
                self.assertTrue(text.endswith(cue["slots"]["maneuver"]))
                if at == 26:
                    self.assertIn("As you cross the bridge", text)
                else:
                    self.assertEqual(text.index("sports field") < text.index("bridge"), at < 26)
            bad = deepcopy(row)
            alt = bad["instructions"][0]
            alt["sentences"][1]["text"] = "Cross the bridge. " + alt["sentences"][1]["text"]
            _reindex(alt)
            with self.assertRaisesRegex(ValueError, "wording"):
                check_record(route, bad, cfg)

    def test_count_includes_both_banks_and_rejects_wrong_order(self):
        for n, word in ((2, "two"), (3, "three"), (4, "four")):
            for i in range(n):
                world, route = side_roads(n, i)
                row = generate_from_data(world, route, self.cfg).routes[0]
                for v in row["instructions"]:
                    cue = v["sentences"][0]
                    text = cue["text"]
                    self.assertEqual(cue["path_span"], [0, 6*n])
                    self.assertIn(f"{word} side roads on your left", text)
                    self.assertEqual(v["text"].count("bridge"), 1)
                    if i:
                        ordinal = ("", "first", "second", "third")[i]
                        self.assertIn(f"crossing the bridge after the {ordinal} one", text)
                    else:
                        self.assertLess(text.index("bridge"), text.index(word))
                if i == 1:
                    cue["text"] = text.replace("first one", "second one")
                    _reindex(v)
                    with self.assertRaises(ValueError):
                        check_record(route, row, self.cfg)

    def test_verified_crossing_keeps_the_numbered_turn_and_its_count(self):
        case = test_numbered_turns.NumberedTurnTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        cfg = replace(case.config, num_variants=3, wording_set="expanded")
        plain = generate_from_data(case.world, case.route, cfg).routes[0]
        add_bridge(case.world, "bc", 15)
        row = generate_from_data(case.world, case.route, cfg).routes[0]
        for v, old in zip(row["instructions"], plain["instructions"]):
            turn = next(c for c in v["sentences"] if c["group_id"] == "TURN_BY")
            self.assertEqual(v["landmark_counts"], old["landmark_counts"])
            self.assertEqual(v["landmark_counts"]["landmark_dependent_junctions"], 1)
            self.assertEqual(v["text"].count("bridge"), 1)
            self.assertLess(turn["text"].index("bridge"), turn["text"].index("second house"))
        turn["text"] = turn["text"].replace("bridge.", "bridge at the second intersection.")
        _reindex(v)
        with self.assertRaisesRegex(ValueError, "wording"):
            check_record(case.route, row, cfg)

    def test_nearest_road_still_hides_the_chosen_side(self):
        case = test_road_choices.NearestCueTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.manifest["road_network"]["bridge"] = dict(road_segment_id="ab", axis="z", center=[0, 1, -6],
                                                        bbox_xz=dict(min=[-3, -7], max=[3, -5]))
        cfg = replace(case.cfg, num_variants=3, wording_set="expanded")
        row = generate_from_data(case.manifest, case.route, cfg).routes[0]
        for v in row["instructions"]:
            cue = v["sentences"][0]
            self.assertEqual(cue["group_id"], "NEAREST_ROAD")
            self.assertEqual(v["text"].count("bridge"), 1)
            self.assertLess(cue["text"].index("bridge"), cue["text"].index("bakery"))
            self.assertNotRegex(cue["text"].lower(), r"\b(left|right)\b")

    def test_use_selected_positions_and_only_preview_after_the_far_bank(self):
        cue = dict(path_span=[6, 64], slots=dict(landmark_refs=["the pond on your right",
                                                               "the hill on your left"]))

        def landmark(at, edge, name, side, status):
            return dict(type="PASS_BUILDING", event_id=name, route_index=at,
                        slots=dict(building_ref=name, side=side),
                        metadata=dict(edge_index=edge, landmark=dict(status=status)))

        def junction(at, edge):
            return dict(type="JUNCTION", event_id=f"junction_{edge}", route_index=at,
                        slots={}, metadata=dict(edge_index=edge))

        pond = landmark(53, 1, "the pond", "right", "selected")
        hill = landmark(64, 2, "the hill", "left", "selected")
        unused = landmark(15, 1, "the house", "right", "alternative")
        window = [unused, junction(53, 1), pond, junction(64, 2), hill]
        choices = _straight_run(cue, window, 1, [24, 34])
        self.assertTrue(choices)
        for text in choices:
            self.assertNotIn("house", text)
            self.assertLess(text.index("bridge"), text.index("pond"))
            self.assertLess(text.index("pond"), text.index("hill"))
        pond["route_index"] = 27
        choices = _straight_run(cue, window, 1, [24, 34])
        self.assertTrue(choices)
        for text in choices:
            self.assertIn("across the bridge past the pond", text)
        cue["slots"]["landmark_event_id"] = "the pond"
        pond["metadata"]["landmark"]["expected_visible_span"] = [11, 28]
        self.assertTrue(_preview_allowed(cue, window))
        self.assertFalse(_preview_allowed(cue, window, [24, 34]))

    def test_footbridge_landmark_is_not_a_crossing(self):
        world, route = street()
        world["buildings"][0]["building_ref"] = "the footbridge"
        add_bridge(world, "bc", 26)
        world["road_network"]["bridge"]["center"][2] = 12
        row = generate_from_data(world, route, self.cfg).routes[0]
        for v in row["instructions"]:
            self.assertIn("footbridge", v["text"])
            self.assertNotRegex(v["text"], r"\bbridge\b")
