"""Travel-relative terrain words require evidence in the original route and road graph."""

from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from . import InstructionConfig, generate_from_data
from .events import NavigationEvent, build_scene_context, extract_events
from .landmarks import LandmarkPlanner
from .terrain import bridge_crossing, fork_hint, slope_hint
from .test_granularity_validation import _reindex
from .test_natural import street
from .validation import check_record


def y_path(sign=1, reverse=False):
    points = {"a": [0, 5, 0], "b": [6, 5, 0], "c": [12, 5, 6 * sign], "d": [12, 5, -6 * sign]}
    nodes = [dict(id=k, world_pos=p) for k, p in points.items()]
    nodes[1].update(kind="intersection", junction_type="y_fork", stem_node="a")
    edges = [dict(id=a+b, from_node=a, to_node=b, axis="x" if a == "a" else "diag",
                  centerline=[points[a], points[b]]) for a, b in ("ab", "bc", "bd")]
    world = dict(road_network=dict(nodes=nodes, segments=edges, geometry="diagonal"))
    points = [[x, 5, 0] for x in range(7)] + [[6+i, 5, i*sign] for i in range(1, 7)]
    route = dict(world_id="w", route_id="y", path_world=points, num_steps=12,
                 anchor_ids=list("abc"), road_segment_ids=["ab", "bc"], edge_distances=[6, 6])
    if reverse:
        for key in ("path_world", "anchor_ids", "road_segment_ids"):
            route[key].reverse()
    return world, route


