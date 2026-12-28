"""Regression cases for junction geometry and deliberate detours."""

import random
import unittest

from common.navigation import NavigationGeometry

from .anchors import Anchor
from .config import RouteConfig
from .long_route import _search_anchor_path, _short_start_t, _turn_issue, _turns, _validate_route
from .road_graph import RoadEdge, RoadGraph


def config(**options):
    return RouteConfig("manifest.json", (0, 5, 0), "test", 5,
                       min_steps=1, max_steps=100, min_anchors=2, **options)


def line(a, b):
    x, z = a
    u, v = b
    n = abs(x-u) + abs(z-v)
    return tuple((x + i*((u-x)//n), z + i*((v-z)//n)) for i in range(n+1))


def graph_for(points, shortcut=False):
    nodes = {str(i): Anchor(str(i), "road", (x, 5, z), str(i), "road",
                            grid_pos=(x, z), valid=True)
             for i, (x, z) in enumerate(points)}
    pairs = [(i, i+1) for i in range(len(points)-1)]
    if shortcut:
        pairs.append((0, len(points)-1))
    edges = []
    for i, j in pairs:
        path = line(points[i], points[j])
        edges.append(RoadEdge(str(i), str(j), f"s{i}_{j}", len(path)-1, path))
    return RoadGraph(nodes, edges)


class JunctionTests(unittest.TestCase):
    def setUp(self):
        self.geometry = NavigationGeometry(dict(
            world=dict(feet_y=5, bounds=dict(min=[0, 0, 0], size=[50, 16, 50])), road_network={}))

    def search(self, graph, **options):
        return _search_anchor_path(graph, self.geometry, "0", str(len(graph.anchors)-1),
                                   config(**options), random.Random(7), 100)

    def test_open_search_must_pass_the_row_and_respect_blocked_goals_and_limits(self):
        from .long_route import _iter_anchor_paths, _RoadIndex
        graph = graph_for([(x, 1) for x in (1, 5, 10, 16, 22, 27)])
        index = _RoadIndex(graph, self.geometry)
        index.blocked_goals.add("3")
        rows = {"2": [("1", "2")]}

        def endpoints(limit, start="0"):
            return [ids[-1] for ids, _, _ in _iter_anchor_paths(
                graph, self.geometry, start, None, config(), random.Random(1), limit, index, rows=rows)]

        self.assertEqual(endpoints(100), ["2", "4", "5"])
        self.assertEqual(endpoints(4), ["2"])
        self.assertEqual(endpoints(100, "5"), [])

    def test_guided_draws_rotate_starts_without_forcing_one_way(self):
        from .long_route import _guided_paths, _RoadIndex
        graph = graph_for([(x, 1) for x in (1, 5, 10, 16, 22)])
        index = _RoadIndex(graph, self.geometry)
        index.approaches = (("1", "2"), ("2", "1"))
        def collect():
            return [path[0] for seed, path in _guided_paths(
                graph, self.geometry, config(), index, random.Random(7)) if path]
        paths = collect()
        self.assertEqual(collect(), paths)
        self.assertEqual(len({p[0] for p in paths[:5]}), 5)
        self.assertTrue(all("1" in p and "2" in p for p in paths))

    def test_only_head_on_t_before_six_blocks_is_rejected(self):
        center = (10, 10)
        exits = {center: frozenset({(-1, 0), (0, -1), (0, 1)})}
        for distance in (4, 5, 6, 7):
            approach = line((10-distance, 10), center)
            for z in (9, 11):
                self.assertEqual(_short_start_t(approach + ((10, z),), exits), distance < 6)
            self.assertFalse(_short_start_t(approach, exits))  # Goal at the T.
        side = line((10, 6), center) + ((9, 10),)
        self.assertFalse(_short_start_t(side, exits))
        path = line((6, 10), center) + ((10, 11),)
        for other in ({(-1, 0), (0, 1)}, exits[center] | {(1, 0)}, {(-1, 0), (0, 1), (1, -1)}):
            self.assertFalse(_short_start_t(path, {center: frozenset(other)}))
        self.assertFalse(_short_start_t(((6, 9),) + path, exits))  # After an earlier bend.

    def test_joint_turns_count_across_short_straight_edges(self):
        for gap in (7, 8):
            graph = graph_for([(1, 1), (2, 1), (2, 3), (2, gap+1), (5, gap+1)])
            self.assertEqual(self.search(graph) is not None, gap == 8)
            self.assertIsNotNone(self.search(graph, min_turn_gap=7))

    def test_internal_bend_next_to_joint(self):
        graph = graph_for([(2, 1), (5, 6), (5, 12)])
        path = line((2, 1), (2, 6)) + line((2, 6), (5, 6))[1:]
        graph.edges[0] = RoadEdge("0", "1", "bent", len(path)-1, path)
        graph.rebuild_adjacency()
        self.assertIsNone(self.search(graph))

    def test_cluster_even_when_turns_are_eight_apart(self):
        graph = graph_for([(1, 1), (2, 1), (2, 9), (10, 9), (10, 11)])
        self.assertIsNone(self.search(graph))
        self.assertIsNotNone(self.search(graph_for([(1, 1), (2, 1), (2, 18), (10, 18), (10, 21)])))

    def test_windmill_s_bend(self):
        points = [(12, 5), (9, 5), (9, 1), (5, 1), (5, 9), (1, 9), (1, 5), (0, 5)]
        graph = graph_for(points)
        path = [points[0]]
        for edge in graph.edges:
            path.extend(edge.path_grid[1:])
        turns = _turns(path)
        self.assertEqual(len(turns), 6)
        self.assertEqual(_turn_issue(turns, 8), "turns_too_close")
        self.assertIsNone(self.search(graph))
        self.assertIsNotNone(self.search(graph_for([(12, 5), (5, 5), (0, 5)])))

    def test_local_ratio_at_threshold_and_explicit_detour(self):
        for depth in (3, 4):
            graph = graph_for([(2, 2), (2, 2+depth), (22, 2+depth), (22, 2)], shortcut=True)
            path = [(2, 2)]
            for edge in graph.edges[:3]:
                path.extend(edge.path_grid[1:])
            issue = _validate_route(list(graph.anchors), path, graph, self.geometry, config())
            self.assertEqual(issue, None if depth == 3 else "excessive_local_detour")
            detour = self.search(graph, route_mode="detour")
            self.assertEqual(detour is not None, depth == 4)
            if depth == 4:
                self.assertEqual(self.search(graph)[0], ["0", "3"])
                self.assertEqual(detour[0], ["0", "1", "2", "3"])

    def test_walkability_reuse_is_local_to_the_index_and_world(self):
        from .long_route import _RoadIndex
        graph = graph_for([(2, 2), (22, 2)])
        path = list(graph.edges[0].path_grid)
        index = _RoadIndex(graph, self.geometry)
        prior = index.allows_step.cache_info().hits
        self.assertIsNone(_validate_route(["0", "1"], path, graph, self.geometry, config(), index))
        self.assertEqual(index.allows_step.cache_info().hits - prior, len(path))
        other = NavigationGeometry(self.geometry.manifest)
        other.footprints.append((10, 2, 10, 2))
        for replay in (index, _RoadIndex(graph, other)):
            self.assertEqual(_validate_route(["0", "1"], path, graph, other, config(), replay),
                             "grid_position_not_walkable")

    def test_inaccessible_shortcut_cannot_force_a_detour(self):
        graph = graph_for([(2, 2), (2, 6), (22, 6), (22, 2)], shortcut=True)
        self.geometry.footprints.append((10, 2, 10, 2))
        self.assertEqual(self.search(graph)[0], ["0", "1", "2", "3"])
        self.assertIsNone(self.search(graph, route_mode="detour"))

    def test_config_validation(self):
        for options in (dict(min_turn_gap=0), dict(route_mode="other"),
                        dict(max_local_detour=.99), dict(max_local_detour=float("nan"))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                config(**options)
