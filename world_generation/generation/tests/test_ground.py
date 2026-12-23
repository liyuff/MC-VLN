"""End-to-end checks for seeded ground cover and legacy maps."""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from generation import WorldSpec, generate_world, verify_generated_map
from generation.ground import SOIL, plan


class NaturalGroundTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_defaults_and_savanna_override(self):
        rates = {"snowy": 20, "plains": 16, "desert": 5, "taiga": 16, "savanna": 9}
        for env, percent in rates.items():
            with self.subTest(environment=env):
                folder = self.root / env
                spec = WorldSpec(folder, seed=121, style=env, building_count=6,
                                 environment="savanna" if env == "savanna" else "auto")
                result = generate_world(spec)
                decor = result["natural_decor"]
                self.assertEqual(decor["environment"], env)
                self.assertEqual(decor["percent"], percent)
                self.assertGreater(decor["total"], 0)
                self.assertEqual(decor["total"], round(decor["eligible"] * percent / 100))
                self.assertEqual(decor["total"], sum(decor["counts"].values()))
                self.assertEqual(result["building_styles"], {spec.style: 6})
                with np.load(folder / "voxels.npz") as vox:
                    self.assertEqual(vox["palette"][vox["grid"][0, spec.surface_y, 0]], SOIL[env])

    def test_legacy_and_auto_share_layout(self):
        def make(env):
            folder = self.root / env
            generate_world(WorldSpec(folder, seed=48, environment=env, building_count=8))
            return json.loads((folder / "manifest.json").read_bytes())

        legacy, auto = make("legacy"), make("auto")
        self.assertNotIn("natural_decor", legacy["world"])
        self.assertEqual(auto["world"]["natural_decor"]["environment"], auto["spec"]["style"])
        for key in ("buildings", "road_network"):
            self.assertEqual(legacy[key], auto[key])

    def test_reject_changed_cover_and_wrong_summary(self):
        folder = self.root / "snowy"
        generate_world(WorldSpec(folder, seed=29, style="snowy", building_count=5))
        path = folder / "manifest.json"
        saved = path.read_bytes()
        m = json.loads(saved)
        m["world"]["natural_decor"]["total"] += 1
        path.write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "natural decoration statistics"):
            verify_generated_map(folder)
        path.write_bytes(saved)
        cells, _ = plan(m["seed"], m["world"]["bounds"]["min"], m["buildings"], m["road_network"], "snowy")
        with np.load(folder / "voxels.npz") as vox:
            data = dict(vox)
        x, z = next(iter(cells))
        data["grid"][x, int(data["surface_y"])+1, z] = 0
        np.savez_compressed(folder / "voxels.npz", **data)
        with self.assertRaisesRegex(ValueError, "natural decoration mismatch"):
            verify_generated_map(folder)

    def test_unknown_environment(self):
        with self.assertRaisesRegex(ValueError, "environment"):
            WorldSpec(environment="unknown")
