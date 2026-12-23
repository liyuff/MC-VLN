"""The same physical house count must drive turn cues and visibility checks."""
import unittest

from . import InstructionConfig, generate_from_data
from .events import build_scene_context, extract_events
from .landmarks import LandmarkPlanner
from .validation import check_events


def street():
    path = [[x, 5, 0] for x in range(21)] + [[20, 5, z] for z in range(1, 4)]
    nodes = [dict(id=key, world_pos=path[i], kind=kind)
             for key, i, kind in [("a", 0, "endpoint"), ("b", 11, "intersection"),
                                 ("c", 20, "spur_junction"), ("d", 23, "building_approach")]]
    nodes.extend([dict(id="e", world_pos=[24, 5, 0]), dict(id="f", world_pos=[11, 5, -3])])
    segments = [dict(id=x+y, from_node=x, to_node=y) for x, y in ("ab", "bc", "cd", "ce", "bf")]
    segments[2].update(kind="spur", target_building_id="h2")
    buildings = [dict(instance_id=bid, building_ref="the house", center=[x, 5, 4], ordinal_house=True)
                 for x, bid in [(6, "h1"), (20, "h2")]]
    buildings += [dict(instance_id="mill", building_ref="the windmill", center=[9, 5, -3]),
                  dict(instance_id="row", building_ref="the row of houses", center=[2, 5, 3])]
    world = dict(road_network=dict(nodes=nodes, segments=segments), buildings=buildings)
    route = dict(world_id="w", route_id="r", path_world=path, num_steps=23, goal_building_id="h2",
                 start_anchor_id="a", goal_anchor_id="d", anchor_ids=list("abcd"),
                 road_segment_ids=["ab", "bc", "cd"], edge_distances=[11, 9, 3])
    return world, route


class HouseInstructionTest(unittest.TestCase):
    def test_turn_then_stop_without_reusing_old_side(self):
        world, route = street()
        for granularity in ("anchor", "decision"):
            for back in (True, False):
                config = InstructionConfig(".", seed=43, num_variants=3, granularity=granularity,
                                           return_to_start=back, landmark_mode="semantic")
                data = generate_from_data(world, [route], config)
                for variant in data.instructions:
                    text = variant["text"]
                    self.assertNotIn("first house", text)  # the windmill was selected instead
                    self.assertIn("the second house on your right", text)
                    self.assertNotIn("on your right on your right", text)
                    self.assertIn("that house", text)
                events = data.routes[0]["events"]
                target = next(e for e in events if e["metadata"].get("house_ordinal") == 2)
                self.assertEqual(target["metadata"]["counted_house_ids"], ["h1", "h2"])
                self.assertEqual(target["metadata"]["landmark"]["role"], "decision")
                self.assertEqual(target["source_ids"]["building_id"], "h2")
        target["metadata"]["counted_house_ids"][0] = "h2"
        with self.assertRaisesRegex(ValueError, "house ordinal"):
            check_events(route["path_world"], events, False)

    def test_hidden_first_house_disqualifies_second(self):
        class Views:
            def visible_span(self, bid, path, start, end):
                return None if bid == "h1" else [end - 4, end - 1]

        world, route = street()
        scene = build_scene_context(world)
        events = extract_events(route, scene, planned=True)
        LandmarkPlanner(scene, 24, Views()).plan(route, events)
        second = next(e for e in events if e.metadata.get("house_ordinal") == 2)
        self.assertEqual(second.metadata["counted_visible_spans"], [None, [16, 19]])
        self.assertEqual(second.metadata["landmark"]["status"], "insufficient_view")
        self.assertEqual(events[-1].metadata["landmark"]["status"], "ambiguous")

    def test_unmarked_legacy_houses_stay_unranked(self):
        world, route = street()
        for building in world["buildings"]:
            building.pop("ordinal_house", None)
        events = extract_events(route, world, planned=True)
        self.assertFalse(any("house_ordinal" in e.metadata for e in events))
