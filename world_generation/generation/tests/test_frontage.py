"""Regression checks on the reviewed entrance paths, including rotated lots."""

import json
import random
import unittest
from copy import deepcopy

import numpy as np

from frontage import (CENTERED_DOORS, CHIMNEY, DOOR_PATHS, FRONTAGES, GRANARY,
                      STONE_MILL, checked_frontage)
from generation import WorldSpec
from generation.canvas import build_canvas
from generation.geometry import rotate_pos
from generation.layout import layout, local_entrances
from generation.sampler import Pick, templates_for_generation
from utils.config import DEFAULT_OUTPUT


@unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").exists(), "requires template library")
class FrontageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        index = json.loads((DEFAULT_OUTPUT / "worldgen_templates.json").read_bytes())
        cls.records = {r["template_id"]: r for r in templates_for_generation(index)}

    def place(self, tid, seed):
        record = self.records[tid]
        spec = WorldSpec("unused", seed=seed, building_count=1, style=record["style"],
                         topology="plaza_grid", road_block="minecraft:smooth_stone")
        buildings, roads, _ = layout(spec, spec.topology, [Pick(record, 0)], random.Random(seed))
        return spec, buildings[0], roads

    def orientations(self, tid):
        # Grid placements depend on footprint size. Exercise each rotation once.
        seen = set()
        for seed in range(32):
            spec, building, roads = self.place(tid, seed)
            if building["rotation"] not in seen:
                seen.add(building["rotation"])
                yield seed, spec, building, roads
                if len(seen) == 4:
                    return

    def test_reviewed_paths_and_clearance(self):
        self.assertEqual(len(FRONTAGES), 38)
        for tid, profile in FRONTAGES.items():
            record = self.records[tid]
            self.assertEqual(tuple(record["size"]), profile.size)
            rotations = set()
            for seed, spec, building, roads in self.orientations(tid):
                with self.subTest(template=tid, seed=seed):
                    angle = building["rotation"]
                    rotations.add(angle)
                    spur = checked_frontage(building, {s["segment_id"]: s for s in roads["segments"]})
                    end = building["entrances"][0]["approach_world_pos"]
                    self.assertEqual(end, spur["centerline"][1])
                    self.assertEqual(end, next(n["world_pos"] for n in roads["nodes"]
                                               if n["node_id"] == spur["to_node"]))
                    canvas = build_canvas(spec, [building], roads, [record])
                    (x, z), (xx, zz) = spur["bbox_xz"]["min"], spur["bbox_xz"]["max"]
                    ox, _, oz = canvas.origin
                    strip = canvas.grid[x-ox:xx-ox+1, spec.surface_y:spec.surface_y+3, z-oz:zz-oz+1]
                    self.assertTrue((strip[:, 0] == canvas.palette.index(spec.road_block)).all())
                    self.assertFalse(strip[:, 1:].any())

                    def block(u, v, w):
                        xyz = rotate_pos((u, v, w), record["size"], angle)
                        i, j, k = np.add(building["origin"], xyz) - canvas.origin
                        return canvas.palette[canvas.grid[i, j, k]]

                    # The third column and any separate townhouse paths use the local ground.
                    u, y, w = record["entrances"][0]["connector_positions"][0]
                    for row in range(profile.depth):
                        values = [block(i, y-1, w-row) for i in range(u-1, u+2)]
                        paved = 2 if row < building["approach_inset"] else 0
                        self.assertEqual(values.count(spec.road_block), paved)
                        self.assertEqual(values.count(canvas.ground), 3-paved)
                    if tid.endswith("_townhouse"):
                        sides = (13,) if tid.endswith("twin_townhouse") else (3, 17)
                        for centre in sides:
                            self.assertTrue(all(block(i, y-1, w-j) == canvas.ground
                                                for i in range(centre-1, centre+2) for j in range(3)))
                    if tid == STONE_MILL:
                        self.assertEqual(block(8, 2, 13), "minecraft:polished_andesite")
                    if tid == CHIMNEY:
                        self.assertEqual(block(5, 0, 11), "minecraft:polished_blackstone_bricks")
                        self.assertEqual(block(6, 0, 10), "minecraft:stone_bricks")
                        self.assertEqual(block(6, 0, 9), "minecraft:stone")
                    if profile.door:
                        self.assertTrue(block(u, y, w-2).startswith("minecraft:spruce_door["))
            self.assertEqual(rotations, {0, 90, 180, 270}, tid)

    def test_spurs_center_on_primary_doors_without_moving_steps(self):
        self.assertEqual(len(CENTERED_DOORS), 29)
        for tid in sorted(CENTERED_DOORS):
            record = self.records[tid]
            original = deepcopy(record["entrances"])
            entries, primary = local_entrances(Pick(record, 0))
            expected = deepcopy(original)
            main = expected[primary]
            across = 0 if main["outdoor_facing"] in ("north", "south") else 2
            main["connector_positions"][0][across] = main["door_positions"][0][across]
            self.assertEqual(entries, expected, tid)
            rotations = set()
            for seed, _, building, roads in self.orientations(tid):
                with self.subTest(template=tid, seed=seed):
                    rotations.add(building["rotation"])
                    entry, = (e for e in building["entrances"] if e["is_primary"])
                    door, = entry["door_world_positions"]
                    spur, = (s for s in roads["segments"]
                             if s["segment_id"] == entry["connected_road_segment_id"])
                    start, end = spur["centerline"]
                    self.assertEqual(end, entry["approach_world_pos"])
                    lateral = 0 if start[0] == end[0] else 2
                    self.assertEqual(start[lateral], door[lateral])
                    self.assertEqual(end[lateral], door[lateral])
            self.assertEqual(rotations, {0, 90, 180, 270}, tid)
            self.assertEqual(record["entrances"], original, tid)

    def test_narrow_gates_end_immediately_outside_a_real_door(self):
        self.assertEqual(len(DOOR_PATHS), 20)
        for tid in DOOR_PATHS:
            record = self.records[tid]
            entries = deepcopy(record["entrances"])
            rotations = set()
            for seed, spec, b, roads in self.orientations(tid):
                with self.subTest(template=tid, seed=seed):
                    rotations.add(b["rotation"])
                    entry, = b["entrances"]
                    segments = {s["segment_id"]: s for s in roads["segments"]}
                    spur = checked_frontage(b, segments)
                    self.assertEqual(entry["approach_world_pos"], next(
                        n["world_pos"] for n in roads["nodes"] if n["node_id"] == spur["to_node"]))
                    canvas = build_canvas(spec, [b], roads, [record])
                    ox, _, oz = canvas.origin
                    x, y, z = entry["world_pos"]
                    state = canvas.palette[canvas.grid[x-ox, y, z-oz]]
                    self.assertIn("_door[", state)
                    self.assertIn("half=lower", state)
                    (ax, _, az), (ex, _, ez) = spur["centerline"]
                    self.assertEqual(abs(x-ex) + abs(z-ez), 1)
                    for px, pz in spur["cells_xz"]:
                        col = canvas.grid[px-ox, y-1:y+2, pz-oz]
                        self.assertEqual(canvas.palette[col[0]], spec.road_block)
                        self.assertFalse(col[1:].any())
                    (u, v), (s, t) = b["footprint_xz"]["min"], b["footprint_xz"]["max"]
                    inside = {(px, pz) for px, pz in spur["cells_xz"] if u <= px <= s and v <= pz <= t}
                    depth = b["approach_inset"]
                    self.assertEqual(inside, {(x+(ex-x)*i, z+(ez-z)*i) for i in range(1, depth+1)})
                    self.assertEqual(len(spur["cells_xz"])-depth, 2*(abs(ax-x)+abs(az-z)-depth))
                    spur["cells_xz"].pop()
                    with self.assertRaises(ValueError):
                        checked_frontage(b, segments)
            self.assertEqual(rotations, {0, 90, 180, 270}, tid)
            self.assertEqual(record["entrances"], entries)

    def test_only_audited_paths_are_removed_at_secondary_doors_and_gates(self):
        cases = {
            "savanna/houses/savanna_fletcher_house_1": ((7, 0, 6), (7, 1, 5), "acacia_door"),
            "plains/houses/plains_library_2": ((0, 0, 5), (0, 1, 4), "oak_fence"),
            "savanna/houses/savanna_tannery_1": ((7, 0, 5), (6, 1, 3), "acacia_fence"),
            "taiga/houses/taiga_weaponsmith_1": ((1, 0, 1), (2, 1, 1), "grindstone"),
        }
        for name, (side, decor, kind) in cases.items():
            tid = "minecraft:village/" + name
            record = self.records[tid]
            spec, b, roads = self.place(tid, 0)
            canvas = build_canvas(spec, [b], roads, [record])

            def block(pos):
                local = rotate_pos(pos, record["size"], b["rotation"])
                index = np.add(b["origin"], local) - canvas.origin
                return canvas.palette[canvas.grid[tuple(index)]]

            self.assertEqual(block(side), canvas.ground)
            self.assertTrue(block(decor).startswith("minecraft:" + kind))

    def test_legacy_and_invalid_crossings(self):
        for tid in (GRANARY, STONE_MILL, CHIMNEY):
            _, building, roads = self.place(tid, 0)
            segments = {s["segment_id"]: s for s in roads["segments"]}
            old = deepcopy(building)
            del old["approach_inset"]
            self.assertIsNone(checked_frontage(old, segments))
            for key, value in (("approach_inset", 20), ("template_id", "outside-the-list")):
                with self.assertRaises(ValueError):
                    checked_frontage(dict(building, **{key: value}), segments)
            spur = checked_frontage(building, segments)
            spur["bbox_xz"]["min"][0] -= 1
            with self.assertRaises(ValueError):
                checked_frontage(building, segments)
