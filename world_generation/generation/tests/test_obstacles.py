import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from generation import WorldSpec, generate_world, verify_generated_map
from obstacles import TEMPLATES, gap_offsets, obstacle_blocks, plan_obstacles, template_fields, verify_obstacles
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
            "jump": {"oak_barrier", "road_barrier", "hay_bales", "mossy_wall", "log_row", "brick_kiln",
                     "road_pit", "lava_trench"},
        }
        self.assertEqual({kind: set(ids) for kind, ids in TEMPLATES.items()}, expected)
        def sample(seed):
            network = roads(range(-540, 541, 30))
            plan_obstacles(WorldSpec(seed=seed, obstacle_mode="mixed"), network)
            return verify_obstacles(network)

        first, other = sample(31), sample(32)
        self.assertEqual(first, sample(31))
        self.assertNotEqual(first, other)
        self.assertEqual([(o["kind"], o["center"]) for o in first], [(o["kind"], o["center"]) for o in other])
        for kind, ids in expected.items():
            styles = [o["template_id"] for o in first if o["kind"] == kind]
            for start in (0, len(ids)):
                self.assertEqual(set(styles[start:start+len(ids)]), ids)

    def test_regular_jump_pool_and_safe_lava(self):
        for mode in ("jump", "mixed"):
            for safe in (False, True):
                network = roads(range(-330, 331, 30))
                plan_obstacles(WorldSpec(seed=1, obstacle_mode=mode, safe_lava=safe), network)
                obs = verify_obstacles(network)
                names = [o["template_id"] for o in obs if o["kind"] == "jump"]
                pool = set(TEMPLATES["jump"]) - ({"lava_trench"} if safe else set())
                self.assertEqual(set(names), pool)
                self.assertEqual(set(names[:len(pool)]), pool)
                self.assertTrue(all(gap_offsets(o) == (0,) for o in obs if gap_offsets(o)))
                if safe:
                    self.assertFalse(any("minecraft:lava" in s for o in obs for s in o["block_states"]))

    def test_reserved_site_still_has_a_solid_jump(self):
        for mode in ("jump", "mixed"):
            network = roads(range(-330, 331, 30))
            protected = copy.deepcopy(network)
            spec = WorldSpec(seed=1, obstacle_mode=mode)
            plan_obstacles(spec, network)
            obstacles = verify_obstacles(network)
            props = [dict(footprint_xz=dict(min=[0, z+2], max=[1, z+3]))
                     for _, _, z in (o["center"] for o in obstacles)]
            plan_obstacles(spec, protected, props)
            actual = verify_obstacles(protected)
            self.assertTrue(any(map(gap_offsets, obstacles)))
            self.assertFalse(any(map(gap_offsets, actual)))
            self.assertEqual([(o["center"], o["kind"]) for o in actual],
                             [(o["center"], o["kind"]) for o in obstacles])

    def test_protected_verge_defers_gaps_to_clear_sites(self):
        network = roads(range(-90, 91, 30))
        building = dict(footprint_xz=dict(min=[0, -58], max=[1, -57]))
        plan_obstacles(WorldSpec(seed=1, obstacle_mode="jump"), network, [building])
        first, second, third, *_ = verify_obstacles(network)
        self.assertFalse(gap_offsets(first))
        self.assertEqual({second["template_id"], third["template_id"]}, {"road_pit", "lava_trench"})

    def test_directional_blocks_and_tall_decorations(self):
        for axis, cross, facing in (("x", "z", "east"), ("z", "x", "south")):
            post = template_fields([0, 5, 0], axis, "bypass", "scarecrow")
            self.assertEqual(post["blocks"][-1], [0, 7, 0])
            self.assertEqual(post["block_states"][1], f"minecraft:carved_pumpkin[facing={facing}]")
            logs = template_fields([0, 5, 0], axis, "jump", "log_row")
            self.assertEqual(logs["block_states"], [f"minecraft:spruce_log[axis={a}]" for a in (axis, cross, axis)])
            self.assertEqual(logs["blocks"][0], [0, 5, -1] if axis == "x" else [-1, 5, 0])

    def test_dedicated_gap_modes_still_select_only_the_requested_templates(self):
        for mode, ids in (("pit", ["road_pit"] * 2), ("lava", ["lava_trench"] * 2),
                          ("gaps", ["road_pit", "lava_trench"])):
            spec = WorldSpec(seed=33, obstacle_mode=mode, obstacle_density=.5)
            original, replay = roads(), roads()
            plan_obstacles(spec, original)
            plan_obstacles(spec, replay)
            self.assertEqual(original, replay)
            items = verify_obstacles(original)
            self.assertEqual([item["template_id"] for item in items], ids)
            self.assertTrue(all(item["kind"] == "jump" for item in items))
            original["obstacle_mode"] = "jump"
            self.assertEqual(verify_obstacles(original), items)
            original["obstacle_mode"] = "bypass"
            with self.assertRaises(ValueError):
                verify_obstacles(original)
        with self.assertRaisesRegex(ValueError, "suitable main road"):
            plan_obstacles(WorldSpec(obstacle_mode="gaps"), roads([0]))
        for mode in ("lava", "gaps"):
            with self.assertRaisesRegex(ValueError, "safe_lava"):
                WorldSpec(obstacle_mode=mode, safe_lava=True)
        self.assertFalse(gap_offsets({"kind": "jump"}))

    def test_gap_footprints_preserve_lips_and_bedrock(self):
        for axis in ("x", "z"):
            for template, offsets, surface in (("road_pit", (0,), "minecraft:air"),
                                                ("lava_trench", (0,), "minecraft:lava[level=0]")):
                ob = template_fields([0, 5, 0], axis, "jump", template)
                self.assertEqual(gap_offsets(ob), offsets)
                cells = {(x, y, z) if axis == "x" else (z, y, x): state
                         for (x, y, z), state in obstacle_blocks(ob)}
                self.assertEqual(len(cells), len(ob["blocks"]))
                self.assertTrue(all(0 < y <= 4 for _, y, _ in cells))
                self.assertEqual({p for p in cells if p[1] == 4},
                                 {(0, 4, side) for side in (-1, 0, 1)})
                for t in offsets:
                    for side in (-1, 0, 1):
                        self.assertEqual(cells[t, 4, side], surface)
                        if template == "road_pit":
                            self.assertTrue(all(cells[t, y, side] == "minecraft:air" for y in (1, 2, 3)))
                        else:
                            self.assertEqual(cells[t, 3, side], "minecraft:polished_blackstone_bricks")
                for lip in (min(offsets)-1, max(offsets)+1):
                    self.assertTrue(all((lip, 4, side) not in cells for side in (-1, 0, 1)))

    def test_legacy_gaps_keep_their_original_width_and_rims(self):
        from obstacles import _gap_fields
        network = roads([-20, 20])
        plan_obstacles(WorldSpec(obstacle_mode="gaps"), network)
        for ob in network["obstacles"]:
            ob.update(_gap_fields(ob["center"], ob["axis"], ob["template_id"], legacy=True))
        pit, lava = verify_obstacles(network)
        self.assertEqual(gap_offsets(pit), (0, 1))
        self.assertEqual(gap_offsets(lava), (-1, 0, 1))
        lava["block_states"][-1] = "minecraft:grass_block[snowy=false]"
        with self.assertRaisesRegex(ValueError, "material or shape"):
            verify_obstacles(network)

    def test_gap_verges_avoid_props(self):
        network = roads([-30, 0, 30])
        buildings = [{"footprint_xz": {"min": [0, 2], "max": [0, 3]}}]
        plan_obstacles(WorldSpec(obstacle_mode="gaps"), network, buildings)
        self.assertEqual([ob["center"][2] for ob in verify_obstacles(network)], [-30, 30])

    @unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").exists(), "requires template library")
    def test_gap_carving_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plain, gaps = root / "plain", root / "gaps"
            generate_world(WorldSpec(plain, seed=42, building_count=5))
            generate_world(WorldSpec(gaps, seed=42, building_count=5, obstacle_mode="gaps"))
            records = json.loads((gaps / "manifest.json").read_bytes())["road_network"]["obstacles"]
            with np.load(plain / "voxels.npz") as before, np.load(gaps / "voxels.npz") as after:
                changed = np.argwhere(before["grid"] != after["grid"]) + after["origin"]
                self.assertEqual(set(map(tuple, changed)), {tuple(p) for ob in records for p in ob["blocks"]})
                data = dict(after)
            grid, ids = data["grid"], data["palette"].tolist()
            for ob in records:
                for p, state in obstacle_blocks(ob):
                    self.assertEqual(ids[grid[tuple(p - data["origin"])]], state)
                x, y, z = ob["center"] - data["origin"]
                for s in (-2, 2):
                    verge = (x, y-1, z+s) if ob["axis"] == "x" else (x+s, y-1, z)
                    value = grid[verge]
                    self.assertEqual(ids[value], json.loads((gaps / "manifest.json").read_bytes())
                                     ["world"]["superflat_layers"][-1]["block"])
                    grid[verge] = ids.index("minecraft:smooth_stone")
                    np.savez_compressed(gaps / "voxels.npz", **data)
                    with self.assertRaisesRegex(ValueError, "expected ground beside the gap"):
                        verify_generated_map(gaps)
                    grid[verge] = value
            for template in ("road_pit", "lava_trench"):
                ob = next(o for o in records if o["template_id"] == template)
                x, y, z = ob["center"] - data["origin"]
                pos = (x, y-1, z)
                original = grid[pos]
                grid[pos] = ids.index("minecraft:bedrock")
                np.savez_compressed(gaps / "voxels.npz", **data)
                with self.assertRaisesRegex(ValueError, "obstacle voxel mismatch"):
                    verify_generated_map(gaps)
                grid[pos] = original
            # No exemption for a hole at an unmarked road position.
            x, y, z = records[0]["center"] - data["origin"]
            x, z = (x-3, z) if records[0]["axis"] == "x" else (x, z-3)
            grid[x, y-1, z] = ids.index("minecraft:air")
            np.savez_compressed(gaps / "voxels.npz", **data)
            with self.assertRaisesRegex(ValueError, "road voxel mismatch"):
                verify_generated_map(gaps)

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
            with self.assertRaisesRegex(ValueError, "unlisted obstacle|road voxel mismatch"):
                verify_generated_map(mixed)
            path.write_bytes(original)
            pos = tuple(records[0]["center"] - data["origin"])
            data["grid"][pos] = data["palette"].tolist().index("minecraft:bedrock")
            np.savez_compressed(mixed / "voxels.npz", **data)
            with self.assertRaisesRegex(ValueError, "obstacle voxel mismatch"):
                verify_generated_map(mixed)
