import unittest

from .events import extract_events
from .language import render_instruction, render_variants


class RouteInterfaceTest(unittest.TestCase):
    def test_partial_road_and_secondary_street_connection(self):
        manifest = {
            "road_network": {
                "nodes": [{"id": "a", "world_pos": [-4, 5, 0]}, {"id": "b", "world_pos": [8, 5, 0]}],
                "segments": [{"id": "road", "from_node": "a", "to_node": "b"}],
            },
            "buildings": [
                {"instance_id": "prop", "subcategory": "decoration", "primary_entrance_id": "first",
                 "entrances": [{"id": "first", "approach_world_pos": [8, 5, 0]},
                               {"id": "second", "role": "street_connection", "approach_world_pos": [4, 5, 0]}]},
                {"instance_id": "pen", "subcategory": "animal_pen",
                 "footprint_xz": {"min": [1, 2], "max": [3, 3]}},
            ],
        }
        route = {
            "path_world": [[x, 5, 0] for x in range(5)],
            "goal_anchor_id": "goal", "road_segment_ids": ["road"], "edge_distances": [4],
            "anchors": [{"anchor_id": "goal", "anchor_type": "building_approach", "source_id": "prop"}],
        }
        events = extract_events(route, manifest)
        self.assertEqual([e.type for e in events], ["FOLLOW", "PASS_BUILDING", "FOLLOW", "ARRIVE"])
        self.assertEqual(events[0].source_ids["road_segment_ids"], ["road"])
        self.assertEqual(events[1].slots["building_ref"], "the animal pen")
        self.assertEqual(events[-1].source_ids["entrance_id"], "second")
        self.assertEqual(events[-1].metadata["goal_kind"], "building")
        self.assertEqual(events[-1].slots["building_ref"], "the roadside decoration")
        result = render_instruction(events, world_id="map", route_id="one", seed=42)
        self.assertEqual(len(result.sentences), 1)
        self.assertIn("past the animal pen", result.text)
        self.assertIn("the roadside decoration", result.text)
        self.assertEqual(result.sentences[0].event_span, (0, 4))


class AnchorSentenceTest(unittest.TestCase):
    def setUp(self):
        self.route = {
            "anchor_ids": ["a", "b", "c", "d"],
            "edge_distances": [2, 4, 3],
            "path_world": [[x, 5, 0] for x in range(7)] + [[6, 5, z] for z in range(1, 4)],
            "goal_anchor_id": "d",
        }
        self.manifest = {
            "road_network": {"nodes": [
                {"id": "b", "world_pos": [2, 5, 0], "kind": "connection"},
                {"id": "c", "world_pos": [6, 5, 0], "kind": "intersection"},
                {"id": "d", "world_pos": [6, 5, 3], "kind": "endpoint"},
            ]},
            "buildings": [
                {"instance_id": "pen", "subcategory": "animal_pen", "center": [3, 5, -2]},
                {"instance_id": "farm", "subcategory": "farm", "center": [7, 5, -1]},
            ],
        }

    def test_one_sentence_per_edge_including_plain_connection_and_shared_endpoint(self):
        events = extract_events(self.route, self.manifest)
        self.assertEqual([e.route_index for e in events if e.type == "PASS_BUILDING"], [3, 6])
        for probability in (0, 0.5, 1):
            variants = render_variants(events, world_id="map", route_id="demo",
                                       seed=42, num_variants=3, combine_probability=probability)
            for variant in variants:
                sentences = variant.sentences
                self.assertEqual([s.path_span for s in sentences], [(0, 2), (2, 6), (6, 9)])
                self.assertIn("right", sentences[1].text)
                self.assertIn("by the farm", sentences[1].text)
                self.assertIn("the end of the road", sentences[-1].text)
                self.assertEqual([k for s in sentences for k in s.event_ids],
                                 [e.event_id for e in events])
                for i, s in enumerate(sentences):
                    self.assertEqual(s.text, variant.text[slice(*s.char_span)])
                    self.assertEqual(s.text.count("."), 1)
                    self.assertEqual({e.metadata["edge_index"] for e in events[slice(*s.event_span)]}, {i})

    def test_anchor_positions_without_distances(self):
        del self.route["edge_distances"]
        self.route["anchors"] = [{"anchor_id": "b", "route_index": 2},
                                 {"anchor_id": "c", "world_pos": [6, 5, 0]}]
        events = extract_events(self.route, self.manifest)
        result = render_instruction(events, world_id="map", route_id="by_position")
        self.assertEqual([s.path_span for s in result.sentences], [(0, 2), (2, 6), (6, 9)])

    def test_inconsistent_anchor_count_is_rejected(self):
        self.route["edge_distances"] = [6, 3]
        with self.assertRaisesRegex(ValueError, "anchor pair"):
            extract_events(self.route, self.manifest)

    def test_legacy_events_still_support_single_event_templates(self):
        del self.route["anchor_ids"], self.route["edge_distances"]
        events = extract_events(self.route, self.manifest)
        result = render_instruction(events, world_id="map", route_id="old", combine_probability=0)
        self.assertEqual(len(result.sentences), len(events))
