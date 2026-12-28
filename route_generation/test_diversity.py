"""Preferences consume spare attempts only. Matched ordinal contrasts stay together."""
from collections import Counter
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from .diversity import diversify


def line(slot, start, end, z=0):
    step = 1 if end > start else -1
    return dict(route_id=f"route_{slot:06d}", path_world=[[x, 5, z] for x in range(start, end+step, step)])


class DiversityTests(TestCase):
    def test_reverse_counts_only_as_shared_road_and_is_kept_if_needed(self):
        straight = line(1, 0, 6)
        other = line(2, 6, 0)
        draw = Mock(return_value=(None, Counter(no_feasible_anchor_path=10)))
        routes = [straight, other]
        result = diversify(routes, [10, 10], None, draw)
        self.assertEqual(result["before"]["max_directed_overlap"], 0)
        self.assertEqual(result["road_overlap"]["after"]["pairs_ge_80pct"], 1)
        self.assertIs(routes[1], other)
        draw.assert_called_once()
        draw.reset_mock()
        result = diversify([straight, line(2, 10, 6)], [10, 10], None, draw)
        self.assertEqual(result["road_overlap"]["before"]["maximum"], 0)
        draw.assert_not_called()

    def test_reverse_subpath_replacement_continues_with_only_unused_attempts(self):
        routes = [line(1, 0, 10), line(2, 10, 0)]
        alternatives = iter([line(2, 11, 1), line(2, 4, 12, z=1)])
        limits = []

        def draw(slot, budget, improves):
            limits.append(budget)
            candidate = next(alternatives)
            self.assertTrue(improves(candidate))
            return candidate, Counter(rejected=1)

        report = diversify(routes, [4, 4], None, draw)
        self.assertEqual(limits, [4, 2])
        self.assertEqual(report["attempts"], 4)
        self.assertEqual(report["replaced"], ["route_000002"])
        self.assertEqual(report["road_overlap"]["before"]["maximum"], 1)
        self.assertEqual(report["road_overlap"]["after"]["maximum"], 0)

    def test_undirected_multiplicity_and_diagonal_edges(self):
        from .overlap import coverage, road_edges
        first = road_edges([[0, 0], [1, 1], [0, 0], [1, 1]])
        second = road_edges([[1, 1], [0, 0], [1, 0], [2, 0]])
        self.assertAlmostEqual(coverage(first, second), 1/3)

    def test_unavailable_improvement_keeps_original_and_respects_remaining_budget(self):
        routes = [line(1, 0, 10), line(2, 0, 9)]
        original = list(routes)
        draw = Mock(return_value=(None, Counter(no_feasible_anchor_path=3)))
        result = diversify(routes, [10, 3], None, draw)
        self.assertEqual(draw.call_args.args[:2], (1, 3))
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["kept"], ["route_000002"])
        self.assertEqual(routes, original)
        draw.reset_mock()
        exhausted = diversify(routes, [10, 0], None, draw)
        self.assertEqual(exhausted["kept"], ["route_000002"])
        draw.assert_not_called()

    def test_better_path_changes_only_requested_slot(self):
        routes = [line(1, 0, 10), line(2, 0, 9)]
        first = routes[0]
        alternative = line(2, 5, 15, z=3)

        def draw(slot, budget, improves):
            self.assertEqual(slot, 1)
            self.assertFalse(improves(first))
            self.assertTrue(improves(alternative))
            return alternative, Counter()

        report = diversify(routes, [10, 10], None, draw)
        self.assertIs(routes[0], first)
        self.assertIs(routes[1], alternative)
        self.assertEqual(report["replaced"], ["route_000002"])
        self.assertEqual(report["before"]["mean_directed_overlap"], 1)
        self.assertEqual(report["after"], dict(starts=2, goals=2, pairs=1,
                                                mean_directed_overlap=0, max_directed_overlap=0))

    def test_different_counts_at_same_building_protect_matching_suffix(self):
        def count(points, scene, radius):
            rank = 4 if points[0][0] == 0 else 2
            yield len(points)-2, "mill", None, dict(building_ordinal=rank)

        routes = [line(1, 0, 15), line(2, 4, 15)]
        draw = Mock()
        with patch("route_generation.diversity.count_templates", side_effect=count):
            report = diversify(routes, [10, 10], SimpleNamespace(ordinal_mode="on"), draw)
        draw.assert_not_called()
        self.assertEqual(report["protected"], [r["route_id"] for r in routes])
