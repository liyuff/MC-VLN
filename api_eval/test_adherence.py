"""Offline geometry and turnaround tests for route adherence."""
import math
import unittest

from .adherence import route_adherence


A, B, C = [0, 5, 0], [10, 5, 0], [10, 5, 8]
ROADS = [
    dict(segment_id="ab", centerline=[A, B], width=3,
         bbox_xz={"min": [0, -1], "max": [10, 1]}),
    dict(segment_id="bc", centerline=[B, C], width=3,
         bbox_xz={"min": [9, 0], "max": [11, 8]}),
]
WORLD = dict(road_network=dict(segments=ROADS))


def route(points, edges):
    return dict(road_segment_ids=edges,
                anchors=[dict(world_pos=p, anchor_type="intersection") for p in points])


LINE = route([A, B], ["ab"])
TURN = route([A, B, C], ["ab", "bc"])
BACK = dict(route([A, B, C, B, A], ["ab", "bc", "bc", "ab"]),
            task="return_to_start", turnaround_index=18)


class TestAdherence(unittest.TestCase):
    def test_entrance_connection_is_local_and_reversible(self):
        path = [[x, 5, 7] for x in range(4, 0, -1)] + [[0, 5, z] for z in range(7, -1, -1)]
        road = dict(segment_id="access", axis="z", width=3,
                    bbox_xz={"min": [-1, 0], "max": [1, 10]}, centerline=[A, [0, 5, 10]])
        entrance = dict(world_pos=path[0], source_kind="building", source_id="mill",
                        anchor_type="building_approach")
        world = dict(road_network=dict(segments=[road]), buildings=[
            dict(instance_id="mill", entrances=[dict(approach_world_pos=path[0])])])
        ref = dict(path_world=path + path[-2::-1], anchors=[entrance, dict(world_pos=A), entrance],
                   road_segment_ids=["access"] * 2, edge_distances=[11, 11],
                   task="return_to_start", turnaround_index=11)
        for width in ("auto", 2.0, 1.0, .5):
            data = route_adherence(ref, world, ref["path_world"], width=width, turnaround_frame=11)
            for side in ("outbound", "return"):
                self.assertAlmostEqual(data[side]["inside"], 11)
                self.assertAlmostEqual(data[side]["rar"], 1)
            # No rectangle spanning the door and the remote end of this road.
            shortcut = route_adherence(ref, world, [path[0], A], width=width)
            self.assertLess(shortcut["outbound"]["rar"], .9)
            parallel = route_adherence(ref, world, [[4, 5, 3], [2.5, 5, 3]], width=width)
            self.assertEqual(parallel["outbound"]["inside"], 0)
        self.assertNotIn("control_paths", road)
        # A nearby start or a fabricated path without a matching entrance cannot widen the road.
        invalid = dict(world, buildings=[])
        self.assertAlmostEqual(route_adherence(ref, invalid, path)["outbound"]["inside"], 9)
        self.assertEqual(route_adherence(ref, world, [path[0], [4, 5, 4]])["outbound"]["inside"], .5)
        indexed = dict(world, buildings={"mill": world["buildings"][0]})
        self.assertEqual(route_adherence(ref, indexed, path)["outbound"]["inside"], 11)
        # A road endpoint at the same coordinate is not itself an entrance.
        wrong = dict(entrance, anchor_type="intersection")
        fake = dict(ref, anchors=[wrong, dict(world_pos=A), wrong])
        self.assertEqual(route_adherence(fake, world, path)["outbound"]["inside"], 9)

    def test_remote_control_excursion_is_bounded_and_specific_to_its_road(self):
        path = [[i, 5, 0] for i in range(11)]
        remote = dict(LINE, edge_distances=[10], path_world=path,
                      interactions=[dict(branch_index=4, visit=[4, 5, 4])])
        visit = [A, [4,5,0], [4,5,4], [4,5,0], B]
        for width in ("auto", 1.5):
            self.assertAlmostEqual(route_adherence(remote, WORLD, visit, width=width)["outbound"]["rar"], 1.)
            self.assertLess(route_adherence(LINE, WORLD, visit, width=width)["outbound"]["rar"], 1.)
            bypass = [A, [4,5,0], [4,5,-4], [4,5,0], B]
            self.assertLess(route_adherence(remote, WORLD, bypass, width=width)["outbound"]["rar"], 1.)
        self.assertNotIn("control_paths", ROADS[0])

    def test_auto_counts_only_the_paved_lane_inside_a_narrow_gate(self):
        spur = dict(segment_id="ab", axis="x", width=2, centerline=[A, B],
                    bbox_xz={"min": [0, 0], "max": [10, 1]},
                    cells_xz=[[x, z] for x in range(11) for z in range(2 if x < 9 else 1)])
        world = dict(road_network=dict(segments=[spur]))
        for z, expected in ((.5, 1.), (1.5, .5)):
            path = [[8, 5, z], [10, 5, z]]
            self.assertEqual(route_adherence(LINE, world, path)["outbound"]["rar"], expected)

    def test_diagonal_does_not_count_empty_corner_as_pavement(self):
        end = [10,5,10]
        road = dict(segment_id="a", axis="diag", width=3, centerline=[A,end],
                    bbox_xz={"min":[-1,-1], "max":[11,11]})
        case, world = route([A,end], ["a"]), dict(road_network=dict(segments=[road]))
        self.assertAlmostEqual(route_adherence(case, world, [A,end])["outbound"]["rar"], 1)
        off = [[0,5,8], [2,5,10]]
        self.assertEqual(route_adherence(case, world, off)["outbound"]["rar"], 0)

    def test_diagonal_auto_uses_exact_paved_cells(self):
        end = [10, 5, 10]
        road = dict(segment_id="diag", axis="diag", width=3, centerline=[A, end],
                    bbox_xz={"min": [-1, -1], "max": [11, 11]},
                    cells_xz=[[x, z] for x in range(11) for z in range(11) if abs(x-z) <= 2])
        line = route([A, end], ["diag"])
        world = dict(road_network=dict(segments=[road]))
        edge = [[4.1, 5, 6.9], [4.3, 5, 6.9]]
        self.assertEqual(route_adherence(line, world, edge)["outbound"]["rar"], 1)
        self.assertEqual(route_adherence(line, world, edge, width=3)["outbound"]["rar"], 0)
        border = [[4, 5, 6], [4, 5, 8]]
        self.assertAlmostEqual(route_adherence(line, world, border)["outbound"]["rar"], .5)

    def test_auto_endpoints_and_vertical_motion(self):
        row = route_adherence(LINE, WORLD, [A, [0, 6, 0], [14, 5, 0]])
        self.assertEqual(row["outbound"], {"inside": 11., "total": 14., "rar": 11/14})
        self.assertIsNone(row["return"])
        self.assertIsNone(route_adherence(LINE, WORLD, [A, A])["outbound"]["rar"])

    def test_auto_paved_edges_and_fixed_width_centerline(self):
        # Paved z cells -1, 0, 1 span [-1, 2]. The width-3 strip stays at [-1.5, 1.5].
        for z, auto, fixed in ((-1.4, 0, 1), (-1, 1, 1), (1.6, 1, 0), (2, 1, 0), (2.01, 0, 0)):
            with self.subTest(z=z):
                points = [[2, 5, z], [8, 5, z]]
                self.assertEqual(route_adherence(LINE, WORLD, points)["outbound"]["rar"], auto)
                self.assertEqual(route_adherence(LINE, WORLD, points, width=3)["outbound"]["rar"], fixed)

    def test_auto_negative_x_and_z(self):
        a, b = [-5, 5, -10], [-5, 5, -2]
        road = dict(segment_id="ab", centerline=[a, b], width=3,
                    bbox_xz={"min": [-6, -10], "max": [-4, -2]})
        world = dict(road_network=dict(segments=[road]))
        for x, expected in ((-6.01, 0), (-6, 1), (-3, 1), (-2.99, 0)):
            with self.subTest(x=x):
                row = route_adherence(route([a, b], ["ab"]), world, [[x, 5, -9], [x, 5, -2]])
                self.assertEqual(row["outbound"]["rar"], expected)

    def test_cross_boundary_with_endpoints_outside(self):
        points = [[4, 5, -3], [4, 5, 3]]
        self.assertEqual(route_adherence(LINE, WORLD, points)["outbound"]["rar"], .5)
        self.assertAlmostEqual(route_adherence(LINE, WORLD, points, width=2.5)["outbound"]["inside"], 2.5)

    def test_finite_round_caps_and_overlapping_intervals(self):
        points = [[-2, 5, .6], [12, 5, .6]]
        actual = route_adherence(LINE, WORLD, points, width=2)
        self.assertAlmostEqual(actual["outbound"]["inside"], 10 + 2*math.sqrt(1-.6**2))
        road = dict(ROADS[0], centerline=[[0, 0], [5, 0], [10, 0]])
        world = dict(road_network=dict(segments=[road]))
        self.assertAlmostEqual(route_adherence(LINE, world, points, width=2)["outbound"]["inside"], 11.6)

    def test_diagonal_segment(self):
        road = dict(segment_id="ab", centerline=[[0, 0], [10, 10]], width=2)
        world = dict(road_network=dict(segments=[road]))
        row = route_adherence(LINE, world, [[0, 5, 10], [10, 5, 0]])
        self.assertAlmostEqual(row["outbound"]["inside"], 2.)

    def test_only_current_road_counts(self):
        row = route_adherence(TURN, WORLD, [A, B, [20, 5, 0], B, C])
        self.assertAlmostEqual(row["outbound"]["inside"], 10 + 2*2 + 8)
        self.assertEqual(row["outbound"]["total"], 38)
        # A shortcut straight to the next leg does not count as passing B.
        shortcut = route_adherence(TURN, WORLD, [A, C, [10, 5, 2]])
        self.assertAlmostEqual(shortcut["outbound"]["inside"], math.hypot(10, 8)*2/8)

    def test_mirrored_route_actual_turnaround(self):
        row = route_adherence(BACK, WORLD, [A, B, C, B, A, [-2, 5, 0]], turnaround_frame=2)
        self.assertEqual(row["outbound"], {"rar": 1., "inside": 18., "total": 18.})
        self.assertEqual(row["return"], {"rar": .9, "inside": 18., "total": 20.})

    def test_missing_turnaround_or_no_movement_after_turn(self):
        row = route_adherence(BACK, WORLD, [A, B, [10, 5, 3]])
        self.assertIsNone(row["return"])
        self.assertEqual(row["outbound"]["total"], 13.)
        reached = route_adherence(BACK, WORLD, [A, B, C], turnaround_frame=2)
        self.assertEqual(reached["return"], {"rar": None, "inside": 0., "total": 0.})

    def test_invalid_inputs(self):
        for width in (0, -1, math.nan, math.inf, True, "wide"):
            with self.subTest(width=width), self.assertRaises(ValueError):
                route_adherence(LINE, WORLD, [A, B], width=width)
        for index in (-1, 3, True):
            with self.subTest(index=index), self.assertRaises(ValueError):
                route_adherence(BACK, WORLD, [A, B, C], turnaround_frame=index)
        with self.assertRaises(ValueError):
            route_adherence(LINE, WORLD, [A, B], turnaround_frame=1)
        with self.assertRaises(ValueError):
            route_adherence(TURN, WORLD, [A, [math.nan, 2, 3]])
        with self.assertRaises(ValueError):
            route_adherence(dict(TURN, task="return_to_start"), WORLD, [A, B, C])


if __name__ == "__main__":
    unittest.main()
