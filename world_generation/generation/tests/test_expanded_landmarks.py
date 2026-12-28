"""Regression coverage for the opt-in 1.16.5 structure library."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from catalog import DEFAULT_REVIEW, EXPANSION_ID, landmark_records, reviewed_records
from generation import WorldSpec, generate_world, verify_generated_map
from generation.geometry import rotate_pos
from generation.rotator import read_template, rotated_blocks
from generation.sampler import sample
from landmark_models import MODELS, build_library
from utils.config import DEFAULT_OUTPUT


class ExpandedLandmarks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads((DEFAULT_OUTPUT / "worldgen_templates.json").read_bytes())
        cls.overlay = json.loads((DEFAULT_OUTPUT / "expanded_landmarks.json").read_bytes())
        cls.spec = WorldSpec(landmark_set="expanded", seed=10)
        cls.expanded = landmark_records(cls.spec, cls.raw)
        cls.added = cls.expanded[len(cls.raw):]

    def test_classic_writes_nothing_and_needs_no_extra_files(self):
        self.assertEqual(WorldSpec().landmark_set, "classic")
        self.assertIs(landmark_records(SimpleNamespace(), self.raw), self.raw)
        self.assertIs(landmark_records(SimpleNamespace(landmark_set="classic"), self.raw), self.raw)
        self.assertEqual(self.expanded[:len(self.raw)], self.raw)
        self.assertFalse(any(r.get("_expanded_review") for r in self.raw))
        with self.assertRaises(ValueError):
            landmark_records(SimpleNamespace(landmark_set="typo"), self.raw)

    def test_builtin_review_grows_only_in_expanded_mode(self):
        classic = reviewed_records(self.raw, DEFAULT_REVIEW)
        selected = reviewed_records(self.expanded, DEFAULT_REVIEW)
        self.assertEqual(classic, selected[:len(classic)])
        self.assertEqual(selected[len(classic):], self.added)
        styles = Counter(r["style"] for r in self.added)
        self.assertEqual(styles, Counter(desert=6, snowy=6))
        names = [r["navigation_ref"].casefold() for r in selected]
        for r in self.added:
            self.assertTrue(r["template_id"].startswith(EXPANSION_ID))
            self.assertEqual(names.count(r["navigation_ref"].casefold()), 1)
            self.assertTrue(r["navigation"]["can_be_destination"])
            self.assertEqual(r["navigation"]["entrance_type"], "street")
            self.assertGreaterEqual(len(r["visual"]["features"]), 3)

    def test_explicit_whitelist_keeps_exact_ids_and_names(self):
        with TemporaryDirectory() as temp:
            file = Path(temp) / "subset.json"
            file.write_bytes(DEFAULT_REVIEW.read_bytes())
            self.assertEqual(reviewed_records(self.expanded, file), reviewed_records(self.raw, file))
            tid = self.added[0]["template_id"]
            file.write_text(json.dumps(dict(keep=[tid], names={tid: "the test landmark"})), encoding="utf-8")
            selected = reviewed_records(self.expanded, file)
            self.assertEqual([r["template_id"] for r in selected], [tid])
            self.assertEqual(selected[0]["navigation_ref"], "the test landmark")
            with self.assertRaisesRegex(ValueError, "unknown template"):
                reviewed_records(self.raw, file)

    def test_rejects_mislabelled_duplicate_or_missing_structures(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            spec = SimpleNamespace(landmark_set="expanded", library=root)
            catalog = root / "expanded_landmarks.json"
            with self.assertRaisesRegex(ValueError, "missing"):
                landmark_records(spec, self.raw)
            item = self.overlay["entries"][0]
            rel = item["record"]["structure_path"]
            target = root / rel
            target.parent.mkdir(parents=True)
            target.write_bytes((DEFAULT_OUTPUT / rel).read_bytes())

            def load(items):
                catalog.write_text(json.dumps(dict(self.overlay, entries=items)), encoding="utf-8")
                return landmark_records(spec, self.raw)

            self.assertEqual(len(load([item])), len(self.raw) + 1)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                load([item, item])
            for field, value in (("style", "taiga"), ("structure_path", "../bad.nbt"),
                                 ("size", [2, -1, 4]), ("entrances", []),
                                 ("building_ref", "the other building")):
                bad = deepcopy(item)
                bad["record"][field] = value
                with self.subTest(field=field), self.assertRaises(ValueError):
                    load([bad])
            target.write_bytes(b"truncated")
            with self.assertRaisesRegex(ValueError, "digest"):
                load([item])

    def test_rebuild_matches_packaged_block_states(self):
        with TemporaryDirectory() as temp:
            entries = build_library(Path(temp))
            self.assertEqual(len(entries), len(self.added))
            for rebuilt, packaged in zip(entries, self.overlay["entries"]):
                # Different zlib versions may produce different compressed bytes.
                self.assertEqual(rebuilt["record"], packaged["record"])
                self.assertEqual(rebuilt["navigation_ref"], packaged["navigation_ref"])
                self.assertEqual(rebuilt["visual"], packaged["visual"])
                self.assertEqual(rebuilt["navigation"], packaged["navigation"])
                rel = rebuilt["record"]["structure_path"]
                self.assertEqual(read_template(Path(temp) / rel), read_template(DEFAULT_OUTPUT / rel))

    def test_all_rotations_clear_the_player_and_remove_jigsaws(self):
        for r in self.added:
            root = read_template(DEFAULT_OUTPUT / r["structure_path"])
            self.assertEqual(root["DataVersion"], 2586)
            self.assertEqual(list(root["size"]), r["size"])
            self.assertEqual(len(root["blocks"]), r["recorded_block_count"])
            cx, _, street = r["entrances"][0]["pos"]
            for angle in (0, 90, 180, 270):
                with self.subTest(template=r["template_id"], rotation=angle):
                    states = {p: s for p, s, _ in rotated_blocks(root, 0, angle)}
                    self.assertEqual(len(states), r["recorded_block_count"])
                    self.assertFalse(any("jigsaw" in s for s in states.values()))
                    for x in (cx-1, cx, cx+1):
                        for z in (street, street-1):
                            for y in (1, 2):
                                p = rotate_pos((x, y, z), r["size"], angle)
                                self.assertEqual(states.get(p, "minecraft:air"), "minecraft:air")

    def test_ordinal_selection_pins_the_physical_structure(self):
        for r in self.added:
            spec = WorldSpec(seed=72, landmark_set="expanded", style=r["style"], building_count=12,
                             ordinal_mode="on", ordinal_template=r["navigation_ref"], ordinal_count=3)
            _, _, picks = sample(spec, self.expanded, random.Random(spec.seed))
            self.assertEqual([p.record["template_id"] for p in picks if p.ordinal], [r["template_id"]] * 3)

    def test_generate_verify_both_biomes_and_manifest(self):
        with TemporaryDirectory() as temp:
            for style in ("snowy", "desert"):
                quota = {code: 1 for code, data in MODELS.items() if data[2] == style}
                folder = Path(temp) / style
                spec = WorldSpec(landmark_set="expanded", seed=8851, style=style,
                                 building_count=10, quota=quota, output_dir=folder)
                generate_world(spec)
                self.assertEqual(verify_generated_map(folder)["building_count"], 10)
                path = folder / "manifest.json"
                manifest = json.loads(path.read_bytes())
                self.assertEqual(manifest["spec"]["landmark_set"], "expanded")
                actual = {b["template_id"] for b in manifest["buildings"]}
                self.assertTrue(all(MODELS[code][1] in actual for code in quota))
                for b in manifest["buildings"]:
                    if b["template_id"].startswith(EXPANSION_ID):
                        self.assertEqual(b["style"], style)
                        self.assertTrue(b["entrances"][0]["connected_road_segment_id"])
                        for axis in range(2):
                            body, lot = b["landmark_body_xz"], b["footprint_xz"]
                            self.assertLessEqual(lot["min"][axis], body["min"][axis])
                            self.assertLess(body["min"][axis], body["max"][axis])
                            self.assertLessEqual(body["max"][axis], lot["max"][axis])
                    else:
                        self.assertNotIn("landmark_body_xz", b)
                b = next(b for b in manifest["buildings"] if "landmark_body_xz" in b)
                b["landmark_body_xz"]["min"][0] += 1
                path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "landmark body"):
                    verify_generated_map(folder)


if __name__ == "__main__":
    unittest.main()
