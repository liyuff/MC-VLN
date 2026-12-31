"""Reviewed attributes, seeded ordinal selection and physical row checks."""
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest

from catalog import reviewed_records
from generation import WorldSpec, generate_world, verify_generated_map
from generation.layout import layout
from generation.sampler import sample
from generation.spec import DEFAULT_SELECTION
from utils.config import DEFAULT_OUTPUT


class OrdinalSamplingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = json.loads((DEFAULT_OUTPUT / "worldgen_templates.json").read_bytes())
        cls.review = json.loads(DEFAULT_SELECTION.read_bytes())

    def draw(self, **opts):
        spec = WorldSpec(seed=42, **opts)
        rng = random.Random(spec.seed)
        topology, theme, picks = sample(spec, self.records, rng)
        return spec, topology, picks, rng

    def test_catalog_coverage_and_flags(self):
        reviewed = reviewed_records(self.records, DEFAULT_SELECTION)
        self.assertEqual(len(reviewed), 301)
        self.assertEqual(len(self.review["attributes"]), 301)
        remaining = [r for r in reviewed if not r["navigation"]["ordinary_house"]]
        self.assertEqual(len(remaining), 125)
        self.assertTrue(all(r["navigation_ref"] != "the house" for r in remaining))
        for r in reviewed:
            if r["worldgen_tier"] == "prop":
                self.assertFalse(r["navigation"]["can_be_ordinal"])
                self.assertFalse(r["navigation"]["can_be_destination"])
            self.assertIn("distinctiveness", r["visual"])

    def test_spoken_names_are_specific_and_legacy_ordinal_queries_still_work(self):
        names = self.review["names"]
        for ref in names.values():
            self.assertNotIn(ref.casefold(), {"the house", "the building", "the brick building"})
            self.assertNotIn("colorful", ref.casefold())
        schools = {v for k, v in names.items() if "/kindergarten/" in k}
        self.assertEqual(schools, {"the yellow building with a pink roof and a red flag",
                                   "the yellow building with pink and blue towers"})
        opts = dict(ordinal_mode="on", ordinal_count=4, style="taiga", building_count=24)
        legacy = self.draw(ordinal_template="windmill", **opts)[2]
        current = self.draw(ordinal_template="timber-framed windmill", **opts)[2]
        self.assertEqual(legacy, current)
        self.assertEqual({p.record["navigation_ref"] for p in legacy if p.ordinal},
                         {"the timber-framed windmill"})

    def test_review_does_not_derive_permissions_from_new_name(self):
        tid = next(t for t, name in self.review["names"].items() if name == "the windmill with white sails")
        attrs = self.review["attributes"][tid]
        data = {"keep": [tid], "names": {tid: "the painted mill"}, "attributes": {tid: attrs}}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text(json.dumps(data))
            merged, = reviewed_records(self.records, path)
            self.assertEqual(merged["navigation_ref"], "the painted mill")
            self.assertTrue(merged["navigation"]["can_be_ordinal"])
            data["attributes"][tid] = dict(attrs, navigation=dict(attrs["navigation"], can_be_landmark=False))
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "navigation"):
                reviewed_records(self.records, path)
            data["attributes"] = {}
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "attributes"):
                reviewed_records(self.records, path)

    def test_off_is_default_and_preserves_seeded_draws(self):
        args = dict(building_count=36, style="snowy")
        ordinary = self.draw(**args)[2]
        self.assertEqual(ordinary, self.draw(**args, ordinal_mode="off")[2])
        self.assertTrue(any(p.record["navigation"]["ordinary_house"] for p in ordinary))
        self.assertFalse(any(p.ordinal for p in ordinary))

    def test_counting_draws_remove_houses_including_automatic_props(self):
        for style in ("plains", "desert", "snowy", "taiga"):
            opts = dict(ordinal_mode="on", building_count=36, template_reuse=0, style=style)
            picks = self.draw(**opts)[2]
            self.assertEqual(picks, self.draw(**opts)[2])
            self.assertEqual(sum(not p.prop for p in picks), 36)
            self.assertTrue(all(not p.record["navigation"]["ordinary_house"] for p in picks))
            self.assertTrue(all(p.record["navigation_ref"] != "the house" for p in picks))
            row = [p for p in picks if p.ordinal]
            self.assertEqual(len(row), 4)
            self.assertEqual(len({(p.record["template_id"], p.palette_index) for p in row}), 1)

    def test_named_windmill_quota_uses_one_id_and_one_side(self):
        for topology in ("plaza_grid", "multi_cluster"):
            with self.subTest(topology=topology):
                spec, topo, picks, rng = self.draw(
                    topology=topology, style="plains", ordinal_mode="on", ordinal_count=4,
                    ordinal_template="windmill", building_count=24, quota={"windmill": 4})
                buildings, roads, _ = layout(spec, topo, picks, rng)
                ids = {b["instance_id"] for b in buildings if b.get("ordinal_member")}
                mills = [b for b in buildings if "windmill" in b["keywords"]]
                self.assertTrue(ids.issubset({b["instance_id"] for b in mills}))
                self.assertTrue(all(b["building_ref"] == self.review["names"][b["template_id"]]
                                    for b in mills))
                self.assertEqual(len(ids), 4)
                self.assertEqual(len({b["template_id"] for b in mills}), 1)
                self.assertEqual(len({b["rotation"] for b in mills if b["instance_id"] in ids}), 1)
                fronts = [s["centerline"][0] for s in roads["segments"] if s.get("target_building_id") in ids]
                self.assertEqual(len(fronts), 4)
                self.assertTrue(any(len({p[axis] for p in fronts}) == 1 for axis in (0, 2)))

    def test_reject_incompatible_settings(self):
        for opts in (dict(ordinal_mode="yes"), dict(ordinal_template="windmill"),
                     dict(ordinal_mode="on", ordinal_count=1),
                     dict(ordinal_mode="on", building_count=3, ordinal_count=4),
                     dict(ordinal_mode="on", all_templates=True),
                     dict(ordinal_mode="on", ordinal_template="the house"),
                     dict(ordinal_mode="on", ordinal_template="windmill", style="snowy")):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.draw(**opts)

    def test_verifier_rejects_a_forged_row(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "map"
            generate_world(WorldSpec(output_dir=root, seed=42, style="plains", building_count=6,
                                     ordinal_mode="on", ordinal_count=4, ordinal_template="windmill"))
            path = root / "manifest.json"
            data = json.loads(path.read_bytes())
            self.assertEqual(data["spec"]["ordinal_count"], 4)
            member = next(b for b in data["buildings"] if b.get("ordinal_member"))
            member["ordinal_member"] = False
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "row size"):
                verify_generated_map(root)
