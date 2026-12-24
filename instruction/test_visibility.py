"""Deterministic voxel geometry, independent of any Minecraft runtime."""
from io import BytesIO
import unittest
from unittest.mock import patch

import numpy as np

from . import visibility
from .visibility import VisibilityIndex


def village(wall=0, facade=True, **options):
    # Origin is deliberately negative. The player walks towards +Z.
    grid = np.zeros((24, 10, 32), dtype=np.uint16)
    grid[:, 0, :] = 1
    if facade:
        grid[10:14, 1:4, 20:23] = 1
    if wall:
        grid[:, 1:wall+1, 16] = 1
    data = BytesIO()
    np.savez(data, grid=grid, origin=[-12, 0, -8], surface_y=0,
             block_names=["minecraft:air", "minecraft:stone"])
    data.seek(0)
    building = {"instance_id": "inn", "bbox": {"min": [-2, 0, 12], "max": [1, 3, 14]}}
    return VisibilityIndex({"buildings": [building]}, data, **options)


class VisibilityTests(unittest.TestCase):
    path = [(0, 1, z) for z in range(10)]

    def test_batch_cache_uses_exact_pose_and_building_and_keeps_zeroes(self):
        index = village(cache_ratios=True)
        eye = list(self.path[0])
        with patch.object(index, "measure", wraps=index.measure) as measure:
            self.assertEqual(index.visible_ratio("inn", eye, 0), 1)
            self.assertEqual(index.visible_ratio("inn", tuple(eye), 0, 0), 1)
            self.assertEqual(measure.call_count, 1)
            self.assertEqual(index.visible_ratio("inn", eye, 180), 0)
            self.assertEqual(index.visible_ratio("inn", eye, 180), 0)
            self.assertEqual(index.visible_ratio("inn", eye, 0, 60), 0)
            self.assertEqual(index.visible_ratio("other", eye, 0), 0)
            eye[2] += 0.001
            self.assertEqual(index.visible_ratio("inn", eye, 0), 1)
            self.assertEqual(measure.call_count, 5)
        self.assertEqual(village(wall=5, cache_ratios=True).visible_ratio("inn", self.path[0], 0), 0)

    def test_eviction_and_route_windows_are_independent(self):
        index = village(cache_ratios=True)
        with patch.object(visibility, "_RATIO_CACHE_LIMIT", 2), patch.object(
                index, "measure", wraps=index.measure) as measure:
            for i in (0, 1, 0, 2, 0, 1):
                self.assertEqual(index.visible_ratio("inn", self.path[i], 0), 1)
            self.assertEqual(measure.call_count, 4)
        self.assertEqual(index.visible_span("inn", self.path, 0, 4), [0, 3])
        self.assertIsNone(index.visible_span("inn", self.path, 1, 4))

    def test_camera_orientation_fov_and_range(self):
        index = village()
        eye = self.path[0]
        self.assertEqual(index.visible_ratio("inn", eye, 0), 1)
        self.assertEqual(index.visible_ratio("inn", eye, 180), 0)
        self.assertEqual(index.visible_ratio("inn", eye, 0, 60), 0)
        self.assertGreater(index.visible_ratio("inn", eye, 45), 0)
        self.assertGreater(village(width=360).visible_ratio("inn", eye, 45), 0)
        square = village(width=360, vertical_fov=70)
        self.assertEqual(square.visible_ratio("inn", eye, 45), 0)
        self.assertEqual(village(landmark_max_distance=10).visible_ratio("inn", eye, 0), 0)
        self.assertGreater(index.visible_ratio("inn", (7, 1, 13), 90), 0)
        self.assertEqual(index.visible_ratio("inn", (7, 1, 13), -90), 0)

    def test_default_matches_100_degree_projection(self):
        eye = self.path[0]
        self.assertEqual(village().measure("inn", eye, 0),
                         village(vertical_fov=100).measure("inn", eye, 0))

    def test_voxel_occlusion_is_distinct_from_out_of_frame(self):
        for height, yaw, expected in ((0, 0, {"clear"}), (5, 0, {"blocked"}), (5, 180, set())):
            index = village(wall=height)
            rays = {}
            measured = index.measure("inn", self.path[0], yaw, rays=rays)
            self.assertEqual(measured, index.measure("inn", self.path[0], yaw))
            self.assertEqual(set(rays), expected)

    def test_projected_samples_and_no_evidence(self):
        index = village(vertical_fov=70)
        eye = self.path[0]
        ratio, box = index.measure("inn", eye, 0)
        self.assertEqual(ratio, index.visible_ratio("inn", eye, 0))
        self.assertEqual(box, [287, 161, 353, 204])
        self.assertLess(index.measure("inn", eye, 20)[1][2], 320)
        self.assertLess(index.measure("inn", eye, 0, 10)[1][3], 180)
        self.assertEqual(index.measure("inn", eye, 180), (0.0, None))
        self.assertEqual(village(wall=5).measure("inn", eye, 0), (0.0, None))
        self.assertEqual(index.measure("missing", eye, 0), (0.0, None))

    def test_occlusion_and_empty_bbox(self):
        eye = self.path[0]
        self.assertEqual(village(wall=5).visible_ratio("inn", eye, 0), 0)
        partial = village(wall=2).visible_ratio("inn", eye, 0)
        self.assertGreater(partial, 0)
        self.assertLess(partial, 1)
        self.assertEqual(village(facade=False).visible_ratio("inn", eye, 0), 0)
        self.assertIsNone(village().visible_span("missing", self.path, 0, 9))

    def test_requires_distance_not_sample_count(self):
        index = village()
        self.assertIsNone(index.visible_span("inn", self.path, 0, 3))
        self.assertEqual(index.visible_span("inn", self.path, 0, 4), [0, 3])
        sparse = village(visibility_sample_step=2, visibility_lookahead=5)
        self.assertEqual(sparse.visible_span("inn", self.path, 0, 9), [4, 8])
        duplicate = [self.path[0]] * 4 + self.path[1:4]
        self.assertIsNone(index.visible_span("inn", duplicate, 0, len(duplicate)-1))

    def test_no_post_turn_credit_or_disconnected_intervals(self):
        corner = [(x, 1, 3) for x in range(-7, 0)] + [(0, 1, z) for z in range(3, 8)]
        index = village(vertical_fov=30, width=360)
        self.assertIsNone(index.visible_span("inn", corner, 0, 7))
        self.assertEqual(index.visible_span("inn", corner, 7, 11), [7, 10])
        index.visible_ratio = lambda key, pos, yaw: 0 if pos[2] in (3, 6) else 1
        self.assertIsNone(index.visible_span("inn", self.path, 0, 9))
        index.visible_ratio = lambda key, pos, yaw: 0 if pos[2] == 4 else 1
        self.assertEqual(index.visible_span("inn", self.path, 0, 9), [5, 8])

    def test_invalid_parameters(self):
        for options in (dict(visibility_sample_step=0), dict(min_visible_distance=-1),
                        dict(min_visible_ratio=1.1), dict(pitch=91)):
            with self.assertRaises(ValueError):
                village(**options)

    def test_named_clock_must_be_in_view_even_if_most_of_the_wall_is_visible(self):
        grid = np.zeros((16, 12, 24), dtype=np.uint16)
        grid[3:14, 1:10, 15:18] = 1
        grid[8, 6:9, 15] = 2
        grid[7, 6, 15] = 2
        data = BytesIO()
        np.savez(data, grid=grid, origin=[0, 0, 0], surface_y=0,
                 block_names=["minecraft:air", "minecraft:bricks", "minecraft:gray_concrete"])
        data.seek(0)
        station = dict(instance_id="s", building_ref="the central clock train station",
                       template_id="mcvln:transport/train_station/plains_central_clock_train_station",
                       bbox=dict(min=[3, 1, 15], max=[13, 9, 17]))
        wall = dict(station, instance_id="w", building_ref="the brick building")
        index = VisibilityIndex({"buildings": [station, wall]}, data)
        self.assertGreaterEqual(index.visible_ratio("s", (8, 1, 1), 0), 0.25)
        self.assertGreaterEqual(index.visible_ratio("w", (8, 1, 10), 0), 0.25)
        self.assertEqual(index.visible_ratio("s", (8, 1, 10), 0), 0)
        self.assertEqual(index.visible_ratio("s", (8, 1, 22), 180), 0)
