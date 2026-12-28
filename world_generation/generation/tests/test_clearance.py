"""Voxel clearance at native XYZ spawn and turnaround positions."""
import unittest

import numpy as np

from clearance import blocked_approaches, endpoint_issue


class ClearanceTests(unittest.TestCase):
    def setUp(self):
        self.grid = np.zeros((6, 6, 6), dtype=np.uint16)
        self.origin = [-12, 3, 14]
        self.at = [-9, 5, 17]
        self.manifest = {"buildings": [{"entrances": [{"approach_world_pos": self.at}]}]}
        self.names = ["minecraft:air", "minecraft:glass", "minecraft:smooth_sandstone",
                      "minecraft:oak_stairs", "minecraft:glass_pane", "minecraft:blue_stained_glass"]

    def blocked(self):
        return blocked_approaches(self.manifest, self.grid, self.origin, self.names)

    def test_all_four_columns_at_feet_and_head_and_negative_world_origin(self):
        for x in (2, 3):
            for y in (2, 3):
                for z in (2, 3):
                    for state in (1, 2, 5):
                        self.grid.fill(0)
                        self.grid[x, y, z] = state
                        self.assertEqual(self.blocked(), {tuple(self.at)})

    def test_partial_shapes_and_floor_are_not_full_block_proof(self):
        self.grid[:, 1, :] = 2
        self.grid[2, 2, 3] = 3
        self.grid[3, 2, 2] = 4
        self.grid[4, 2, 3] = 2
        self.assertFalse(self.blocked())

    def test_report_is_position_based_and_covers_actual_turnaround(self):
        self.grid[2, 2, 3] = 1
        other = [-8, 5, 17]
        for anchor in ("road:1", "building:1:entrance:side"):
            self.assertEqual(endpoint_issue(dict(path_world=[self.at, other], start_anchor_id=anchor),
                                            self.blocked()), "blocked_entrance_start")
        self.assertEqual(endpoint_issue(dict(path_world=[other, self.at]), self.blocked()),
                         "blocked_entrance_goal")
        path = [other, self.at, other]
        self.assertEqual(endpoint_issue(dict(path_world=path, turnaround_index=1), self.blocked()),
                         "blocked_entrance_goal")

    def test_negative_neighbour_at_grid_edge_never_wraps_around(self):
        self.at[0] = self.origin[0]
        self.grid[-1, 2, 2] = 1
        self.assertFalse(self.blocked())
