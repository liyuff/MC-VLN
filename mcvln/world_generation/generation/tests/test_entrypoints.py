import subprocess
import sys
import unittest
from pathlib import Path

from generation import WorldSpec, _check_target
from utils.config import PROJECT_ROOT


class EntrypointTests(unittest.TestCase):
    def test_world_commands_from_both_directories(self):
        for cwd, module in ((PROJECT_ROOT.parent.parent, "mcvln.world_generation"), (PROJECT_ROOT, "generation")):
            with self.subTest(module=module):
                result = subprocess.run([sys.executable, "-B", "-m", module, "--help"], cwd=cwd,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("{generate,verify-map}", result.stdout)

    def test_root_dataset_is_protected(self):
        spec = WorldSpec(seed=42)
        data = PROJECT_ROOT.parent.parent / "dataset"
        self.assertEqual(spec.output_dir, data / ".staging/maps/map_42")
        for path in [data, data / "worlds/world_001", data / "captures", data / ".staging/maps"]:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "dataset"):
                _check_target(path, spec)
