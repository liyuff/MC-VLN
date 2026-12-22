"""Exercise profiled generation with the reviewed template library and a real voxel grid."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ..instruction import InstructionConfig, InstructionGenerationError, generate_instructions
from ..route_batches import route_inputs
from .pipeline import generate
from .profiles import make_plan


class ProfilePipelineTests(unittest.TestCase):
    def test_combined_requirements_and_failed_batch_isolation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "easy"
            plan = make_plan("easy", seed=620100, route_seed=73, instruction_seed=42,
                             num_variants=2, overrides={"instruction": "hard", "memory": "hard"})
            receipt = generate(root, plan)
            routes = Path(receipt["routes_path"])
            prompts = Path(receipt["instructions_path"])
            saved = prompts.read_bytes()
            record = json.loads(saved)["routes"][0]
            row = receipt["routes"][0]
            self.assertEqual(receipt["num_instructions"], 2)
            self.assertEqual(record["task"], "return_to_start")
            self.assertEqual(record["num_steps"], 2 * row["path"]["num_steps"])
            self.assertGreaterEqual(row["path"]["peak_decisions"], 3)
            self.assertGreaterEqual(row["instruction"]["nearest_turns"], 1)
            self.assertEqual(row["obstacle"]["count"], 0)
            for variant in record["instructions"]:
                cues = [s for s in variant["sentences"] if s["group_id"] == "NEAREST_ROAD"]
                self.assertGreaterEqual(len(cues), 2)
                self.assertTrue(all("the house." not in s["text"] for s in cues))
            self.assertTrue((routes.parent / ".complete").is_file())

            # Re-rendering an impossible profile must not fall back to a generic route.
            cfg = InstructionConfig(root, routes_path=routes, return_to_start=True,
                                    instruction_difficulty="hard", min_road_relation_decisions=999)
            with self.assertRaisesRegex(InstructionGenerationError, "reuse-world"):
                generate_instructions(cfg)
            impossible = make_plan("easy", seed=620100, min_road_relation_decisions=999,
                                   max_sampling_attempts=2)
            with self.assertRaisesRegex(ValueError, "0/1 routes qualified"):
                generate(root, impossible, reuse_world=True)
            failed = root / "routes" / "batch_000002"
            self.assertEqual({p.name for p in failed.iterdir()}, {"generation_report.json"})
            self.assertEqual(json.loads((failed / "generation_report.json").read_bytes())["failed_routes"], 1)
            self.assertEqual(route_inputs(root)[0], routes)
            self.assertEqual(prompts.read_bytes(), saved)
