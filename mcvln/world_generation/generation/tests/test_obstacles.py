import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from generation import WorldSpec, generate_world, verify_generated_map
from obstacles import TEMPLATES, plan_obstacles, template_fields, verify_obstacles
from utils.config import DEFAULT_OUTPUT


def roads(z_values=range(-60, 61, 30)):
    network = dict(surface_y=4, segments=[], nodes=[])
    for i, z in enumerate(z_values):
        line = [[-16, 5, z], [16, 5, z]]
        network["segments"].append(dict(segment_id=str(i), kind="main", width=3, axis="x", centerline=line))
        network["nodes"].extend(dict(world_pos=p) for p in line)
    return network


class ObstacleTests(unittest.TestCase):
    def test_default_and_invalid_options(self):
        original = roads()
        plan_obstacles(WorldSpec(), original)
        self.assertEqual(original, roads())
        self.assertEqual(verify_obstacles(original), [])
        for options in (dict(obstacle_mode="block"), dict(obstacle_density=0),
                        dict(obstacle_density=1.01), dict(obstacle_min_spacing=14),
                        dict(obstacle_min_anchor_distance=8)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                WorldSpec(**options)
        with self.assertRaisesRegex(ValueError, "suitable main road"):
            plan_obstacles(WorldSpec(obstacle_mode="mixed", obstacle_min_spacing=150), roads())

    def test_modes_density_and_replay(self):
        for mode in ("bypass", "jump", "mixed"):
            with self.subTest(mode=mode):
                a, b = roads(), roads()
                spec = WorldSpec(obstacle_mode=mode, obstacle_density=0.5)
                plan_obstacles(spec, a)
                plan_obstacles(spec, b)
                self.assertEqual(a, b)
                obs = verify_obstacles(a)
                self.assertEqual(len(obs), 2)
                self.assertEqual([o["kind"] for o in obs], ["bypass", "jump"] if mode == "mixed" else [mode]*2)

    def test_seeded_template_cycles_do_not_move_sites(self):
        expected = {
            "bypass": {"oak_post", "scarecrow", "flower_bookshelf", "anvil_stand", "target_post", "ice_pillar"},
            "jump": {"oak_barrier", "road_barrier", "hay_bales", "mossy_wall", "log_row", "brick_kiln"},
        }
        self.assertEqual({kind: set(ids) for kind, ids in TEMPLATES.items()}, expected)
        def sample(seed):
            network = roads(range(-390, 391, 30))
            plan_obstacles(WorldSpec(seed=seed, obstacle_mode="mixed"), network)
            return verify_obstacles(network)

        first, other = sample(31), sample(32)
        self.assertEqual(first, sample(31))
        self.assertNotEqual(first, other)
        self.assertEqual([(o["kind"], o["center"]) for o in first], [(o["kind"], o["center"]) for o in other])
        for kind, ids in expected.items():
            styles = [o["template_id"] for o in first if o["kind"] == kind]
            for start in (0, 6):
                self.assertEqual(set(styles[start:start+6]), ids)

    def test_directional_blocks_and_tall_decorations(self):
        for axis, cross, facing in (("x", "z", "east"), ("z", "x", "south")):
            post = template_fields([0, 5, 0], axis, "bypass", "scarecrow")
            self.assertEqual(post["blocks"][-1], [0, 7, 0])
            self.assertEqual(post["block_states"][1], f"minecraft:carved_pumpkin[facing={facing}]")
            logs = template_fields([0, 5, 0], axis, "jump", "log_row")
            self.assertEqual(logs["block_states"], [f"minecraft:spruce_log[axis={a}]" for a in (axis, cross, axis)])
            self.assertEqual(logs["blocks"][0], [0, 5, -1] if axis == "x" else [-1, 5, 0])

    def test_reject_bad_metadata(self):
        network = roads()
        plan_obstacles(WorldSpec(obstacle_mode="mixed"), network)
        for change in (dict(kind="block"), dict(material="minecraft:air"), dict(axis="z"),
                       dict(template_id="unknown"), dict(template_id="hay_bales"), dict(block_states=[]),
                       dict(center=[1, 5, -30]), dict(blocks=[]), dict(road_segment_id="missing"),
                       dict(obstacle_id=network["obstacles"][1]["obstacle_id"])):
            bad = copy.deepcopy(network)
            bad["obstacles"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify_obstacles(bad)
        for field in ("template_id", "block_states"):
            bad = copy.deepcopy(network)
            del bad["obstacles"][0][field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                verify_obstacles(bad)

    @unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").exists(), "requires template library")
    def test_export_changes_only_declared_voxels_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            base, mixed = Path(temp) / "base", Path(temp) / "mixed"
            generate_world(WorldSpec(base, seed=42, building_count=5))
            receipt = generate_world(WorldSpec(mixed, seed=42, building_count=5, obstacle_mode="mixed"))
            path = mixed / "manifest.json"
            manifest = json.loads(path.read_bytes())
            records = verify_obstacles(manifest["road_network"])
            self.assertEqual(receipt["obstacle_count"], len(records))
            with np.load(base / "voxels.npz") as before, np.load(mixed / "voxels.npz") as after:
                changed = np.argwhere(before["grid"] != after["grid"]) + after["origin"]
                expected = {tuple(p) for ob in records for p in ob["blocks"]}
                self.assertEqual(set(map(tuple, changed)), expected)
                data = dict(after)
            original = path.read_bytes()
            manifest["road_network"] = json.loads((base / "manifest.json").read_bytes())["road_network"]
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unlisted obstacle"):
                verify_generated_map(mixed)
            path.write_bytes(original)
            pos = tuple(records[0]["center"] - data["origin"])
            data["grid"][pos] = data["palette"].tolist().index("minecraft:bedrock")
            np.savez_compressed(mixed / "voxels.npz", **data)
            with self.assertRaisesRegex(ValueError, "obstacle voxel mismatch"):
                verify_generated_map(mixed)
