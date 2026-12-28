"""A candidate can be rendered repeatedly without carrying planner annotations."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import unittest
from unittest.mock import patch

from common.world_context import WorldContext

from . import InstructionConfig, RouteContext, build_scene_context, extract_events
from .generator import _InstructionBatch
from .validation import check_route


def _candidate():
    # Turn onto the street nearest the bakery, then onto a short driveway.
    positions = {"a": (0, -12), "b": (0, 0), "alias": (0, 0), "c": (-32, 0),
                 "d": (12, 0), "e": (-32, 4), "f": (-40, 0)}
    nodes = [dict(id=k, world_pos=[x, 5, z]) for k, (x, z) in positions.items()]
    segments = [dict(id=a+b, from_node=a, to_node=b, kind="main") for a, b in ("ab", "bc", "bd", "cf")]
    segments.append(dict(id="ce", from_node="c", to_node="e", kind="spur", target_building_id="p"))
    entry = dict(id="front", role="street_connection", approach_world_pos=[-32, 5, 4],
                 connected_road_segment_id="ce")
    buildings = [
        dict(id="bakery", building_ref="the bakery", worldgen_tier="core_building", footprint_xz=[-9, 2, -7, 4]),
        dict(id="p", building_ref="the palm trees", worldgen_tier="core_building",
             entrances=[entry], footprint_xz=[-36, 5, -28, 10]),
    ]
    manifest = dict(road_network=dict(nodes=nodes, segments=segments), buildings=buildings)
    route = dict(world_id="w", route_id="route_000001", anchor_ids=list("abce"),
                 road_segment_ids=["ab", "bc", "ce"], edge_distances=[12, 32, 4],
                 start_anchor_id="a", goal_anchor_id="e", goal_building_id="p",
                 path_world=([[0, 5, z] for z in range(-12, 1)] + [[-x, 5, 0] for x in range(1, 33)]
                             + [[-32, 5, z] for z in range(1, 5)]))
    return manifest, route


class RouteContextTests(unittest.TestCase):
    def test_temporary_candidate_cannot_alias_a_new_path(self):
        scene = build_scene_context({})

        def make(z):
            return {"path_world": [(0, 5, 0), (0, 5, z)]}

        context = RouteContext.build(scene, make(1))
        other = make(99)  # CPython may reuse both the dict and list addresses.
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            extract_events(other, scene, route_context=context)
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            check_route(other, None, scene, route_context=context)  # No anchor_ids to validate.
        context.check(scene, make(1))

    def test_only_geometry_changes_invalidate_the_candidate(self):
        manifest, route = _candidate()
        scene = build_scene_context(manifest)
        route.update(start_building_id=None, start_anchor={"source_id": "a"}, goal_anchor={"source_id": "e"},
                     anchors=[dict(anchor_id="b", world_pos=[0, 5, 0])],
                     anchor_visits=[dict(anchor_id="b", route_index=12)],
                     segment_visits=[dict(road_segment_id="ab", start_index=0, end_index=12)])
        context = RouteContext.build(scene, route)
        route["difficulty"] = {"route": "medium"}
        route["landmark_requirements"] = {"min_landmark_decisions": 1}
        self.assertEqual(extract_events(route, scene, route_context=context), extract_events(route, scene))

        for field, target, key, new in (
            ("path_world", route["path_world"][1], 0, 1),
            ("anchor_ids", route["anchor_ids"], 1, "alias"),
            ("road_segment_ids", route["road_segment_ids"], 1, "bd"),
            ("edge_distances", route["edge_distances"], 0, 11),
            ("segment_visits", route["segment_visits"][0], "end_index", 11),
            ("anchors", route["anchors"][0]["world_pos"], 0, 1),
            ("anchor_visits", route["anchor_visits"][0], "route_index", 11),
            ("start_anchor", route["start_anchor"], "source_id", "d"),
            ("goal_anchor", route["goal_anchor"], "source_id", "c"),
            ("start_anchor_id", route, "start_anchor_id", "d"),
            ("goal_anchor_id", route, "goal_anchor_id", "c"),
            ("start_building_id", route, "start_building_id", "bakery"),
            ("goal_building_id", route, "goal_building_id", "bakery"),
        ):
            old = target[key]
            target[key] = new
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "RouteContext"):
                extract_events(route, scene, route_context=context)
            target[key] = old

    def test_scene_indexes_must_be_the_same_objects(self):
        manifest, route = _candidate()
        scene = build_scene_context(manifest)
        context = RouteContext.build(scene, route)
        context.check(replace(scene, ordinal_mode="off"), route)
        for name in ("nodes", "segments", "buildings", "exits", "adjacency"):
            other = replace(scene, **{name: dict(getattr(scene, name))})
            with self.subTest(index=name), self.assertRaisesRegex(ValueError, "RouteContext"):
                context.check(other, route)

    def test_validation_checks_inputs_independently_of_extraction_settings(self):
        manifest, route = _candidate()
        scene = build_scene_context(manifest)
        anchors = {"b": dict(world_pos=[0, 5, 0])}
        context = RouteContext.build(scene, route, anchors=anchors, heading_window=1, straight_angle=45, legacy=True)
        check_route(route, anchors, scene, route_context=context)
        other = dict(route, road_segment_ids=["ab", "bd", "ce"])
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            check_route(other, anchors, scene, route_context=context)
        anchors["b"]["world_pos"][0] = 1
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            check_route(route, anchors, scene, route_context=context)

    def test_shared_anchors_must_be_replayable_and_unchanged(self):
        manifest, route = _candidate()
        scene = build_scene_context(manifest)
        anchors = [dict(anchor_id="b", world_pos=[0, 5, 0])]
        iterator = iter(anchors)
        with self.assertRaisesRegex(TypeError, r"list\(anchors\)"):
            RouteContext.build(scene, route, anchors=iterator)
        self.assertIs(next(iterator), anchors[0])
        context = RouteContext.build(scene, route, anchors=anchors)
        context.check(scene, route, anchors=[dict(anchor_id="b", world_pos=[0, 5, 0])])
        with self.assertRaises(TypeError):
            context.check(scene, route, anchors=iter(anchors))
        anchors[0]["world_pos"][0] = 1
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            extract_events(route, scene, anchors=anchors, route_context=context)

    def test_render_twice_with_nearest_road_and_spur(self):
        manifest, route = _candidate()
        cfg = InstructionConfig(".", seed=7, num_variants=3, instruction_difficulty="medium",
                                road_relation_probability=1, landmark_mode="voxel")
        with patch(__package__ + ".visibility.VisibilityIndex") as visibility:
            visibility.return_value.visible_span.side_effect = lambda bid, path, start, end: [start, end-1]
            batch = _InstructionBatch(manifest, cfg)
            context = RouteContext.build(batch.scene, route)
            expected = batch.generate(route).to_dict()
            with patch.object(batch.planner, "plan", wraps=batch.planner.plan) as plan:
                self.assertEqual(batch.generate(route, route_context=context).to_dict(), expected)
                # Mutate the live events instead of their serialized copies.
                first = [e for e in plan.call_args.args[1] if e.type == "JUNCTION"]
                nearest, spur = first
                self.assertEqual(nearest.source_ids["node_ids"], ["b", "alias"])
                self.assertTrue(spur.metadata["spur_turn"])
                nearest.metadata["road_relation"]["distances"]["bc"] = -1
                nearest.source_ids["node_ids"].clear()
                spur.slots["direction"] = "straight"
                spur.metadata["corrupted"] = True
                again = batch.generate(route, route_context=context)
                second = [e for e in plan.call_args.args[1] if e.type == "JUNCTION"]
        self.assertEqual(again.to_dict(), expected)
        self.assertEqual(again.num_instructions, 3)
        for variant in again.instructions:
            groups = [s["group_id"] for s in variant["sentences"]]
            self.assertIn("NEAREST_ROAD", groups)
            self.assertIn("SPUR_TURN_STOP", groups)
        for old, new in zip(first, second, strict=True):
            self.assertIsNot(old, new)
            self.assertIsNot(old.slots, new.slots)
            self.assertIsNot(old.source_ids, new.source_ids)
            self.assertIsNot(old.metadata, new.metadata)

    def test_repair_does_not_inherit_rejected_candidate_geometry(self):
        manifest, replacement = _candidate()
        rejected = dict(world_id="w", route_id=replacement["route_id"], anchor_ids=["a", "b"],
                        road_segment_ids=["ab"], edge_distances=[12], path_world=replacement["path_world"][:13])
        cfg = InstructionConfig(".", seed=7, instruction_difficulty="medium", landmark_mode="voxel")
        with patch(__package__ + ".visibility.VisibilityIndex") as visibility:
            visibility.return_value.visible_span.side_effect = lambda bid, path, start, end: [start, end-1]
            batch = _InstructionBatch(manifest, cfg)
            context = RouteContext.build(batch.scene, rejected)

            def repair(route, error, render):
                self.assertEqual(error.reason, "too_few_road_relation_decisions")
                return render(replacement, route["world_id"], route["route_id"])

            actual = batch.generate(rejected, route_context=context, repair=repair)
            self.assertEqual(actual.to_dict(), batch.generate(replacement).to_dict())
            with self.assertRaisesRegex(ValueError, "single candidate"):
                batch.generate([rejected, replacement], route_context=context)

    def test_legacy_scene_with_ordinals_disabled_and_external_anchors(self):
        manifest, route = _candidate()
        world = WorldContext(manifest, ".")
        anchors = [{"anchor_id": "b", "source_id": "b", "world_pos": [0, 5, 0]}]
        context = RouteContext.build(world.scene, route, anchors=anchors)
        cfg = InstructionConfig(".", seed=7, ordinal_mode="off", landmark_mode="semantic")
        batch = _InstructionBatch(world, cfg)
        self.assertIsNot(batch.scene, world.scene)
        self.assertEqual(batch.generate(route, anchors=anchors, route_context=context).to_dict(),
                         batch.generate(route, anchors=iter(anchors)).to_dict())

    def test_snapshot_is_read_only_including_nested_geometry(self):
        manifest, route = _candidate()
        scene = build_scene_context(manifest)
        anchors = {"b": dict(world_pos=[0, 5, 0], source_id="b")}
        route["anchor_visits"] = [dict(anchor_id="b", route_index=12)]
        context = RouteContext.build(scene, route, anchors=anchors)
        self.assertEqual(context.edge_ends, (12, 44, 48))
        self.assertEqual(context.road_spans, ((0, 12, "ab"), (12, 44, "bc"), (44, 48, "ce")))
        self.assertEqual(context.node_visits["b"], (12,))
        self.assertEqual(context.anchor_lookup["b"]["route_index"], 12)
        with self.assertRaises(FrozenInstanceError):
            context.path = ()
        with self.assertRaises(TypeError):
            context.turn_headings[12] = (0, 0)
        with self.assertRaises(TypeError):
            context.anchor_lookup["b"]["world_pos"][0] = 1
        with self.assertRaises(TypeError):
            context.junction_specs[0].slots["direction"] = "left"
        anchors["b"]["world_pos"][0] = 42
        route["path_world"][0][2] = -99
        scene.building_entrances["p"][0]["approach_world_pos"].clear()
        self.assertEqual(context.path[0], (0, 5, -12))
        self.assertEqual(context.points_xz[0], (0, -12))
        self.assertEqual(context.cumulative_distances[-1], 48.)
        self.assertEqual(context.anchor_lookup["b"]["world_pos"], (0, 5, 0))
        self.assertEqual(context.goal_target["entrance"]["approach_world_pos"], (-32, 5, 4))

    def test_retries_and_extraction_settings_do_not_alias(self):
        manifest, route = _candidate()
        scene = build_scene_context(manifest)
        context = RouteContext.build(scene, route)
        replacement = deepcopy(route)
        replacement["path_world"][1][0] = 1
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            extract_events(replacement, scene, route_context=context)
        with self.assertRaisesRegex(ValueError, "RouteContext"):
            extract_events(route, build_scene_context(manifest), route_context=context)
        fresh = RouteContext.build(scene, replacement)
        self.assertNotEqual(fresh.cumulative_distances, context.cumulative_distances)
        for options in (dict(legacy=True), dict(heading_window=1), dict(straight_angle=100.),
                        dict(anchors={"b": dict(source_id="b", route_index=12)})):
            with self.subTest(options=options):
                with self.assertRaisesRegex(ValueError, "RouteContext"):
                    extract_events(route, scene, route_context=context, **options)
                custom = RouteContext.build(scene, route, **options)
                self.assertEqual(extract_events(route, scene, route_context=custom, **options),
                                 extract_events(route, scene, **options))
