"""Compare indexed pass detection with scanning every building and path sample."""
from math import hypot
from random import Random
import unittest
from unittest.mock import patch

from . import events


def _all_pairs(points, scene, radius, spans=()):
    for bid in sorted(scene.buildings):
        if scene.spatial[bid][0] is not None:
            yield bid, range(1, len(points) - 1)


def _within_radius(points, scene, radius, candidates):
    # The grid may return extra pairs. Compare actual hits in order, before
    # tangent checks and the nearest-sample tie break can mask a missed pair.
    for bid, indices in candidates(points, scene, radius):
        center, bounds = scene.spatial[bid]
        x0, z0, x1, z1 = bounds or (*center, *center)
        for i in indices:
            x, z = points[i]
            if hypot(x - min(x1, max(x0, x)), z - min(z1, max(z0, z))) <= abs(radius):
                yield bid, i


class SpatialEventTests(unittest.TestCase):
    def test_indexed_pairs_and_events_match_full_scan(self):
        rng = Random(620100)
        buildings = {}
        for n in range(80):
            x, z = rng.randint(-320, 320) / 4, rng.randint(-192, 192) / 4
            if n % 2:
                buildings[str(n)] = dict(center=[x, 5, z])
            else:
                buildings[str(n)] = dict(bbox_xz=[x, z, x + rng.randrange(40), z + rng.randrange(24)])
        for bid, x in (("second", -19), ("first", -40)):
            buildings[bid] = dict(template_id="mill", building_ref="the mill", center=[x, -22],
                                  navigation=dict(can_be_ordinal=True, can_be_landmark=True))

        # Cross cell boundaries in both directions and revisit (16, -16).
        path = ([(x, 5, -16) for x in range(-48, 49)]
                + [(48, 5, z) for z in range(-15, 17)]
                + [(48 - i, 5, 16 - i) for i in range(1, 41)])
        points = [(x, z) for x, _, z in path]
        route = dict(path_world=path, edge_distances=[96, 32, 40])
        network = dict(nodes={"corner": dict(world_pos=path[96], kind="intersection")})
        for mode, legacy in (("off", False), ("on", False), ("legacy", True)):
            spec = dict(ordinal_mode=mode, ordinal_template="mill")
            scene = events.build_scene_context(dict(buildings=buildings, spec=spec, road_network=network))
            for radius in (0, 6.0, 7.0, 24.0, -6.0):
                with self.subTest(mode=mode, radius=radius):
                    self.assertEqual(list(_within_radius(points, scene, radius, events._pass_candidates)),
                                     list(_within_radius(points, scene, radius, _all_pairs)))
                    actual = events.extract_events(route, scene, pass_distance=radius, legacy=legacy)
                    with patch.object(events, "_pass_candidates", _all_pairs):
                        expected = events.extract_events(route, scene, pass_distance=radius, legacy=legacy)
                    self.assertEqual(actual, expected)
                    if mode == "on" and radius >= 6:
                        ordinal, = [e for e in actual if "building_ordinal" in e.metadata]
                        self.assertEqual(ordinal.metadata["counted_building_ids"], ["first", "second"])

    def test_distance_rounding_at_zero_cell_boundary(self):
        # Rounded distances can include the adjacent negative cell from
        # either direction, even when the path lies on a cell boundary.
        for x, center, radius in ((-1e-16, 6., 6.), (16., -1e-16, 16.), (-1e-200, 0., 0.)):
            route = dict(path_world=[(x, 5, z) for z in (-1, 0, 1)])
            manifest = dict(buildings={"mill": dict(center=[center, 0])})
            result = events.extract_events(route, manifest, pass_distance=radius)
            self.assertEqual([e.route_index for e in result if e.type == "PASS_BUILDING"], [1])

    def test_sparse_roads_and_large_radii(self):
        path = [(x, 5, 0) for x in (-1, 0, 1)]
        points = [(x, z) for x, _, z in path]
        for source in (dict(cells_xz=[[0, 0], [16, 0]]),
                       dict(centerline=[[0, 5, 0], [1e8, 5, 1e8]]), {}):
            segment = dict(from_node="a", to_node="b", **source)
            scene = events.build_scene_context(dict(
                road_network=dict(segments={"road": segment}),
                buildings={"far": dict(center=[0, 1e6]), "near": dict(center=[0, -5])}))
            self.assertNotIn("building_grid", vars(scene))
            self.assertNotIn("road_nearby_buildings", vars(scene))
            for radius in (6., 1e8, float("inf"), 6.):
                spans = [(0, 2, "road")]
                pairs = list(events._pass_candidates(points, scene, radius, spans))
                self.assertEqual([bid for bid, indices in pairs if 1 in indices],
                                 ["near"] if radius == 6 else ["far", "near"])
            self.assertEqual(len(scene.road_nearby_buildings), 2 if source else 0)

    def test_road_cell_padding_rounds_outward(self):
        # A lane change puts the path on the opposite edge of the road's cell.
        edge, radius = 15.999999999999998, 16.000000000000004
        segment = dict(from_node="a", to_node="b", bbox_xz=[edge, -1, edge, 1])
        scene = events.build_scene_context(dict(road_network=dict(segments={"r": segment}),
                                                buildings={"mill": dict(center=[-radius, 0])}))
        points = [(0, -1), (0, 0), (0, 1)]
        self.assertEqual(list(events._pass_candidates(points, scene, radius, [(0, 2, "r")])),
                         [("mill", [1])])

    def test_partial_road_span_and_off_road_bypass(self):
        # The road covers only the first half. The bypass brings another
        # building into range even though it is eight blocks from the road.
        path = [(x, 5, 7) for x in range(-48, 49)]
        path[15:34] = [(-33, 5, 6)] + [(x, 5, 5) for x in range(-32, -15)] + [(-15, 5, 6)]
        route = dict(path_world=path, segment_visits=[
            dict(road_segment_id="road", start_index=0, end_index=48)])
        segment = dict(from_node="a", to_node="b", centerline=[path[0], path[48]],
                       bbox_xz=dict(min=[-48, 7], max=[0, 7]))
        network = dict(segments={"road": segment},
                       nodes={"a": dict(world_pos=path[0]), "b": dict(world_pos=path[48])})
        buildings = {"detour": dict(center=[-24, -1]), "roadside": dict(center=[-8, 16]),
                     "later": dict(center=[40, 7])}
        scene = events.build_scene_context(dict(road_network=network, buildings=buildings))
        for radius, expected in ((0, ["later"]), (6, ["detour", "later"]),
                                 (24, ["detour", "roadside", "later"])):
            with self.subTest(radius=radius):
                result = events.extract_events(route, scene, pass_distance=radius)
                self.assertEqual([e.source_ids["building_id"] for e in result if e.type == "PASS_BUILDING"],
                                 expected)

    def test_boundary_ties_and_exclusions_without_roads_or_bounds(self):
        buildings = {
            "wide": dict(footprint_xz=dict(min=[-17, -56], max=[-15, -22])),
            "tie": dict(center=dict(x=-16.5, z=-11)),
            "approach": dict(approach_world_pos=[-16, 5, -16]),
            "outside": dict(center=[-16, -9.999]),
            "hidden": dict(center=[-16, -16], navigation=dict(can_be_landmark=False)),
            "missing": {},
            "start": dict(center=[-19, -16]),
            "goal": dict(center=[-15, -16]),
        }
        route = dict(path_world=[(x, 5, -16) for x in range(-21, -8)],
                     start_building_id="start", goal_building_id="goal")
        result = events.extract_events(route, dict(buildings=buildings), pass_distance=6)
        self.assertEqual([(e.source_ids["building_id"], e.route_index, e.slots.get("side"))
                          for e in result if e.type == "PASS_BUILDING"],
                         [("tie", 4, "right"), ("approach", 5, None), ("wide", 5, "left")])