class TerrainWordingTests(TestCase):
    def setUp(self):
        self.cfg = InstructionConfig(".", seed=42, landmark_mode="semantic", num_variants=3,
                                     wording_set="expanded")

    def test_turn_after_a_statue_with_a_long_paved_forecourt(self):
        world, route = street()
        statue = dict(instance_id="s", template_id="mcvln:local_landmarks/snowy/snowman",
                      building_ref="the snowman", footprint_xz=[44, 3, 54, 11],
                      worldgen_tier="special_landmark")
        world["buildings"] = [statue]

        def relation():
            event, = (e for e in extract_events(route, world) if e.type == "PASS_BUILDING")
            self.assertEqual(event.route_index, 49)
            self.assertEqual(event.slots["turn_side"], "right")
            return event.slots["turn_relation"]

        self.assertEqual(relation(), "alongside")  # Old map, only the lot was recorded.
        statue["landmark_body_xz"] = dict(min=[45, 4], max=[49, 10])
        self.assertEqual(relation(), "after")
        for variant in generate_from_data(world, route, self.cfg).instructions:
            text = variant["text"].casefold()
            self.assertIn("pass the snowman on your right", text)
            self.assertIn("next t-junction", text)
            self.assertNotIn("alongside", text)
        statue["landmark_body_xz"] = dict(min=[51, 5], max=[53, 9])
        self.assertEqual(relation(), "alongside")

    def test_two_possible_turns_before_tree(self):
        world, route = street(through=True)
        tree = dict(instance_id="t", template_id="mcvln:local_landmarks/snowy/holiday_tree",
                    building_ref="the Christmas tree", footprint_xz=[55, 3, 77, 17],
                    landmark_body_xz=dict(min=[64, 4], max=[76, 15]), worldgen_tier="special_landmark")
        world["buildings"] = [tree]

        def status():
            scene = build_scene_context(world)
            events = extract_events(route, scene)
            LandmarkPlanner(scene, 32).plan(route, events)
            event, = (e for e in events if e.type == "PASS_BUILDING")
            return event.metadata["landmark"]["status"]

        def cues():
            return [v["text"].casefold() for v in generate_from_data(world, route, self.cfg).instructions]

        self.assertEqual(status(), "selected")
        for text in cues():
            self.assertIn("christmas tree", text)
            self.assertNotIn("just before", text)
        # The route turns left at x=52. At x=60 a second left onto a short
        # path still fits 'turn left before you reach the tree' at x=64.
        end = [60, 5, -7]
        world["road_network"]["nodes"].append(dict(id="j", world_pos=end))
        world["road_network"]["segments"].append(dict(
            segment_id="hj", from_node="h", to_node="j", kind="spur", width=3,
            axis="z", centerline=[[60, 5, 0], end]))
        self.assertEqual(status(), "ambiguous_turn")
        for text in cues():
            self.assertNotIn("christmas tree", text)
            self.assertIn("left", text)
        end[2] = 7  # An opposite turn is not a competitor.
        self.assertEqual(status(), "selected")
        end[2] = -7
        tree["landmark_body_xz"]["min"][0] = 57
        self.assertEqual(status(), "selected")
        self.assertTrue(all("just before" in text for text in cues()))

    def test_count_visibility_after_entering_a_new_street(self):
        from unittest.mock import Mock
        path = [[0, 5, -1]] + [[x, 5, 0] for x in range(15)]
        world, _ = street()
        world["buildings"] = [
            dict(instance_id=key, building_ref="the snowman", footprint_xz=[x, 3, x+2, 7],
                 landmark_body_xz=dict(min=[x, 4], max=[x+1, 6]))
            for x, key in ((5, "a"), (12, "b"))]
        scene = build_scene_context(world)
        view = Mock()
        view.visible_span.side_effect = lambda bid, path, start, end: [start, end-1] if end-start >= 4 else None
        planner = LandmarkPlanner(scene, 24, view)
        event = NavigationEvent("e", "PASS_BUILDING", 13, (13, 13), path[13],
                                {"building_ref": "the second snowman on your right"}, {"building_id": "b"},
                                dict(building_ordinal=2, count_from_index=1, counted_building_ids=["a", "b"],
                                     counted_building_indices=[5, 13]))

        def assess():
            return planner._assess(event, "decision", path, 1, {})["status"]

        self.assertEqual(assess(), "insufficient_view")
        self.assertEqual(event.metadata["count_from_index"], 1)
        event.metadata["count_from_index"] = 0
        self.assertEqual(assess(), "eligible")
        self.assertEqual(event.metadata["counted_visible_spans"][0], [0, 4])
        event.metadata["count_from_index"] = 1
        scene.buildings["b"].pop("landmark_body_xz")
        self.assertEqual(assess(), "eligible")
        self.assertEqual(event.metadata["counted_visible_spans"][0], [1, 4])

    def test_only_monotone_reachable_grades(self):
        path = [[i, y, 0] for i, y in enumerate((5, 5, 5.5, 6, 6, 5, 5))]
        self.assertEqual(slope_hint(path, 1, 4), "uphill")
        self.assertEqual(slope_hint(path, 4, 1), "downhill")
        for a, b in ((0, 0), (0, 1), (3, 3), (0, 6), (0, 7), (-1, 3)):
            self.assertIsNone(slope_hint(path, a, b))
        for y in (None, "x", float("nan"), float("inf"), 10, True):
            self.assertIsNone(slope_hint([[0, 5, 0], [1, y, 0]], 0, 1))

    def test_stem_and_merges_in_both_directions(self):
        for sign, d in ((1, "right"), (-1, "left")):
            for reverse in (False, True):
                world, route = y_path(sign, reverse)
                rec = generate_from_data(world, route, self.cfg).routes[0]
                event = next(e for e in rec["events"] if e["type"] == "JUNCTION")
                self.assertEqual(fork_hint(build_scene_context(world), event), None if reverse else d+" fork")
                for v in rec["instructions"]:
                    text = v["sentences"][0]["text"]
                    if reverse:
                        self.assertNotRegex(text, "fork|splits in a Y")
                    else:
                        self.assertRegex(text, "fork|splits in a Y")
                        self.assertIn(d, text)
                old = generate_from_data(world, route, replace(self.cfg, wording_set="classic"))
                self.assertNotIn("fork", old.instructions[0]["text"])
                self.assertNotIn("fork", next(e for e in old.routes[0]["events"]
                                              if e["type"] == "JUNCTION")["metadata"])

    def test_generic_diagonal_wrong_stem_and_bad_geometry(self):
        world, route = y_path()
        rec = generate_from_data(world, route, self.cfg).routes[0]
        event = next(e for e in rec["events"] if e["type"] == "JUNCTION")
        for field, value in (("junction_type", "junction"), ("stem_node", "d"), ("stem_node", None)):
            other = deepcopy(world)
            other["road_network"]["nodes"][1][field] = value
            self.assertIsNone(fork_hint(build_scene_context(other), event))
        other = deepcopy(world)
        other["road_network"]["nodes"][3]["world_pos"][2] = 0
        self.assertIsNone(fork_hint(build_scene_context(other), event))
        event["slots"]["direction"] = "left"
        self.assertIsNone(fork_hint(build_scene_context(world), event))

    def test_grade_language_is_limited_to_legacy_replay(self):
        world, route = street()
        world["buildings"] = []
        for index, point in enumerate(route["path_world"]):
            point[1] = 5 + min(index//4, 3)
        cfg = replace(self.cfg, return_to_start=True)
        rec = generate_from_data(world, route, cfg).routes[0]
        for v in rec["instructions"]:
            self.assertEqual(v["wording_version"], 2)
            self.assertNotRegex(v["text"].lower(), "uphill|downhill")
        cfg = replace(cfg, wording_version=1)
        rec = generate_from_data(world, route, cfg).routes[0]
        for v in rec["instructions"]:
            self.assertNotIn("wording_version", v)
            self.assertIn("uphill", v["sentences"][0]["text"])
            self.assertIn("downhill", v["sentences"][-1]["text"])
        v["sentences"][-1]["text"] = v["sentences"][-1]["text"].replace("downhill", "uphill")
        _reindex(v)
        with self.assertRaisesRegex(ValueError, "wording"):
            check_record(route, rec, cfg)

    def test_bridge_requires_real_crossing_and_no_return_leak(self):
        bridge = dict(road_segment_id="ab", axis="x", center=[3, 5, 0],
                      bbox_xz=dict(min=[2, -3], max=[4, 3]))
        world, route = y_path()
        world["road_network"].update(bridge=bridge)
        cfg = replace(self.cfg, return_to_start=True)
        rec = generate_from_data(world, route, cfg).routes[0]
        for v in rec["instructions"]:
            self.assertEqual(v["text"].count("bridge"), 1)
            self.assertIn("bridge", v["sentences"][0]["text"])
            self.assertNotIn("hill", v["sentences"][0]["text"])
            self.assertNotIn("bridge", v["sentences"][-1]["text"])
        p = route["path_world"]
        events = rec["events"]
        self.assertEqual(bridge_crossing(p, events, bridge)[1], [1, 5])
        self.assertIsNone(bridge_crossing(p[:5], events, bridge))
        self.assertIsNone(bridge_crossing(p, events, dict(bridge, road_segment_id="bc")))
        self.assertIsNone(bridge_crossing(p, events, dict(bridge, center=[3, 5, 2])))
        self.assertIsNone(bridge_crossing(p[2:], events, bridge))
