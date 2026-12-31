"""Review lists, merged architectural styles and reproducible sampling."""

import gzip
import hashlib
import json
import random
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from generation import WorldSpec, generate_world
from generation.cli import add_commands
from generation.sampler import _selected, sample, templates_for_generation
from generation.spec import DEFAULT_SELECTION, STYLES, THEMES, from_args
from utils.cli import CommandParser
from utils.config import DEFAULT_OUTPUT
from utils.nbt import read_root


class ReviewedSamplingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = json.loads((DEFAULT_OUTPUT / "worldgen_templates.json").read_bytes())
        review = json.loads(DEFAULT_SELECTION.read_bytes())
        cls.names = review["names"]
        cls.houses = [next(r["template_id"] for r in cls.records
                           if r["style"] == style and r["worldgen_tier"] == "core_building"
                           and review["attributes"][r["template_id"]]["navigation"]["ordinary_house"])
                      for style in ("plains", "savanna")]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "keep.json"

    def draw(self, seed=42, **kwargs):
        spec = WorldSpec(seed=seed, **kwargs)
        return sample(spec, self.records, random.Random(seed))

    def parse(self, *args):
        parser = CommandParser()
        add_commands(parser.add_subparsers(dest="command"))
        return from_args(parser.parse_args(["generate", *args]))

    def test_merged_styles_preserve_originals_and_normalize_environments(self):
        raw = next(r for r in self.records if r["template_id"] == self.houses[1])
        before = json.dumps(raw, sort_keys=True)
        merged, = templates_for_generation([raw])
        self.assertEqual((merged["source_style"], merged["style"]), ("savanna", "plains"))
        self.assertEqual(merged["suitable_environments"], ["plains"])
        self.assertIn("plains", merged["keywords"])
        self.assertNotIn("savanna", merged["keywords"])
        self.assertEqual(merged["template_id"], raw["template_id"])
        self.assertEqual(merged["structure_path"], raw["structure_path"])
        self.assertEqual(json.dumps(raw, sort_keys=True), before)
        self.assertEqual(list(templates_for_generation([merged])), [merged])

    def test_bundled_structures_match_the_review_and_digests(self):
        meta = json.loads((DEFAULT_OUTPUT / "metadata.json").read_bytes())
        ids = [r["template_id"] for r in self.records]
        self.assertEqual(len(ids), 301)
        self.assertCountEqual(ids, self.names.keys())
        self.assertCountEqual(ids, meta["structure_sha256"].keys())
        self.assertEqual(meta["template_count"], len(ids))
        self.assertEqual(meta["worldgen_template_count"], len(ids))
        paths = [r["structure_path"] for r in self.records]
        self.assertEqual(len(set(paths)), len(ids))
        # The opt-in catalog owns a disjoint subtree. Both catalogs together
        # must still account for every NBT file exactly once.
        overlay = json.loads((DEFAULT_OUTPUT / "expanded_landmarks.json").read_bytes())["entries"]
        added = [entry["record"]["structure_path"] for entry in overlay]
        self.assertEqual(len(added), 12)
        self.assertEqual(len(set(added)), len(added))
        self.assertTrue(set(paths).isdisjoint(added))
        self.assertTrue(set(ids).isdisjoint(e["record"]["template_id"] for e in overlay))
        self.assertCountEqual(paths + added, [p.relative_to(DEFAULT_OUTPUT).as_posix()
                                              for p in DEFAULT_OUTPUT.rglob("*.nbt")])
        for entry in overlay:
            path = DEFAULT_OUTPUT / entry["record"]["structure_path"]
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), entry["structure_sha256"], path)
        for record in self.records:
            path = DEFAULT_OUTPUT / record["structure_path"]
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(digest, meta["structure_sha256"][record["template_id"]], path)

    def test_truncated_structure_is_rejected(self):
        data = (DEFAULT_OUTPUT / self.records[0]["structure_path"]).read_bytes()
        damaged = (data[:-1], gzip.compress(gzip.decompress(data)[:-1]))
        for index, payload in enumerate(damaged):
            with self.subTest(corruption=index), self.assertRaises(ValueError):
                read_root(BytesIO(payload))

    def test_default_review_applies_before_sampling(self):
        self.assertEqual(self.parse().template_selection, DEFAULT_SELECTION)
        self.assertEqual(WorldSpec().template_selection, DEFAULT_SELECTION)
        reviewed = _selected(self.records, DEFAULT_SELECTION)
        self.assertEqual({r["template_id"]: r["navigation_ref"] for r in reviewed}, self.names)
        self.assertFalse(any(t.endswith("/savanna_medium_house_1") for t in self.names))
        for theme in (*THEMES, "auto"):
            for style in STYLES:
                with self.subTest(theme=theme, style=style):
                    picks = self.draw(theme=theme, style=style)[2]
                    self.assertEqual(sum(not p.prop for p in picks), 60)
                    for p in picks:
                        r = p.record
                        self.assertEqual(r["navigation_ref"], self.names[r["template_id"]])
                        self.assertNotEqual(r["style"], "savanna")
        self.assertFalse(any("source_style" in r or "navigation_ref" in r for r in self.records))

    def test_style_alias_for_cli_quota_and_seed(self):
        self.assertEqual(STYLES, ("desert", "plains", "snowy", "taiga"))
        spec = self.parse("--style", "savanna", "--quota", '{"plains": 1, "savanna": 2}')
        self.assertEqual((spec.style, spec.quota), ("plains", {"plains": 3}))
        for theme in THEMES:
            with self.subTest(theme=theme):
                canonical = self.draw(theme=theme, style="plains", quota={"plains": 2})
                self.assertEqual(canonical, self.draw(theme=theme, style="savanna", quota={"savanna": 2}))
        for style in STYLES:
            picks = self.draw(style=style)[2]
            self.assertEqual({p.record["style"] for p in picks}, {style})
            if style == "plains":
                self.assertEqual({p.record["source_style"] for p in picks}, {"plains", "savanna"})
                self.assertTrue(all("plains" in p.record["keywords"] for p in picks))
        for seed in range(8):
            picks = self.draw(seed=seed)[2]
            self.assertEqual(picks, self.draw(seed=seed, style=picks[0].record["style"])[2])

    def test_invalid_selections(self):
        tid = self.houses[0]
        for ids in ([], [tid, tid], ["unknown:template"], [None]):
            self.path.write_text(json.dumps({"keep": ids}))
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.draw(template_selection=self.path)
        for names in (None, {}, {tid: "house"}, {tid: "the house."}, {tid: "the house", "extra": "the x"}):
            self.path.write_text(json.dumps({"keep": [tid], "names": names}))
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "name"):
                self.draw(template_selection=self.path)

    def test_keep_only_and_auto_do_not_split_merged_styles(self):
        self.path.write_text(json.dumps({"keep": self.houses}), encoding="utf-8-sig")
        opts = dict(template_selection=self.path, building_count=2)
        for seed in range(20):
            _, theme, picks = self.draw(seed=seed, theme="auto", **opts)
            self.assertEqual(theme, "single_style")
            self.assertCountEqual([p.record["template_id"] for p in picks], self.houses)
            self.assertTrue(all("navigation_ref" not in p.record for p in picks))
        for theme in ("mixed_style", "frontier_abandoned", "landmark_expedition"):
            with self.subTest(theme=theme), self.assertRaisesRegex(ValueError, theme):
                self.draw(theme=theme, **opts)
        with self.assertRaisesRegex(ValueError, "windmill"):
            self.draw(quota={"windmill": 1}, **opts)

    def test_explicit_full_library_and_external_library(self):
        self.assertIsNone(self.parse("--all-templates").template_selection)
        self.path.write_text(json.dumps({"keep": ["unknown:removed"]}))
        with self.assertRaisesRegex(ValueError, "unknown template"):
            self.draw(template_selection=self.path)
        self.assertIsNone(WorldSpec(library=self.path.parent).template_selection)
        self.assertEqual(self.parse("--template-selection", str(self.path)).template_selection, self.path)
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            WorldSpec(template_selection=self.path, all_templates=True)
        picks = self.draw(building_count=1, all_templates=True, quota={"watchtower": 1})[2]
        self.assertNotIn("navigation_ref", picks[0].record)
        self.assertIn("watchtower", picks[0].record["keywords"])

    def test_manifest_preserves_ids_and_original_style(self):
        names = {tid: "the house" for tid in self.houses}
        self.path.write_text(json.dumps({"keep": self.houses, "names": names}))
        folder = self.path.parent / "map"
        generate_world(self.parse("--style", "savanna", "--template-selection", str(self.path),
                                  "--seed", "42", "--building-count", "2", "--output-dir", str(folder)))
        result = json.loads((folder / "manifest.json").read_bytes())
        buildings = result["buildings"]
        self.assertEqual(result["spec"]["style"], "plains")
        self.assertEqual({b["source_style"] for b in buildings}, {"plains", "savanna"})
        self.assertEqual({b["template_id"]: b["building_ref"] for b in buildings}, names)
        self.assertTrue(all(b["ordinal_house"] and b["style"] == "plains" for b in buildings))
