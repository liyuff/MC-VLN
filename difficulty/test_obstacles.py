"""Obstacle presets and directional labels across one- and two-way tasks."""

from unittest import TestCase

from capture.obstacles import check_crossings
from common.obstacle_labels import mirror_obstacles
from world_generation.obstacles import validate_settings
from .obstacles import obstacle_options, obstacle_stats


class ObstacleLevelsTests(TestCase):
    def test_clear_world_and_medium_side_constraints(self):
        world, route, labels = obstacle_options("easy")
        self.assertEqual(world["obstacle_mode"], "none")
        self.assertEqual((route["min_obstacles"], route["max_obstacles"]), (0, 0))
        self.assertEqual(labels["obstacle_hint"], "off")
        world, route, labels = obstacle_options("medium")
        self.assertEqual(world["obstacle_mode"], "mixed")
        self.assertEqual((route["min_obstacles"], route["max_obstacles"]), (1, 2))
        self.assertEqual(route["bypass_side"], "either")
        self.assertEqual(route["required_obstacles"], ())
        self.assertEqual(labels["obstacle_hint"], "on")
        for side in ("left", "right", "random"):
            _, params, _ = obstacle_options("medium", side)
            self.assertEqual(params["bypass_side"], side)
            self.assertEqual(params["required_obstacles"], ("bypass",))

    def test_hard_requires_both_and_no_hint(self):
        world, route, labels = obstacle_options("hard")
        self.assertEqual(world["obstacle_mode"], "mixed")
        self.assertEqual((route["min_obstacles"], route["max_obstacles"]), (2, 4))
        self.assertEqual(set(route["required_obstacles"]), {"jump", "bypass"})
        self.assertEqual(route["bypass_side"], "random")
        self.assertEqual(obstacle_options("hard", "left")[1]["bypass_side"], "left")
        self.assertEqual(labels["obstacle_hint"], "off")
        for level in ("medium", "hard"):
            opts, _, _ = obstacle_options(level)
            validate_settings(opts["obstacle_mode"], opts["obstacle_density"],
                              opts["obstacle_min_spacing"], opts["obstacle_min_anchor_distance"])

    def test_no_hidden_side_requirement_for_model(self):
        route = {"obstacles": [dict(obstacle_id="a", kind="bypass", side="left",
                                     reference_side="left", path_index=10, center=[0, 5, 0],
                                     direction=[1, 0])]}
        # Moving east past the post on its right, contrary to the expert's left lane.
        positions = [(i / 4 + .5, 5, 1.5) for i in range(-8, 9)]
        jumps = [False] * (len(positions) - 1)
        self.assertTrue(check_crossings(route, positions, jumps, hinted=False)[0]["passed"])
        self.assertFalse(check_crossings(route, positions, jumps, hinted=True)[0]["passed"])
        self.assertFalse(check_crossings(route, positions, jumps, hinted=False, expert=True)[0]["passed"])

    def test_stats_group_outbound_only(self):
        self.assertEqual(obstacle_stats({}, {})["count"], 0)
        obs = [dict(kind="bypass", side="either", reference_side="right", path_index=9, direction=[1,0]),
               dict(kind="jump", side=None, reference_side=None, path_index=25, direction=[0,1])]
        label = dict(task="return_to_start", obstacle_hint=True)
        expanded = dict(obstacles=mirror_obstacles(obs, 40), turnaround_index=40)
        stats = obstacle_stats(dict(obstacles=obs), label)
        self.assertEqual(stats, obstacle_stats(expanded, label))
        self.assertEqual(stats, dict(count=2, jump=1, bypass=1, by_side={"either": 1},
                                     reference_sides={"right": 1}, hinted=True, return_count=2))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            obstacle_options("extreme")
        with self.assertRaises(ValueError):
            obstacle_options("medium", "both")
