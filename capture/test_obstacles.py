"""Geometry, controller and evidence required for a physical obstacle passage."""
from unittest import TestCase

from . import CaptureConfig, Pose, RouteFollower
from .obstacles import check_crossings, gap_edges, motion_targets, relative
from common.obstacle_labels import mirror_obstacles
from world_generation.obstacles import template_fields


def site(dx, dz, side):
    return dict(center=[-5, 5, 4], path_index=10, obstacle_id="obs_001",
                direction=[dx, dz], side=side, reference_side=side,
                kind="bypass" if side else "jump")


def line(dx, dz):
    return [[-5+i*dx, 5, 4+i*dz] for i in range(-10, 11)]


class ControllerTests(TestCase):
    def test_lanes_in_all_headings_and_reverse(self):
        for dx, dz in [(0, 1), (0, -1), (1, 0), (-1, 0)]:
            for side, expected in [("left", -1), ("right", 1)]:
                with self.subTest(heading=(dx, dz), side=side):
                    path = line(dx, dz)
                    labels = mirror_obstacles([site(dx, dz, side)], 20)
                    targets, jumps = motion_targets(path + path[-2::-1], labels)
                    self.assertEqual(targets, targets[::-1])
                    self.assertEqual(targets[:5], tuple(path[:5]))
                    self.assertFalse(jumps)
                    self.assertEqual(relative(labels[0], targets[10])[1], expected)
                    self.assertEqual(relative(labels[1], targets[30])[1], -expected)

    def test_jump_once_and_align_by_semantic_index(self):
        config = CaptureConfig(map_dir=".")
        path = line(1, 0)
        ob = site(1, 0, None)
        follower = RouteFollower(path, config, [ob])
        actions = []
        for i, (x, y, z) in enumerate(follower.path_world):
            height = 1.2 if 10 <= i <= 11 else 0
            decision = follower.update(Pose(x, y+height, z, -90, 0), i)
            actions.append(decision.action.get("jump", 0))
        self.assertTrue(follower.done)
        self.assertEqual(sum(actions), 1)
        self.assertEqual(actions[9], 1)
        aligned = follower.alignment([], len(path))["route_points"]
        self.assertEqual(aligned[10]["world_pos"], path[10])
        self.assertNotIn("motion_target", aligned[10])
        self.assertNotIn("motion_target", aligned[0])

    def test_straight_solid_jump_in_both_directions_on_each_axis(self):
        for dx, dz, yaw in ((1, 0, -90), (-1, 0, 90), (0, 1, 0), (0, -1, 180)):
            with self.subTest(heading=(dx, dz)):
                path = line(dx, dz)
                labels = mirror_obstacles([site(dx, dz, None)], 20)
                trip = path + path[-2::-1]
                targets, jump_at = motion_targets(trip, labels)
                self.assertEqual(targets, tuple(trip))
                self.assertIn(10, jump_at)
                self.assertIn(30, jump_at)
                follower = RouteFollower(trip, CaptureConfig("."), labels)
                jumps = []
                for i, (x, y, z) in enumerate(trip):
                    view = yaw if i < 20 else yaw + 180
                    action = follower.update(Pose(x, y, z, view, 0), i).action
                    self.assertAlmostEqual(action["camera"][1], 0)
                    if action.get("jump"):
                        jumps.append(i)
                # The voxel center is at +.5 on each world axis, so the
                # integer samples 1.5 blocks upstream differ by direction.
                self.assertEqual(jumps, [9, 28] if dx + dz > 0 else [8, 29])
                for i, label in zip(jumps, labels):
                    self.assertEqual(relative(label, trip[i])[0], -1.5)

    def test_legacy_solid_jump_keeps_recorded_half_cell_targets(self):
        cfg = CaptureConfig(".", jump_path_version=1)
        follower = RouteFollower(line(1, 0), cfg, [site(1, 0, None)])
        self.assertEqual(follower.path_world[10], (-5., 5., 4.5))
        self.assertEqual(CaptureConfig(".").to_dict()["jump_path_version"], 2)
        for version in [0, 3, True, "2"]:
            with self.assertRaisesRegex(ValueError, "jump_path_version"):
                CaptureConfig(".", jump_path_version=version)

    def test_wrong_lane_is_never_accepted_for_expert(self):
        route = dict(obstacles=[site(1, 0, "left")])
        poses = [(-4.5 + i/5, 5, 5.5) for i in range(-10, 11)]
        actions = [0] * (len(poses)-1)
        for expert, hinted, ok in [(True, False, False), (False, False, True), (False, True, False)]:
            result, = check_crossings(route, poses, actions, hinted=hinted, expert=expert)
            self.assertEqual(result["actual_side"], "right")
            self.assertEqual(result["passed"], ok)

    def test_teleport_off_road_and_running_into_post_do_not_count(self):
        route = dict(obstacles=[site(1, 0, "right")])
        for z, step in [(5.5, 10), (6.5, 1), (4.5, 1)]:
            poses = [(-4.5 + i/5, 5, z) for i in range(-10, 11, step)]
            result, = check_crossings(route, poses, [0]*(len(poses)-1), hinted=False)
            self.assertFalse(result["crossed"])


