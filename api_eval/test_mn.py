"""Physical distances and decision boundaries of the daily rollout guard."""

import unittest

from .mn import MnStop, progress_reference


class ProgressTests(unittest.TestCase):
    def detour(self):
        # A road initially moving away from its goal, beyond the 20 block margin.
        path = [(x, 5, 0) for x in range(41)] + [(40, 5, 5), (0, 5, 5)]
        guard = MnStop(path[-1], reference=path)
        for point in path[:31]:
            guard.observe(point)
        self.assertFalse(guard.check())
        return guard

    def test_forward_in_small_increments_is_not_a_stall(self):
        guard = self.detour()
        for i in range(1, 41):
            guard.observe((30 + i * .2, 5, 0))
            self.assertFalse(guard.check(), i)
        self.assertEqual(guard.progress, 38)

    def test_jitter_and_walking_back_cannot_earn_the_same_progress(self):
        for offsets in ((.02, .04, .08), (-.2, -.1, 0), (-1., 0., -1.)):
            with self.subTest(offsets=offsets):
                guard = self.detour()
                stops = []
                for offset in offsets:
                    guard.observe((30 + offset, 5, 0))
                    stops.append(guard.check())
                self.assertEqual(stops, [False, False, True])

    def test_moving_sideways_or_jumping_in_place_is_not_progress(self):
        guard = self.detour()
        for i, (y, z) in enumerate(((5., .3), (5.5, .7), (5., 1.2))):
            guard.observe((30, y, z))
            self.assertEqual(guard.check(), i == 2)

    def test_passing_a_new_point_then_leaving_road_still_counts(self):
        guard = self.detour()
        guard.observe((31, 5, 0))
        for i in range(3):
            guard.observe((31, 5, -4))
            self.assertEqual(guard.check(), i == 2)

    def test_bypass_reference_is_local_and_symmetric_on_return(self):
        path = [(0, 5, z) for z in range(21)] + [(0, 5, z) for z in reversed(range(20))]
        route = dict(path_world=path, turnaround_index=20, obstacles=[
            dict(kind="bypass", path_index=10, direction=[0, 1]),
            dict(kind="bypass", path_index=30, direction=[0, -1])])
        ref = progress_reference(route)
        self.assertEqual(ref, ref[::-1])
        self.assertEqual(ref[:5], path[:5])
        self.assertEqual(ref[16:25], path[16:25])
        self.assertEqual(ref[10], (.5, 5, 10))
        self.assertEqual(path[10], (0, 5, 10))

    def test_initial_pose_and_duplicate_points_do_not_create_motion(self):
        path = [(0, 5, 0), (0, 5, 0), (1, 5, 0)]
        guard = MnStop(path[-1], reference=path)
        for _ in range(4):
            guard.observe(path[0])
            self.assertFalse(guard.check())
        self.assertEqual(guard.progress, 0)
