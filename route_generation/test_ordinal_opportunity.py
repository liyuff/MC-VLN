"""The map-level bound must err on the side of continuing the route search."""
from types import SimpleNamespace
import unittest

from .ordinals import ordinal_opportunity


class OrdinalOpportunityTests(unittest.TestCase):
    def setUp(self):
        self.origin = (-10, 5, 9)
        self.a = [(x, 0) for x in range(11)]
        self.b = [(x, 0) for x in range(10, 21)]
        self.road = SimpleNamespace(adj={"start": [("middle", None, self.a)],
                                         "middle": [("end", None, self.b)]})
        self.scene = SimpleNamespace(ordinal_count=None, ordinal_template="mill", frontages={},
                                     ordinal_candidates={"a": ((-3, 12), None), "b": ((6, 12), None)},
                                     buildings={k: dict(template_id="mill") for k in "ab"})
        self.views = SimpleNamespace(step=1, visible_span=lambda *args: [1, 4])

    def possible(self):
        return ordinal_opportunity(self.road, self.origin, self.scene, self.views)

    def test_union_keeps_straight_runs_across_edges_and_respects_visibility(self):
        seen = []
        def visible(key, path, start, end):
            seen.append((key, path[start], path[end]))
            return [1, 4] if key == "a" else None
        self.assertTrue(self.possible())
        self.views.visible_span = visible
        self.assertFalse(self.possible())
        self.assertCountEqual(seen, [("a", (-10, 5, 9), (-3, 5, 9)), ("b", (-10, 5, 9), (6, 5, 9))])
        self.views.step = 2
        self.assertTrue(self.possible())

    def test_reverse_only_visibility_and_requested_count(self):
        self.views.visible_span = lambda _, path, *_args: [0, 4] if path[0][0] > 0 else None
        self.assertFalse(self.possible())
        self.road.adj["end"] = [("start", None, list(reversed(self.a + self.b[1:])))]
        self.assertTrue(self.possible())
        self.scene.ordinal_count = 3
        self.assertFalse(self.possible())

    def test_no_count_across_a_gap_a_turn_or_opposite_sides(self):
        self.road.adj["middle"][0] = ("end", None, self.b[1:])
        self.assertFalse(self.possible())
        self.road.adj["middle"][0] = ("end", None, self.b)
        self.scene.ordinal_candidates["b"] = ((6, 6), None)
        self.assertFalse(self.possible())
        self.road.adj["middle"][0] = ("end", None, [(10, z) for z in range(10)])
        self.scene.ordinal_candidates["b"] = ((3, 16), None)
        self.assertFalse(self.possible())

    def test_exact_diagonal_frontage_and_sparse_edge_fallback(self):
        self.road.adj = {"start": [("end", None, [(x, x) for x in range(21)])]}
        self.scene.ordinal_candidates = {"a": ((-5, 18), None), "b": ((2, 25), None)}
        self.assertTrue(self.possible())
        self.views.visible_span = lambda *_args: None
        self.assertFalse(self.possible())
        self.road.adj["other"] = [("sparse", None, [(1, 0), (3, 0)])]
        self.assertTrue(self.possible())
