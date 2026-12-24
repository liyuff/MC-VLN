"""Check alternative prompt versions and save integrity against a real profiled batch."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from capture import CaptureConfig, capture_routes
from dataset_tools.validation import _check_landmark_sources
from instruction import InstructionConfig, generate_instructions, verify_instructions
from instruction.batches import verify_profile
from .pipeline import generate, _world
from .profiles import make_plan


def read(path):
    return json.loads(path.read_bytes())


class BatchIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name) / "desert"
        cls.plan = make_plan("hard", style="desert", seed=72, ordinal_mode="on", num_variants=2)
        receipt = generate(cls.root, cls.plan)
        cls.path = Path(receipt["instructions_path"])
        cls.routes = Path(receipt["routes_path"])
        cls.report = Path(receipt["report_path"])
        cls.original = cls.path.read_bytes()

    def test_new_prompts_are_explicit_versions_of_the_same_route(self):
        cfg = InstructionConfig(self.root, seed=123, instruction_difficulty="easy", return_to_start=True)
        original_report = self.report.read_bytes()
        result = generate_instructions(cfg)
        other = generate_instructions(replace(cfg, seed=124))
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.report.read_bytes(), original_report)
        self.assertNotEqual(result.output_path, other.output_path)
        self.assertEqual(result.output_path.parent.parent, self.routes.parent / "instruction_versions")
        self.assertEqual(result.config["routes_path"], str(self.routes))
        self.assertEqual(read(self.path)["config"]["instruction_difficulty"], "hard")
        self.assertEqual(result.revision["levels"], dict(self.plan["levels"], instruction="easy"))
        self.assertEqual(result.revision["routes"][0]["instruction"]["nearest"], 0)
        self.assertEqual(verify_instructions(cfg)["num_instructions"], 2)
        revision = replace(cfg, output_dir=result.output_path.parent)
        self.assertEqual(verify_instructions(revision)["seed"], 123)
        with self.assertRaisesRegex(FileExistsError, "immutable"):
            result.save(self.path)
        with self.assertRaisesRegex(FileExistsError, "already exists"):
            result.save()
        self.assertEqual(self.path.read_bytes(), self.original)
        changed = result.to_dict()
        changed["revision"]["levels"]["instruction"] = "hard"
        result.output_path.write_text(json.dumps(changed), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "revision"):
            verify_instructions(revision)
        with self.assertRaisesRegex(ValueError, "revision"):
            capture_routes(CaptureConfig(self.root, return_to_start=True, instructions_path=result.output_path,
                                         output_dir=self.root.parent / "captures"), backend=object())

    def test_landmark_names_and_prefixes_come_from_the_map(self):
        route = read(self.routes)["routes"][0]
        record = read(self.path)["routes"][0]
        events = record["events"]
        sample = dict(world_dir=self.root, route=route, alignment=dict(events=events))
        _check_landmark_sources(sample)
        named = next(e for e in events if e["type"] == "PASS_BUILDING"
                     and "building_ordinal" not in e["metadata"]
                     and e["metadata"].get("landmark", {}).get("status") == "selected")
        ref = named["slots"]["building_ref"]
        named["slots"]["building_ref"] = "the wrong landmark"
        with self.assertRaisesRegex(ValueError, "name disagrees"):
            _check_landmark_sources(sample)
        named["slots"]["building_ref"] = ref
        ordinal = next(e for e in events if "building_ordinal" in e["metadata"])
        ordinal["metadata"]["counted_building_ids"][0] = "nonexistent"
        with self.assertRaisesRegex(ValueError, "ordinal evidence"):
            _check_landmark_sources(sample)

    def test_legacy_report_disagreement_is_rejected_even_if_text_replays(self):
        cfg = InstructionConfig(self.root, seed=123, instruction_difficulty="easy", return_to_start=True,
                                output_dir=self.root.parent / "custom")
        result = generate_instructions(cfg)
        self.assertEqual(result.output_path, cfg.output_path)
        self.assertEqual(verify_instructions(cfg)["seed"], 123)
        labels = result.to_dict()
        labels.pop("revision")
        # Model a pre-upgrade batch, whose saved text was checked only against itself.
        old_report = read(self.report)
        old_report["difficulty"].pop("instructions_sha256")
        original_report = self.report.read_bytes()
        try:
            self.report.write_text(json.dumps(old_report), encoding="utf8")
            cfg.output_path.write_text(json.dumps(labels), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "disagrees with generation_report"):
                verify_instructions(cfg)
            original = read(self.path)
            self.assertEqual(verify_profile(self.routes, self.path, read(self.root / "manifest.json"),
                                            read(self.routes), original), self.plan["levels"])
        finally:
            self.report.write_bytes(original_report)

    def test_missing_or_changed_region_never_reserves_a_batch(self):
        region = next((self.root / "world/region").glob("*.mca"))
        original = region.read_bytes()
        batches = set(self.routes.parent.parent.iterdir())
        try:
            region.unlink()
            with self.assertRaisesRegex(ValueError, "World settings or files changed"):
                generate(self.root, self.plan, reuse_world=True)
            region.write_bytes(b"damaged")
            with self.assertRaisesRegex(ValueError, "World settings or files changed"):
                generate(self.root, self.plan, reuse_world=True)
            self.assertEqual(set(self.routes.parent.parent.iterdir()), batches)
        finally:
            region.write_bytes(original)

    def test_legacy_world_receipts_require_real_chunk_verification(self):
        path = self.root / "difficulty_world.json"
        saved = path.read_bytes()
        region = next((self.root / "world/region").glob("*.mca"))
        chunk = region.read_bytes()
        legacy = read(path)
        legacy.pop("version")
        legacy["files"] = {k: v for k, v in legacy["files"].items() if not k.startswith("world/")}
        try:
            path.write_text(json.dumps(legacy), encoding="utf8")
            _world(self.root, self.plan["world"], True)
            self.assertEqual(read(path), legacy)
            region.write_bytes(b"damaged")
            with self.assertRaisesRegex(ValueError, "World settings or files changed"):
                _world(self.root, self.plan["world"], True)
        finally:
            path.write_bytes(saved)
            region.write_bytes(chunk)
