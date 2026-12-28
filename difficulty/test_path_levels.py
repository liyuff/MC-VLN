"""Tests of outbound thresholds, centerline headings and memory windows."""

from math import sqrt
import unittest
from unittest.mock import patch

from instruction import RouteContext
from instruction.events import build_scene_context
from .environment import route_environment
from .path_levels import memory_options, path_limits, path_stats, route_options


def fixture(points, branches=()):
    """A sequence of straight segments. Add a dead-end exit at each named choice."""
    positions = {str(i): p for i, p in enumerate(points)}
    roads, lengths, path = [], [], []
    for i, ((x,z),(xx,zz)) in enumerate(zip(points, points[1:])):
        n = max(abs(xx-x), abs(zz-z))
        dx, dz = (xx-x)//n, (zz-z)//n
        path.extend([[x+k*dx, 1, z+k*dz] for k in range(n)])
        lengths.append(n)
        roads.append(dict(id=f"r{i}", from_node=str(i), to_node=str(i+1),
                          axis="diag" if dx and dz else "x" if dx else "z",
                          centerline=[[xx,zz],[x,z]]))
    path.append([xx,1,zz])
    for i, offset in branches:
        dest = f"s{i}"
        x,z = points[i]
        positions[dest] = (x+offset[0], z+offset[1])
        roads.append(dict(id=dest, from_node=str(i), to_node=dest))
    nodes = [dict(id=k,world_pos=[x,1,z]) for k,(x,z) in positions.items()]
    scene = build_scene_context(dict(road_network=dict(nodes=nodes,segments=roads)))
    route = dict(path_world=path, anchor_ids=list(map(str,range(len(points)))),
                 road_segment_ids=[r["id"] for r in roads[:len(lengths)]], edge_distances=lengths)
    return scene, route


class PathLevelTests(unittest.TestCase):
    def test_distance_uses_input_precision_before_event_normalization(self):
        origin = 2**53
        scene, route = fixture([(origin, 0), (origin+3, 0)])
        context = RouteContext.build(scene, route)
        self.assertEqual(context.cumulative_distances, (0., 1., 2., 3.))
        self.assertIsInstance(context.path[0][0], float)
        self.assertEqual(path_stats(scene, route, "easy", "easy", route_context=context)[0]["length_blocks"], 3.)

    def test_statistics_share_distances_and_need_no_events(self):
        scene, route = fixture([(0, 0), (30, 0), (40, 10), (40, 85)], [(1, (5, 0))])
        context = RouteContext.build(scene, route)
        distances = context.cumulative_distances
        self.assertAlmostEqual(distances[-1], 105 + 10 * sqrt(2))
        with patch.object(RouteContext, "make_junction_events", side_effect=AssertionError):
            expected = path_stats(scene, route, "medium", "easy")
            with patch.object(RouteContext, "build", side_effect=AssertionError):
                self.assertEqual(path_stats(scene, route, "medium", "easy", route_context=context), expected)
                self.assertIs(context.cumulative_distances, distances)
                self.assertEqual(route_environment(scene, route, "medium", route_context=context),
                                 route_environment(scene, route, "medium"))

    def test_option_fields_and_invalid_levels(self):
        self.assertEqual(route_options("hard"),dict(min_steps=200,max_steps=300,
                                                   min_diagonal_segments=1,max_diagonal_segments=2))
        self.assertEqual(path_limits("medium","easy")["min_turns"],2)
        self.assertEqual(memory_options("medium"),{"return_to_start":False})
        self.assertEqual(memory_options("hard"),{"return_to_start":True})
        for fn in (route_options,memory_options):
            with self.assertRaises(ValueError):
                fn("unknown")

    def test_straight_exits_bends_and_round_trip_are_distinct(self):
        args = fixture([(0,0),(10,0),(30,0),(30,20),(30,40),(30,55)],
                       [(1,(0,5)), (2,(8,0)), (4,(6,0))])
        hard, reason = path_stats(*args,"easy","hard")
        self.assertIsNone(reason)
        self.assertEqual(hard["turn_indices"],[30])
        self.assertEqual(hard["decision_indices"],[10,30,70])
        self.assertEqual(hard["peak_decisions"],3)
        self.assertEqual(hard["total_steps"],170)
        easy, reason = path_stats(*args,"easy","easy")
        self.assertEqual(easy["total_steps"],85)
        self.assertEqual(easy["peak_decisions"],3)

    def test_forced_bends_do_not_count_as_decisions(self):
        args = fixture([(0,0),(45,0),(45,30)])
        result, reason = path_stats(*args,"easy","medium")
        self.assertEqual(result["turns"],1)
        self.assertEqual(result["peak_decisions"],0)
        self.assertEqual(reason,"too_few_consecutive_decisions")

    def test_window_boundary_in_blocks(self):
        for step, expected in [(74,2),(75,1)]:
            args = fixture([(0,0),(10,0),(step,0),(step,10)],
                           [(1,(0,-5)),(2,(5,0))])
            result, reason = path_stats(*args,"easy","medium")
            self.assertEqual(result["peak_decisions"],expected)
            self.assertEqual(reason is None, expected==2)

    def test_centerline_ignores_single_lane_correction(self):
        scene,route = fixture([(0,0),(20,0),(40,0),(60,0)],[(1,(0,7)),(2,(0,7))])
        route["path_world"][19][2] = 1
        stats, reason = path_stats(scene,route,"easy","easy")
        self.assertEqual(stats["turns"],0)
        self.assertEqual(reason,"turn_count_out_of_range")

    def test_two_45_degree_turns_per_diagonal(self):
        args = fixture([(0,0),(40,0),(60,20),(60,80)],[(1,(10,0)),(2,(-10,0))])
        stats, reason = path_stats(*args,"medium","medium")
        self.assertIsNone(reason)
        self.assertEqual(stats["turn_angles"],[45,45])
        self.assertEqual(stats["turns_45"],2)
        self.assertEqual(stats["diagonal_segments"],1)
        self.assertAlmostEqual(stats["length_blocks"],100+20*sqrt(2))

    def test_route_length_and_diagonal_limits(self):
        args = fixture([(0,0),(40,0),(50,10),(50,40)])
        self.assertEqual(path_stats(*args,"easy","easy")[1],"diagonal_count_out_of_range")
        self.assertEqual(path_stats(*args,"hard","easy")[1],"route_length_out_of_range")
        args = fixture([(0,0),(100,0),(100,110)])
        self.assertEqual(path_stats(*args,"hard","easy")[1],"diagonal_count_out_of_range")
