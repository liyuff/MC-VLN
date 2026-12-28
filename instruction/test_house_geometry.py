"""Only order single houses whose position on the current approach is known."""
import unittest

from .events import build_scene_context
from .house_ordinals import count_houses, ordinal


class HouseGeometryTest(unittest.TestCase):
    def hits(self, path, houses, frontage=None, radius=6):
        return list(count_houses(path, houses, frontage or {}, radius))

    def test_separate_sides_and_reversal(self):
        path = [(x, 0) for x in range(11)]
        houses = {"b": ((7, 3), None), "a": ((2, 3), None), "c": ((4, -3), None),
                  "far": ((6, 7), None), "start": ((0, 3), None)}
        hits = {b: ref for _, b, ref, _ in self.hits(path, houses)}
        self.assertEqual(hits, {"a": "the first house on your right", "b": "the second house on your right",
                                "c": "the first house on your left"})
        reverse = {b: ref for _, b, ref, _ in self.hits(path[::-1], houses)}
        self.assertEqual(reverse["a"], "the second house on your left")
        self.assertEqual(reverse["b"], "the first house on your left")

    def test_turn_and_uturn_reset(self):
        path = [(x, 0) for x in range(9)] + [(8, z) for z in range(1, 10)]
        hits = self.hits(path, {"a": ((1, 2), None), "b": ((6, 8), None)})
        self.assertEqual([(m["house_ordinal"], m["count_from_index"]) for *_, m in hits], [(1, 0), (1, 8)])
        axis = path[:9]
        hits = self.hits(axis + axis[-2::-1], {"a": ((2, 2), None)})
        self.assertEqual([ref for _, _, ref, _ in hits], ["the first house on your right",
                                                           "the first house on your left"])

    def test_stationary_samples_do_not_start_a_new_run(self):
        path = [(i, 0) for i in (0, 0, 1, 2, 2, 2, 3, 4, 5)]
        hits = self.hits(path, {"a": ((2, 2), None), "b": ((4, 2), None)})
        self.assertEqual([i for i, *_ in hits], [3, 7])
        self.assertEqual(hits[-1][-1]["counted_house_ids"], ["a", "b"])
        self.assertEqual(hits[-1][-1]["count_from_index"], 0)
        self.assertEqual(self.hits([(0, 0)] * 4, {"a": ((1, 1), None)}), [])

    def test_all_diagonals_use_true_perpendicular_distance(self):
        for dx, dz in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            with self.subTest(dx=dx, dz=dz):
                def point(step, right=0):
                    return 10 + dx * step - dz * right, -20 + dz * step + dx * right

                path = [point(i) for i in range(12)]
                houses = {"b": (point(7, 2), None), "a": (point(2, 1), None),
                          "far": (point(4, 3), None), "c": (point(2, -2), None)}
                hits = self.hits(path, houses, radius=3)
                self.assertEqual({h[1]: (h[0], h[2]) for h in hits},
                                 {"a": (2, "the first house on your right"),
                                  "b": (7, "the second house on your right"),
                                  "c": (2, "the first house on your left")})

    def test_overlapping_prefix_blocks_one_side_only(self):
        path = [(i, i) for i in range(16)]
        houses = {"first": ((0, 2), None), "a": ((3, 7), (2, 6, 4, 8)),
                  "b": ((2, 10), (1, 9, 3, 11)), "later": ((9, 13), None),
                  "opposite": ((11, 5), None), "straddles": ((5, 4), (3, 3, 7, 5))}
        for order in (houses, dict(reversed(list(houses.items())))):
            self.assertEqual({h[1] for h in self.hits(path, order)}, {"first", "opposite"})

    def test_frontage_on_this_diagonal_and_fallback_on_other_street(self):
        path = [(i, i) for i in range(10)]
        house = {"h": ((3, 7), (2, 6, 4, 8))}
        on = self.hits(path, house, {"h": (4, 4)})[0]
        self.assertEqual(on[:3], (4, "h", "the first house on your right"))
        self.assertEqual(on[-1]["house_reference"], "frontage")
        off = self.hits(path, house, {"h": (3, 5)})[0]
        self.assertEqual((off[0], off[-1]["house_reference"]), (5, "center"))

    def test_grid_matches_full_scan_for_projected_footprints(self):
        # The diagonal run starts at x=6. Its 6-block bounding margin misses
        # the first footprint, but the two independent projections admit it.
        scene = build_scene_context(dict(buildings=[
            dict(id="z", footprint_xz=[-3, 1, -1, 39]),
            dict(id="a", center=[12, 8]),
            dict(id="far", center=[100, 99]),
        ]))
        path = [(x, x) for x in range(6, 20)]
        expected = self.hits(path, scene.spatial)
        self.assertEqual([bid for _, bid, *_ in expected], ["z", "a"])
        self.assertEqual(list(count_houses(path, scene.spatial, {}, 6, scene=scene)), expected)

    def test_explicit_landmark_outside_the_footprint(self):
        scene = build_scene_context(dict(buildings=[
            dict(id="x", center=[5, 3], footprint_xz=[90, 2, 94, 6]),
        ]))
        path = [(x, 0) for x in range(10)]
        expected = self.hits(path, scene.spatial)
        self.assertEqual(len(expected), 1)
        self.assertEqual(list(count_houses(path, scene.spatial, {}, 6, scene=scene)), expected)

    def test_sparse_or_tied_locations_cannot_support_later_ranks(self):
        houses = {"a": ((2, 3), None), "b": ((6, 3), None)}
        self.assertFalse(self.hits([(0, 0), (6, 0)], houses))
        houses["tie"] = ((2, 4), None)
        self.assertFalse(self.hits([(i, 0) for i in range(8)], houses))

    def test_long_ordinals(self):
        self.assertEqual(list(map(ordinal, (3, 11, 12, 13, 21, 111, 122))),
                         ["third", "eleventh", "twelfth", "13th", "21st", "111th", "122nd"])
