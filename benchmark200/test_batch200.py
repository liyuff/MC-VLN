"""Regression tests for the fixed protocol. All event data here are synthetic."""

import json
import unittest
from collections import Counter
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark200 import inspect200, plan200, produce200, report200


class PlanTests(unittest.TestCase):
    def test_fixed_quotas_and_combinations(self):
        tasks = plan200.create()
        self.assertEqual(tasks, plan200.create())
        quotas = {
            "E": (10, 6, 5, 6, 5, 6, 26),
            "M": (10, 5, 6, 5, 5, 5, 5, 27),
            "H": (10, 5, 5, 5, 6, 5, 5, 15, 12),
        }
        ids = [
            f"{tier}{slot:02}-{i:02}"
            for tier, counts in quotas.items()
            for slot, count in enumerate(counts, 1)
            for i in range(1, count + 1)
        ]
        self.assertEqual([t["id"] for t in tasks], ids)
        self.assertEqual([t["number"] for t in tasks], list(range(1, 201)))
        for level, count, returning in (("Easy", 16, 0), ("Mid", 17, 19), ("Hard", 17, 25)):
            group = [t for t in tasks if t["level"] == level]
            self.assertEqual(
                Counter(t["style"] for t in group),
                dict.fromkeys(("plains", "desert", "taiga", "snowy"), count),
            )
            self.assertEqual(sum("F" in t["skills"] for t in group), returning)
        expected = {
            "".join(c) for n in (2, 3, 4, 5) for c in combinations("ABCDE" if n == 2 else "ABCDEF", n)
        }
        self.assertEqual({t["skills"] for t in tasks if len(t["skills"]) > 1}, expected)

    def test_generator_and_inspector_enforce_the_same_strengths(self):
        for task in plan200.create():
            with self.subTest(task=task["id"]):
                tier = {"Easy": 1, "Mid": 2, "Hard": 3}[task["level"]]
                skills, medium = task["skills"], task["medium"]
                if len(skills) > 1:
                    self.assertEqual(len(medium), tier - 1)
                    self.assertEqual("F" in medium, "F" in skills)
                    self.assertLessEqual(set(medium), set(skills) & set("ABCF"))
                    expected = {s: 1 + int(s in medium) for s in skills}
                else:
                    self.assertEqual(medium, "")
                    expected = {s: tier for s in skills}
                self.assertEqual(inspect200._targets(task), expected)
                plan, strengths = produce200._settings(task, 123)
                self.assertEqual(strengths, tuple(expected.get(s, 0) for s in "ABCDE"))
                a, b, c, d, e = strengths
                route, label = plan["route"], plan["instruction"]
                self.assertEqual((route["num_routes"], label["num_variants"]), (1, 1))
                self.assertEqual(label["return_to_start"], "F" in skills)
                self.assertEqual(label["min_road_relation_decisions"], a)
                if b:
                    self.assertEqual(plan["world"]["ordinal_count"], b + 1)
                self.assertEqual((route["min_obstacles"], route["max_obstacles"]), (c, c))
                self.assertEqual(route.get("min_dynamic_obstacles", 0), d)
                self.assertEqual(route.get("min_interactions", 0), e)
                self.assertEqual(route.get("max_interactions", 0), e)
                if "F" in skills:
                    self.assertEqual(plan["levels"]["route"], ("easy", "medium", "hard")[expected["F"] - 1])

    def test_invalid_skill_combinations(self):
        for slot, skills, medium in (
            ("E02", "B", ""),
            ("E07", "AA", ""),
            ("M08", "ABF", "A"),
            ("H08", "ACDE", "AD"),
            ("H09", "ABCDE", "A"),
        ):
            with self.subTest(slot=slot):
                task = dict(slot=slot, skills=skills, medium=medium, style="plains")
                with self.assertRaises(ValueError):
                    inspect200._targets(task)
                with self.assertRaises(ValueError):
                    produce200._settings(task, 123)


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="test_batch200_")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.tasks = plan200.create()

    def record(self, task, attempt, status, candidate=True, **fields):
        folder = self.base / task["id"] / f"a{attempt:03}"
        folder.mkdir(parents=True)
        row = dict(
            task=task,
            attempt=attempt,
            status=status,
            candidate=candidate,
            seed=task["number"] * 100 + attempt,
            stage="test",
        )
        if status == "pass":
            source, capture = folder / "source", folder / "capture"
            batch = source / "routes" / "batch_000001"
            batch.mkdir(parents=True)
            (batch / ".complete").touch()
            capture.mkdir()
            (capture / "index.jsonl").touch()
            row.update(
                map=str(source),
                capture=str(capture),
                replay=dict(frames=2),
                map_check=dict(fingerprint=task["id"], text="Turn left.", steps=80, turns=1),
            )
        row.update(fields)
        report200.save(folder / "result.json", row)
        return row

    def test_first_candidate_denominator_ignores_replacements_and_unknowns(self):
        a, b, c, d, e, f = self.tasks[:6]
        self.record(a, 1, "no_route", False)
        self.record(a, 2, "pass")
        self.record(b, 1, "rejected")
        self.record(b, 2, "pass")
        self.record(c, 1, "unverified")
        self.record(c, 2, "pass")
        self.record(d, 1, "unverified", False)
        self.record(e, 1, "pass")
        # f has never been attempted. Neither d nor f has a candidate.
        doc = report200.summary(self.base, [a, b, c, d, e, f])
        totals = doc["totals"]
        expected = dict(
            planned=6,
            world_attempts=8,
            candidates=6,
            first_world_pass=1,
            first_candidate_pass=2,
            first_candidate_rejected=1,
            first_candidate_evaluable=3,
            first_candidate_unknown=3,
            slots_without_candidate=2,
            first_candidate_rate=2 / 3,
            first_candidate_over_planned=2 / 6,
            all_inconclusive=2,
            replacement_pass=2,
            accepted=4,
            unresolved=2,
        )
        self.assertEqual({key: totals[key] for key in expected}, expected)
        self.assertEqual(doc["unfilled"], [d["id"], f["id"]])
        paper = (self.base / "paper_results.md").read_text(encoding="utf8")
        self.assertIn("2/3 (66.67%)", paper)
        self.assertIn("2/6 (33.33%)", paper)
        rows = (self.base / "accepted.jsonl").read_text(encoding="utf8").splitlines()
        self.assertEqual([json.loads(line)["attempt"] for line in rows], [2, 2, 2, 1])

    def test_complete_development_sample_is_not_a_paper_result(self):
        self.record(self.tasks[0], 1, "pass")
        doc = report200.summary(self.base, self.tasks[:1])
        self.assertTrue(doc["complete"])
        self.assertFalse(doc["official_plan"])
        paper = (self.base / "paper_results.md").read_text(encoding="utf8")
        self.assertIn("禁止计入论文", paper)
        self.assertNotIn("论文结果段落", paper)

    def test_incomplete_official_plan_has_no_estimate_or_paper_section(self):
        doc = report200.summary(self.base, self.tasks)
        self.assertTrue(doc["official_plan"])
        self.assertFalse(doc["complete"])
        self.assertIsNone(doc["totals"]["first_candidate_rate"])
        self.assertEqual(doc["totals"]["first_candidate_unknown"], 200)
        paper = (self.base / "paper_results.md").read_text(encoding="utf8")
        self.assertIn("无可判定数据", paper)
        self.assertNotIn("论文结果段落", paper)

    def test_gap_duplicate_attempt_and_events_after_pass_are_invalid(self):
        gap, duplicate, finished, invalid = self.tasks[:4]
        self.record(gap, 2, "rejected")
        self.record(duplicate, 1, "rejected")
        self.record(duplicate, 2, "rejected")
        second = self.base / duplicate["id"] / "a002" / "result.json"
        report200.save(second, dict(report200.read(second), attempt=1))
        self.record(finished, 1, "pass")
        self.record(finished, 2, "pass")
        self.record(invalid, 1, "rejected", False)
        for task in (gap, duplicate, finished, invalid):
            with self.subTest(task=task["id"]), self.assertRaises(ValueError):
                list(report200.events(self.base, task))

    def test_duplicate_slots_seeds_and_routes_cannot_fill_quota(self):
        a, b, c = self.tasks[:3]
        first = self.record(a, 1, "pass")
        self.record(b, 1, "pass", seed=first["seed"])
        self.record(c, 1, "pass", map_check=first["map_check"])
        for other in (a, b, c):
            with self.subTest(other=other["id"]), self.assertRaises(ValueError):
                report200.summary(self.base, [a, other])

    def test_persisted_plan_must_match_requested_plan(self):
        report200.save(self.base / "plan.json", self.tasks[:1])
        with self.assertRaises(ValueError):
            report200.summary(self.base, self.tasks)


if __name__ == "__main__":
    unittest.main()
