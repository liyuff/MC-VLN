"""The optional environment profile must preserve old maps and explicit quotas."""
import json
import random
import unittest

from generation.sampler import sample
from generation.spec import WorldSpec
from utils.config import DEFAULT_OUTPUT


class ReuseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = json.loads((DEFAULT_OUTPUT / "worldgen_templates.json").read_bytes())

    def draw(self, **options):
        spec = WorldSpec(seed=620100, style="plains", **options)
        _, _, picks = sample(spec, self.library, random.Random(spec.seed))
        return [p.record for p in picks if not p.prop]

    def test_validation(self):
        for bad in (-1, 1.1, float("nan"), True, "0.5"):
            with self.assertRaisesRegex(ValueError, "template_reuse"):
                WorldSpec(template_reuse=bad)
        for theme in ("frontier_abandoned", "landmark_expedition", "auto"):
            with self.assertRaisesRegex(ValueError, "template_reuse"):
                WorldSpec(template_reuse=0.3, theme=theme)
        with self.assertRaisesRegex(ValueError, "mixed_style"):
            WorldSpec(template_reuse=0.3, theme="mixed_style")

    def test_reproducible_opt_in_and_repetitions(self):
        self.assertEqual(self.draw(), self.draw(template_reuse=None))
        for size, ratio, expected in ((36, 0, 36), (50, 0.15, 42), (60, 0.3, 42)):
            opts = dict(building_count=size, template_reuse=ratio)
            rows = self.draw(**opts)
            self.assertEqual(rows, self.draw(**opts))
            self.assertEqual({b["style"] for b in rows}, {"plains"})
            self.assertEqual(len(rows), size)
            self.assertEqual(len({r["template_id"] for r in rows}), expected)
            self.assertEqual(len({r["navigation_ref"] for r in rows}), expected)

    def test_quota_overrides_high_reuse(self):
        for raw in (False, True):
            rows = self.draw(building_count=10, template_reuse=1,
                             quota={"house": 3}, all_templates=raw)
            self.assertEqual(len(rows), 10)
            self.assertGreaterEqual(sum("house" in r["keywords"] for r in rows), 3)
            if raw:
                # Only the full library includes a plains town center.
                self.assertTrue(any(r["subcategory"] == "town_center" for r in rows))
            else:
                self.assertTrue(all("navigation_ref" in r for r in rows))
