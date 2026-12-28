"""Compare grid candidates to inclusive cell intersections and exact geometry."""

from math import floor
from random import Random
import unittest

from .spatial_index import SpatialGrid


class SpatialGridTests(unittest.TestCase):
    def test_closed_edges_and_negative_fractional_coordinates(self):
        grid = SpatialGrid({"z": (-16, -0.25, 0, 16), "a": (0, 0, 0, 0),
                            "b": (-16.001, 0, -16.001, 0)})
        self.assertEqual(grid.near_point(0, 0), ["a", "z"])
        self.assertEqual(grid.near_point(-16, 0), ["z"])
        self.assertEqual(grid.near_point(-16, 0, 0.5), ["b", "z"])
        self.assertEqual(grid.near_box(-32, -16, 16, 16), ["a", "b", "z"])
        self.assertEqual(grid.near_point(0, 16), ["z"])
        self.assertEqual(SpatialGrid({}).near_box(-1, -1, 1, 1), [])

    def test_queries_match_full_scan_of_cell_ranges(self):
        rng = Random(620100)

        def box():
            x, z = rng.uniform(-100, 100), rng.uniform(-100, 100)
            return x, z, x + rng.uniform(0, 40), z + rng.uniform(0, 40)

        boxes = {str(i): box() for i in range(120)}
        for size in (16, 7.5):
            grid = SpatialGrid(boxes, cell_size=size)
            indexed = {key: tuple(floor(v / size) for v in rect) for key, rect in boxes.items()}
            for radius in (0, 6., 7., 24., 1e8):
                for _ in range(20):
                    x, z, u, v = box()
                    left, top = floor((x-radius)/size), floor((z-radius)/size)
                    right, bottom = floor((u+radius)/size), floor((v+radius)/size)
                    expected = sorted(key for key, (a, b, c, d) in indexed.items()
                                      if a <= right and c >= left and b <= bottom and d >= top)
                    self.assertEqual(grid.near_box(x, z, u, v, radius), expected)
                    self.assertEqual(grid.near_point(x, z, radius), grid.near_box(x, z, x, z, radius))
