"""Regression checks for the local footprint index."""

import random
import unittest

from .navigation import NavigationGeometry


def geometry(buildings=()):
    return NavigationGeometry(dict(
        world=dict(feet_y=5, bounds=dict(min=[-32, 0, -48], size=[96, 16, 80])),
        road_network={}, buildings=buildings))


class FootprintTests(unittest.TestCase):
    def test_outdoors_matches_linear_scan(self):
        rng = random.Random(620100)
        buildings = []
        for _ in range(50):
            x, z = rng.randrange(-40, 64), rng.randrange(-56, 32)
            buildings.append(dict(footprint_xz=dict(
                min=[x, z], max=[x + rng.randrange(21), z + rng.randrange(21)])))
        geo = geometry(buildings)
        geo.footprints.append((15.5, 14.5, 32, 16))
        points = [(x, z) for x in range(-1, 97) for z in range(-1, 81)]
        points.extend((rng.uniform(-1, 96), rng.uniform(-1, 80)) for _ in range(500))
        points.extend([(15.5, 14.5), (32.0, 16.0), (32.001, 16), (16, 16.001)])
        for x, z in points:
            expected = geo.in_bounds((x, z)) and not any(
                a <= x <= b and c <= z <= d for a, c, b, d in geo.footprints)
            self.assertEqual(geo._outdoors((x, z)), expected, (x, z))

    def test_edits_after_lookup_invalidate_buckets(self):
        geo = geometry()
        rects = geo.footprints
        self.assertIsInstance(rects, list)
        a, b, c = [(x, 1, x, 1) for x in (0, 16, 32)]

        def check(*blocked):
            self.assertEqual([x for x in (0, 16, 32) if not geo.is_clear((x, 1))], list(blocked))

        check()
        rects.append(a)
        check(0)
        rects.extend([b])
        check(0, 16)
        rects.insert(1, c)
        check(0, 16, 32)
        rects[0] = b
        check(16, 32)
        rects[1:] = [a]
        check(0, 16)
        del rects[0]
        check(0)
        rects += [b, c]
        check(0, 16, 32)
        rects.remove(b)
        check(0, 32)
        self.assertEqual(rects.pop(), c)
        check(0)
        rects.clear()
        check()
        rects.append(a)
        check(0)
        rects *= 0
        check()
