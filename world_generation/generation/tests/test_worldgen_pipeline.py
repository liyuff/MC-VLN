import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nbtlib
import numpy as np

from utils.config import DEFAULT_OUTPUT, PROJECT_ROOT
from generation import WorldSpec, generate_world, verify_generated_map
from generation.anvil_exporter import pack_values, unpack_values
from generation.geometry import layout_chunk_bounds


class WorldBoundsTests(unittest.TestCase):
    def test_automatic_seed_per_request_and_explicit_zero(self):
        with patch("generation.spec.secrets.randbits", side_effect=[123, 456]) as draw:
            first, second, fixed = WorldSpec(), WorldSpec(), WorldSpec(seed=0)
        self.assertEqual(draw.call_count, 2)
        self.assertEqual((first.seed, second.seed, fixed.seed), (123, 456, 0))
        self.assertEqual(first.output_dir.name, "map_123")
        self.assertEqual(second.output_dir.name, "map_456")

    def test_margin_limits(self):
        self.assertEqual(WorldSpec().border_margin, 4)
        for margin in (4, 5, 8, 16):
            self.assertEqual(WorldSpec(border_margin=margin).border_margin, margin)
        for margin in (3, 0, -1, 4.0, True):
            with self.subTest(margin=margin), self.assertRaisesRegex(ValueError, "border_margin"):
                WorldSpec(border_margin=margin)

    def test_inclusive_chunk_edges_and_road_width(self):
        buildings = [{"footprint_xz": {"min": [-28, 5], "max": [-23, 11]}}]
        segments = [{"bbox_xz": {"min": [-10, -12], "max": [43, -10]}}]
        roads = {"segments": segments}
        # The four padded edges land exactly at -32, -16, 47, 15.
        self.assertEqual(layout_chunk_bounds(buildings, roads, 4), ([-2, -1], [2, 0]))
        segments[0]["bbox_xz"]["min"][1] -= 1
        buildings[0]["footprint_xz"]["max"][1] += 1
        self.assertEqual(layout_chunk_bounds(buildings, roads, 4), ([-2, -2], [2, 1]))


class PackingTests(unittest.TestCase):
    def test_non_spanning_layout(self):
        for bits in range(4, 10):
            count = 256 if bits == 9 else 4096
            values = (np.arange(count) * 13 + 7) % (1 << bits)
            words = pack_values(values, bits)
            stride = 64 // bits
            expected = [sum(int(v) << (j * bits) for j, v in enumerate(values[i:i+stride]))
                        for i in range(0, count, stride)]
            self.assertEqual(np.array(words, dtype=np.int64).view(np.uint64).tolist(), expected)
            np.testing.assert_array_equal(unpack_values(words, count, bits), values)


@unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").exists(), "requires the template library")
class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args, ok=True):
        proc = subprocess.run([sys.executable, "-m", "generation", *map(str, args)], cwd=PROJECT_ROOT,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0 if ok else 1, proc.stderr)
        if ok:
            return json.loads(proc.stdout)
        self.assertEqual(proc.stdout, "")
        return proc.stderr

    def test_damage_rules_follow_drawn_obstacles_in_jump_and_mixed(self):
        # The low density draws one jump template per map. Seed 3 draws a solid row.
        for mode, seed, gap in (("jump", 1, "lava_trench"), ("mixed", 4, "road_pit"),
                                ("jump", 3, None), ("mixed", 3, None)):
            with self.subTest(mode=mode, seed=seed):
                target = self.root / f"{mode}-{seed}"
                generate_world(WorldSpec(output_dir=target, seed=seed, building_count=5,
                                         obstacle_mode=mode, obstacle_density=0.05))
                roads = json.loads((target / "manifest.json").read_bytes())["road_network"]
                templates = {ob["template_id"] for ob in roads["obstacles"]}
                self.assertEqual(templates & {"road_pit", "lava_trench"}, {gap} if gap else set())
                level = nbtlib.load(target / "world" / "level.dat")
                rules = level["Data"]["GameRules"]
                for key in ("fallDamage", "fireDamage"):
                    if gap is None:
                        self.assertNotIn(key, rules)
                        continue
                    self.assertEqual(rules[key], "false")
                    rules[key] = nbtlib.String("true")
                    level.save()
                    with self.assertRaisesRegex(ValueError, "invalid gap damage"):
                        verify_generated_map(target)
                    rules[key] = nbtlib.String("false")

    def test_smooth_stone_roads_grass_ground_and_legacy_overrides(self):
        for block, options in (("minecraft:smooth_stone", []),
                               ("minecraft:stone_bricks", ["--road-block", "minecraft:stone_bricks"]),
                               ("minecraft:grass_path", ["--road-block", "minecraft:grass_path"])):
            with self.subTest(block=block):
                target = self.root / block.split(":")[1]
                self.cli("generate", "--seed", "42", "--building-count", "3", "--output-dir", target,
                         "--environment", "legacy",
                         "--json-stdout", *options)
                roads = json.loads((target / "manifest.json").read_bytes())["road_network"]
                self.assertEqual(roads["road_block"], block)
                self.assertEqual({s["kind"] for s in roads["segments"]}, {"main", "spur"})
                with np.load(target / "voxels.npz") as vox:
                    # The padded map corner is outside roads and building footprints.
                    corner = vox["grid"][0, roads["surface_y"], 0]
                    self.assertEqual(vox["palette"][corner], "minecraft:grass_block[snowy=false]")
                self.assertEqual(verify_generated_map(target)["status"], "ok")

    def test_plains_and_legacy_style_use_the_same_pool(self):
        first, second = self.root / "plains", self.root / "alias"
        args = ["generate", "--seed", "42", "--building-count", "12", "--json-stdout"]
        for style, folder in (("plains", first), ("savanna", second)):
            receipt = self.cli(*args, "--style", style, "--output-dir", folder)
            self.assertEqual(receipt["building_styles"], {"plains": 12})
            manifest = json.loads((folder / "manifest.json").read_bytes())
            self.assertEqual(manifest["spec"]["style"], "plains")
            self.assertEqual({b["style"] for b in manifest["buildings"]}, {"plains"})
            self.assertEqual(verify_generated_map(folder)["status"], "ok")
        self.assertEqual((first / "manifest.json").read_bytes(), (second / "manifest.json").read_bytes())
        with np.load(first / "voxels.npz") as a, np.load(second / "voxels.npz") as b:
            for key in a.files:
                np.testing.assert_array_equal(a[key], b[key])

    def test_cli_replay_random_single_style_world(self):
        first, second = self.root / "random", self.root / "replay"
        args = ["generate", "--json-stdout", "--building-count", "8", "--output-dir"]
        receipt = self.cli(*args, first)
        manifest = json.loads((first / "manifest.json").read_bytes())
        self.assertEqual(receipt["seed"], manifest["seed"])
        self.assertEqual(manifest["theme"], "single_style")
        style = manifest["spec"]["style"]
        self.assertIsNotNone(style)
        self.assertEqual(receipt["building_styles"], {style: 8})
        self.assertEqual({b["style"] for b in manifest["buildings"]}, {style})
        self.cli(*args, second, "--seed", receipt["seed"], "--style", style)
        self.assertEqual((first / "manifest.json").read_bytes(), (second / "manifest.json").read_bytes())

    def test_retired_topologies_are_read_only(self):
        folder = self.root / "old"
        generate_world(WorldSpec(folder, seed=42, building_count=4))
        path = folder / "manifest.json"
        manifest = json.loads(path.read_bytes())
        for name in ("plaza_hub", "crossroads"):
            with self.subTest(topology=name):
                # These names remain valid metadata on previously generated maps.
                path.write_text(json.dumps(dict(manifest, topology=name)), encoding="utf-8")
                self.assertEqual(verify_generated_map(folder)["topology"], name)
                spec = self.root / "request.json"
                spec.write_text(json.dumps(dict(topology=name)), encoding="utf-8")
                target = self.root / name
                for args in (("--topology", name), ("--spec", spec)):
                    error = self.cli("generate", *args, "--output-dir", target, ok=False)
                    self.assertIn(name, error)
                    self.assertFalse(target.exists())
        path.write_text(json.dumps(dict(manifest, topology="unknown")), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "topology"):
            verify_generated_map(folder)

    def test_cli_replay_and_verify(self):
        spec = self.root / "request.json"
        first, second = self.root / "one", self.root / "two"
        spec.write_text(json.dumps(dict(seed=90, output_dir=str(first), topology="plaza_grid",
                                        building_count=3, quota={"house": 1, "windmill": 1})), encoding="utf-8")
        args = ["generate", "--spec", spec, "--json-stdout", "--seed", "42"]
        receipt = self.cli(*args)
        self.assertEqual(receipt["seed"], 42)
        self.assertEqual(Path(receipt["output_dir"]), first)
        manifest = json.loads((first / "manifest.json").read_bytes())
        self.assertEqual(manifest["world"]["district_layout"], WorldSpec(first, seed=42).district_layout)
        self.assertEqual(self.cli("verify-map", "--map-dir", first, "--json-stdout")["status"], "ok")
        self.cli(*args, "--output-dir", second)
        self.assertEqual((first / "manifest.json").read_bytes(), (second / "manifest.json").read_bytes())
        with np.load(first / "voxels.npz") as a, np.load(second / "voxels.npz") as b:
            for key in a.files:
                np.testing.assert_array_equal(a[key], b[key])
            changed = dict(a)
        for region in (first / "world" / "region").glob("*.mca"):
            self.assertEqual(region.read_bytes(), (second / region.relative_to(first)).read_bytes())
        changed["grid"][0, 0, 0] = 0
        np.savez_compressed(second / "voxels.npz", **changed)
        with self.assertRaisesRegex(ValueError, "voxel mismatch"):
            verify_generated_map(second)

    def test_reject_undeclared_obstacle_or_hole_outside_roads(self):
        folder = self.root / "outdoors"
        generate_world(WorldSpec(folder, seed=42, building_count=4))
        with np.load(folder / "voxels.npz") as vox:
            data = dict(vox)
        y = int(data["surface_y"])
        for height, block in ((y, 0), (y+1, 1), (y+2, 1)):
            # The outer border is declared open by the superflat generator.
            original = data["grid"][0, height, 0]
            data["grid"][0, height, 0] = block
            np.savez_compressed(folder / "voxels.npz", **data)
            with self.subTest(height=height), self.assertRaisesRegex(ValueError, "outdoor ground"):
                verify_generated_map(folder)
            data["grid"][0, height, 0] = original

    def test_adaptive_border_preserves_world_coordinates(self):
        small, old = self.root / "small", self.root / "old"
        args = ["generate", "--seed", "90", "--topology", "multi_cluster", "--building-count", "4",
                "--json-stdout", "--output-dir"]
        self.cli(*args, small)
        self.cli(*args, old, "--border-margin", "16")
        path = small / "manifest.json"
        current = json.loads(path.read_bytes())
        previous = json.loads((old / "manifest.json").read_bytes())
        self.assertEqual(current["spec"]["border_margin"], 4)
        for key in ("buildings", "road_network"):
            self.assertEqual(current[key], previous[key])
        self.assertEqual(current["world"]["spawn_pos"], previous["world"]["spawn_pos"])
        with np.load(small / "voxels.npz") as a, np.load(old / "voxels.npz") as b:
            x, _, z = a["origin"] - b["origin"]
            grid, original = a["grid"], b["grid"]
            self.assertLess(grid.size, original.size)
            np.testing.assert_array_equal(a["palette"], b["palette"])
            np.testing.assert_array_equal(grid, original[x:x+grid.shape[0], :, z:z+grid.shape[2]])
        for margin in (3, 32):
            current["spec"]["border_margin"] = margin
            path.write_text(json.dumps(current), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "border_margin"):
                verify_generated_map(small)

    def test_builtin_quotas_and_unavailable_templates(self):
        folder = self.root / "quotas"
        for flag in ([], ["--all-templates"]):
            with self.subTest(flag=flag):
                error = self.cli("generate", *flag, "--output-dir", folder, "--seed", "630415",
                                 "--quota", '{"shipwreck": 1}', ok=False)
                self.assertIn("shipwreck", error)
                self.assertFalse(folder.exists())
        keys = ("abandoned abandoned_building house library hospital clock_tower "
                "watchtower windmill igloo fire_station").split()
        self.cli("generate", "--all-templates", "--output-dir", folder, "--seed", "630415", "--safe-lava",
                 "--building-count", len(keys), "--quota", json.dumps(dict.fromkeys(keys, 1)), "--json-stdout")
        self.assertEqual(verify_generated_map(folder)["status"], "ok")
        buildings = json.loads((folder / "manifest.json").read_bytes())["buildings"]
        for key in keys:
            self.assertTrue(any(key in b["keywords"] for b in buildings), key)

    def test_center_and_single_district_manifests(self):
        for name, quota in (("mixed", {"house": 1, "windmill": 1}), ("single", {"house": 2})):
            with self.subTest(name=name):
                folder = self.root / name
                self.cli("generate", "--output-dir", folder, "--seed", "42", "--topology", "plaza_grid",
                         "--building-count", "2", "--quota", json.dumps(quota),
                         "--district-layout", "urban_center", "--json-stdout")
                world = json.loads((folder / "manifest.json").read_bytes())["world"]
                if name == "mixed":
                    self.assertEqual(world["district_layout"], "urban_center")
                else:
                    self.assertNotIn("district_layout", world)
                self.assertEqual(verify_generated_map(folder)["status"], "ok")

    def test_district_verification_and_legacy_maps(self):
        folder = self.root / "districts"
        self.cli("generate", "--output-dir", folder, "--seed", "42", "--topology", "plaza_grid",
                 "--building-count", "5", "--quota", '{"house":1,"hospital":1}',
                 "--district-layout", "rural_west", "--json-stdout")
        path = folder / "manifest.json"
        manifest = json.loads(path.read_bytes())
        self.assertEqual(manifest["world"]["district_layout"], "rural_west")
        manifest["world"]["district_layout"] = "rural_east"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "district"):
            verify_generated_map(folder)
        del manifest["world"]["district_layout"]
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(verify_generated_map(folder)["status"], "ok")
        village = next(b for b in manifest["buildings"] if b["district"] == "rural")
        village["district"] = "urban"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "incorrect district"):
            verify_generated_map(folder)
        for b in manifest["buildings"]:
            del b["district"]
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(verify_generated_map(folder)["status"], "ok")

    def test_atomic_rollback(self):
        target = self.root / "map"
        target.mkdir()
        marker = target / "keep"
        marker.write_bytes(b"original")
        args = ["generate", "--output-dir", target, "--json-stdout"]
        self.cli(*args, ok=False)
        self.cli(*args, "--quota", '{"unknown": 1}', "--overwrite", ok=False)
        rename = os.replace

        def fail_publish(source, dest):
            if Path(source).name == "map" and dest == target:
                raise OSError("simulated publication failure")
            return rename(source, dest)

        with patch("generation.os.replace", side_effect=fail_publish):
            with self.assertRaisesRegex(OSError, "publication failure"):
                generate_world(WorldSpec(target, seed=12, building_count=1, overwrite=True))
        self.assertEqual(marker.read_bytes(), b"original")
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_package_invocation_and_voxel_contract(self):
        out_dir = self.root / "world_0001"
        proc = subprocess.run(
            [sys.executable, "-m", "generation", "generate",
             "--output-dir", str(out_dir), "--seed", "10",
             "--building-count", "4", "--quota", '{"lamp": 2}', "--json-stdout"],
            cwd=PROJECT_ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        receipt = json.loads(proc.stdout)
        manifest = json.loads(Path(receipt["manifest_path"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["world"]["feet_y"], manifest["world"]["surface_y"] + 1)
        self.assertIn("bounds", manifest["world"])
        with np.load(receipt["voxels_path"], allow_pickle=False) as vox:
            self.assertEqual(set(vox.files), {"grid", "origin", "palette", "block_names", "surface_y"})
            self.assertEqual(vox["grid"].shape, tuple(manifest["world"]["bounds"]["size"]))
            self.assertEqual(int(vox["surface_y"]), manifest["world"]["surface_y"])
