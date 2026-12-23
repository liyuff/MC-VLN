import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from frontage import GRANARY
from generation import WorldSpec, generate_world, verify_generated_map
from generation.geometry import rotate_pos
from utils.config import DEFAULT_OUTPUT


@unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").exists(), "requires the template library")
class GranaryTests(unittest.TestCase):
    def test_paving_hay_and_entrance_in_all_directions(self):
        rotations = set()
        # Cover all four entrance rotations in the grid, including the grass path.
        for seed in (1, 2, 4, 5):
            with self.subTest(seed=seed), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                spec = WorldSpec(folder, seed=seed, building_count=2, style="plains",
                                 topology="plaza_grid", quota={"granary": 2},
                                 road_block="minecraft:grass_path" if seed == 2 else "minecraft:smooth_stone")
                generate_world(spec)
                path = folder / "manifest.json"
                m = json.loads(path.read_bytes())
                building, = [b for b in m["buildings"] if b["template_id"] == GRANARY]
                self.assertEqual(building["approach_inset"], 4)
                for other in m["buildings"]:
                    if other["template_id"].endswith("/plains_twin_granary"):
                        self.assertEqual(other["approach_inset"], 6)
                rotations.add(building["rotation"])
                entry, = building["entrances"]
                spur, = [s for s in m["road_network"]["segments"] if s["target_building_id"] == building["instance_id"]]

                def world(x, y, z):
                    pos = rotate_pos((x, y, z), building["size"], building["rotation"])
                    return [a+b for a, b in zip(building["origin"], pos)]

                self.assertEqual(entry["approach_world_pos"], world(10, 1, 17))
                self.assertEqual(spur["centerline"][1], world(10, 1, 17))
                with np.load(folder / "voxels.npz") as vox:
                    grid, names, origin = vox["grid"], vox["block_names"], vox["origin"]

                def block(x, y, z):
                    return names[grid[tuple(world(x, y, z) - origin)]]

                for z in range(15, 21):
                    row = [block(x, 0, z) for x in range(9, 12)]
                    paved = 2 if z >= 17 else 0
                    self.assertEqual(row.count(spec.road_block), paved)
                    self.assertEqual(row.count("minecraft:grass_block"), 3-paved)
                self.assertTrue(all(block(x, y, z) == "minecraft:hay_block"
                                    for x in range(2, 6) for y in (1, 2) for z in range(16, 19)))
                self.assertEqual(block(10, 2, 16), "minecraft:stone_bricks")
                self.assertEqual(block(10, 11, 17), "minecraft:polished_blackstone_bricks")
                self.assertEqual(block(10, 6, 16), "minecraft:sea_lantern")
                # An ordinary lot must never permit a road into its footprint.
                del building["approach_inset"]
                path.write_text(json.dumps(m), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "road crosses footprint"):
                    verify_generated_map(folder)
        self.assertEqual(rotations, {0, 90, 180, 270})
