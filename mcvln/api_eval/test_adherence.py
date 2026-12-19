"""Offline geometry and turnaround tests for route adherence."""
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


class TestAdherence(unittest.TestCase):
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