class GapTests(TestCase):
    # Foot heights at the 12 transitions of a level-ground Java 1.16.5 jump.
    heights = (0, .42, .7532, 1.00134, 1.16611, 1.24919, 1.2522, 1.17676,
               1.02442, .79674, .4952, .1213, 0)
    walk_offsets = (0, .216, .353, .498, .649, .807, .969, 1.137, 1.309, 1.485,
                    1.665, 1.849, 2.035)

    def gap(self, template="lava_trench", dx=0, dz=1):
        return dict(site(dx, dz, None), template_id=template, axis="x" if dx else "z")

    def flight(self, ob, start, *, walk=False):
        dx, dz = ob["direction"]
        # Measured horizontal displacement from a walk jump and a sprint jump.
        offsets = (self.walk_offsets if walk else
                   (0, .481, .769, 1.056, 1.343, 1.630, 1.916, 2.202, 2.488,
                    2.774, 3.059, 3.344, 3.629))
        return [(-4.5+dx*(start+t), 5+h, 4.5+dz*(start+t))
                for t, h in zip(offsets, self.heights)]

    def check(self, ob, poses, passed, key=0):
        jumps = [int(tick == key) for tick in range(len(poses)-1)]
        for hint in (True, False):
            for expert in (True, False):
                result, = check_crossings(dict(obstacles=[ob]), poses, jumps,
                                          hinted=hint, expert=expert)
                self.assertEqual(result["crossed"], passed)
                self.assertEqual(result["passed"], passed)

    def test_pit_has_different_near_lips_in_each_direction(self):
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            pit = self.gap("road_pit", dx, dz)
            near = -.5 if dx+dz == 1 else -1.5
            self.assertEqual(gap_edges(pit), (near, near+2))
            self.check(pit, self.flight(pit, near-.04, walk=True), True)
            self.check(pit, self.flight(pit, near-.42, walk=True), False)
            lava = self.gap("lava_trench", dx, dz)
            self.assertEqual(gap_edges(lava), (-1.5, 1.5))
            self.check(lava, self.flight(lava, -1.96), True)
            self.check(lava, self.flight(lava, -1.54, walk=True), False)

    def test_must_jump_and_land_on_road(self):
        ob = self.gap()
        poses = self.flight(ob, -1.85)
        self.check(ob, poses, True)
        self.check(ob, poses, False, key=None)
        self.check(ob, poses, False, key=4)
        self.check(ob, poses[:-1], False)
        self.check(ob, [(x, 5, z) for x, y, z in poses], False)
        self.check(ob, [(x+1.3, y, z) for x, y, z in poses], False)
        self.check(ob, poses[:4]+poses[8:], False)
        # Even with continuous coordinates, falling into a trench and
        # clambering back onto the road cannot count as a successful jump.
        failed = self.flight(ob, -1.54, walk=True)
        end = failed[-1][2]
        failed.extend([(-4.5, y, end+.17*i) for i, y in enumerate(
            (4.7, 4.3, 4.0, 4.3, 4.7, 5., 5., 5., 5., 5.))])
        self.check(ob, failed, False)

    def test_controller_completes_both_legs_and_preserves_indices(self):
        self._check_controller(legacy=True)

    def test_one_row_gaps_walk_jump_in_all_headings_without_sprint(self):
        self._check_controller(legacy=False)

    def _check_controller(self, *, legacy):
        for name in ("road_pit", "lava_trench"):
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                path = line(dx, dz)
                ob = self.gap(name, dx, dz)
                if not legacy:
                    ob.update(template_fields(ob["center"], ob["axis"], "jump", name))
                    self.assertEqual(gap_edges(ob), (-.5, .5))
                    flight = self.flight(ob, -.95, walk=True)
                    self.check(ob, flight, True)
                    self.check(ob, flight, False, key=None)
                    self.check(ob, flight[:-1], False)
                obs = mirror_obstacles([ob], 20)
                route = dict(obstacles=obs, turnaround_index=20)
                path += path[-2::-1]
                follower = RouteFollower(path, CaptureConfig(map_dir="."), obs)
                self.assertEqual(follower.path_world, follower.reference_path)
                poses = [tuple(path[0])]
                jumps = []
                yaw = follower.initial_yaw
                turn = None
                air = 0
                for tick in range(300):
                    x, y, z = poses[-1]
                    step = follower.update(Pose(x, y, z, yaw, 0.), tick)
                    if step.done:
                        break
                    if step.route_index == 20 and turn is None:
                        turn = tick
                    action = step.action
                    yaw += action["camera"][1]
                    jump = action.get("jump", 0)
                    jumps.append(jump)
                    if not legacy:
                        self.assertNotIn("sprint", action)
                    if jump:
                        self.assertEqual(bool(action.get("sprint")), legacy)
                        self.assertTrue(action["forward"])
                        self.assertFalse(air)
                        event = obs[turn is not None]
                        approach = gap_edges(event)[0] - relative(event, poses[-1])[0]
                        self.assertTrue(0 < approach <= .45)
                    distance = .281 if action.get("sprint") else .216
                    if jump or air:
                        self.assertTrue(action["forward"])
                        if legacy:
                            distance = .481 if jump else .286
                        else:
                            distance = self.walk_offsets[air+1] - self.walk_offsets[air]
                        air = (air+1) % 12
                    distance *= action["forward"] * (1 if turn is None else -1)
                    poses.append((x+distance*dx, 5+self.heights[air], z+distance*dz))
                self.assertTrue(follower.done)
                self.assertEqual(sum(jumps), 2)
                self.assertIsNotNone(turn)
                for hint in (True, False):
                    result = check_crossings(route, poses, jumps, hinted=hint, turnaround=turn)
                    self.assertEqual([r["passed"] for r in result], [True, True])
                    missed = check_crossings(route, poses[:turn+1], jumps[:turn],
                                             hinted=hint, turnaround=turn)
                    self.assertEqual([r["passed"] for r in missed], [True, False])
