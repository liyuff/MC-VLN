"""Standalone and remote gates: physical controls, circuitry, file export and replay."""
import argparse
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from generation import WorldSpec, generate_world, verify_generated_map
from generation.geometry import road_box
from generation.interactions import CARDINAL, KINDS, REMOTE, plan_interactions
from generation.spec import add_generate_args, from_args
from utils.config import DEFAULT_OUTPUT


def roads(axis="z"):
    network = dict(segments=[], nodes=[])
    for i in range(7):
        line = [[20*i, 5, -12], [20*i, 5, 12]]
        if axis == "x":
            line = [p[::-1] for p in line]
        network["nodes"].extend(dict(world_pos=p) for p in line)
        box = road_box(line[0][::2], line[1][::2], axis, 3)
        network["segments"].append(dict(segment_id=str(i), kind="main", width=3,
                                        axis=axis, centerline=line, bbox_xz=box))
    return network


class GateTests(unittest.TestCase):
    def test_master_switch_cli_and_python(self):
        parser = argparse.ArgumentParser()
        add_generate_args(parser)

        def spec(*args):
            return from_args(parser.parse_args(args))

        self.assertEqual(spec().interaction_types, ())
        self.assertEqual(spec("--interaction-mode", "on").interaction_types, KINDS)
        self.assertEqual(spec("--interaction-mode", "on").max_trigger_distance, 5)
        self.assertEqual(spec("--interaction-mode", "on", "--max-trigger-distance", "12").max_trigger_distance, 12)
        for invalid in (True, 1, 5.1, "8"):
            with self.assertRaisesRegex(ValueError, "max_trigger_distance"):
                WorldSpec(interaction_mode="on", max_trigger_distance=invalid)
        auto = spec("--interaction-types", "button", "--button-side", "right")
        self.assertEqual((auto.interaction_types, auto.button_side), (("button",), "right"))
        selected = spec("--interaction-mode", "on", "--interaction-types", "pressure_plate")
        self.assertEqual(selected.interaction_types, ("pressure_plate",))
        off = spec("--interaction-types", "button", "--button-side", "left", "--interaction-mode", "off")
        self.assertEqual((off.interaction_types, off.button_side), ((), "random"))
        self.assertEqual(WorldSpec(interaction_mode="on").interaction_types, KINDS)
        self.assertEqual(WorldSpec(interaction_mode=None, interaction_types="button").interaction_types,
                         ("button",))
        with self.assertRaisesRegex(ValueError, "interaction_mode"):
            WorldSpec(interaction_mode="sometimes")

    def test_compact_posts_and_bottom_slab_lintel(self):
        for axis, dx, dz in (("x", 1, 0), ("z", 0, 1)):
            for gate in plan_interactions(17, KINDS, "random", [], roads(axis)):
                x, y, z = gate["center"]
                blocks = dict(zip(map(tuple, gate["blocks"]), gate["block_states"], strict=True))
                frame = {(x+side*dz, y+h, z-side*dx) for side in (-1, 0, 1) for h in range(3)}
                controls = {tuple(p) for p in gate["buttons"]}
                near_door = {p for p in blocks if p[1] >= y and abs(p[0]-x) <= 1 and abs(p[2]-z) <= 1}
                self.assertEqual(near_door, frame | controls)
                for side in (-1, 0, 1):
                    self.assertEqual(blocks[x+side*dz, y+2, z-side*dx],
                                     "minecraft:spruce_slab[type=bottom,waterlogged=false]")

    def test_defaults_and_explicit_types(self):
        self.assertEqual(WorldSpec().interaction_types, ())
        self.assertEqual(plan_interactions(7, (), "random", [], roads()), [])
        self.assertEqual(WorldSpec(interaction_types="wooden_door, pressure_plate,button,lever").interaction_types,
                         KINDS)
        self.assertEqual(WorldSpec(interaction_types=["button"], button_side="right").interaction_types,
                         ("button",))
        for options in (dict(interaction_types="button,button"), dict(interaction_types="button,"),
                        dict(interaction_types=["piston"]), dict(button_side="front"),
                        dict(interaction_types="pressure_plate", button_side="left")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                WorldSpec(**options)

    def test_bidirectional_controls_both_axes_and_sides(self):
        for axis, dx, dz in (("x",1,0), ("z",0,1)):
            for side, sign in (("left",1),("right",-1)):
                with self.subTest(axis=axis, side=side):
                    local_types = ("wooden_door", "button")
                    gates = plan_interactions(0, local_types, side, [], roads(axis))
                    self.assertEqual({g["kind"] for g in gates}, set(local_types))
                    for g in gates:
                        x,y,z = g["center"]
                        blocks = dict(zip(map(tuple,g["blocks"]),g["block_states"]))
                        self.assertEqual(len(blocks),len(g["blocks"]))
                        self.assertNotIn("redstone_lamp",str(blocks))
                        door = "oak_door" if g["kind"]=="wooden_door" else "iron_door"
                        for i, half in enumerate(("lower","upper")):
                            state = blocks[x,y+i,z]
                            self.assertIn(door, state)
                            self.assertIn("half="+half,state)
                            self.assertIn("open=false",state)
                            for shoulder in (-1,1):
                                self.assertIn((x+shoulder*dz,y+i,z-shoulder*dx),blocks)
                        for facing, turn in ((1,"west" if dx else "north"),(-1,"east" if dx else "south")):
                            a,c = x-facing*dx,z-facing*dz
                            self.assertNotIn((a,y,c),blocks)
                            self.assertNotIn((a,y+1,c),blocks)
                            if g["kind"]=="button":
                                bx,bz = a+sign*facing*dz,c-sign*facing*dx
                                self.assertIn([bx,y+1,bz],g["buttons"])
                                self.assertIn("facing="+turn,blocks[bx,y+1,bz])
                                self.assertEqual(blocks[bx+facing*dx,y+1,bz+facing*dz],
                                                 "minecraft:yellow_terracotta")

    def test_remote_sites_and_real_redstone(self):
        offsets, distances, headings = set(), set(), set()
        for axis in ("x", "z"):
            for kind in REMOTE:
                for seed in range(12):
                    gates = plan_interactions(seed, (kind,), "random", [], roads(axis))
                    self.assertEqual({g["kind"] for g in gates}, {kind})
                    for gate in gates:
                        cx, y, cz = gate["center"]
                        tx, ty, tz = gate["trigger"]
                        dx, dz = gate["trigger_direction"]
                        headings.add((dx, dz))
                        delta = (cx-tx)*dx + (cz-tz)*dz
                        offset = (tx-cx)*dz - (tz-cz)*dx
                        offsets.add(offset)
                        distances.add(delta)
                        self.assertEqual(ty, y+int(kind == "lever"))
                        ux, uz = (dz, -dx) if offset > 0 else (-dz, dx)
                        blocks = dict(zip(map(tuple, gate["blocks"]), gate["block_states"], strict=True))
                        self.assertEqual(len(blocks), len(gate["blocks"]))
                        self.assertEqual(sum("pressure_plate[" in b or "lever[" in b
                                             for b in blocks.values()), 1)
                        self.assertFalse(gate["buttons"])
                        self.assertEqual(gate["plates"], [gate["trigger"]] if kind == "pressure_plate" else [])
                        for i in range(1, abs(offset)+1):
                            self.assertNotIn((tx-i*ux, y, tz-i*uz), blocks)
                            self.assertNotIn((tx-i*ux, y+1, tz-i*uz), blocks)
                        if kind == "lever":
                            self.assertEqual(blocks[tx, y, tz], "minecraft:observer[facing=up,powered=false]")
                            self.assertEqual(blocks[tx, ty, tz],
                                             f"minecraft:lever[face=wall,facing={CARDINAL[-ux, -uz]},powered=false]")
                        else:
                            self.assertEqual(blocks[tx, y, tz], "minecraft:stone_pressure_plate[powered=false]")
                        self.assertIn("redstone_wire", blocks[tx, y-2, tz])
                        self.assertIn("power=0", blocks[tx, y-2, tz])
                        self.assertEqual(blocks[cx, y-2, cz],
                                         f"minecraft:redstone_wall_torch[facing={CARDINAL[dx, dz]},lit=false]")
                        repeaters = [v for v in blocks.values() if "repeater[" in v]
                        self.assertEqual(len(repeaters), 2 + int(delta < 5))
                        if delta < 5:
                            self.assertIn("repeater[", blocks[cx-4*dx+ux, y-2, cz-4*dz+uz])
                            for step in range(delta, 6):
                                self.assertIn("redstone_wire", blocks[cx-step*dx+2*ux, y-2, cz-step*dz+2*uz])
                        self.assertEqual(sum("powered=true" in v for v in repeaters), 1)
                        self.assertEqual(sum("redstone_wall_torch" in v for v in blocks.values()), 2)
                        self.assertFalse(any(h != y-2 and ("redstone_" in v or "repeater[" in v)
                                             for (_, h, _), v in blocks.items()))
        self.assertEqual(offsets, {-2, 2})
        self.assertEqual(distances, {2, 3, 4, 5})
        self.assertEqual(headings, set(CARDINAL))

    def test_control_positions_are_bounded_independent_and_reproducible(self):
        network = roads()
        for seg in network["segments"]:
            a, b = seg["centerline"]
            a[2], b[2] = -45, 45
            seg["bbox_xz"] = road_box(a[::2], b[::2], "z", 3)
        for maximum in (2, 5, 12, 35, 10**8):
            observed = set()
            for seed in range(28):
                controls = [plan_interactions(seed, (kind,), "random", [], network,
                                              max_trigger_distance=maximum) for kind in REMOTE]
                for plate, lever in zip(*controls, strict=True):
                    self.assertEqual(plate["trigger"][::2], lever["trigger"][::2])
                    self.assertEqual(plate["trigger_direction"], lever["trigger_direction"])
                    tx, _, tz = plate["trigger"]
                    cx, _, cz = plate["center"]
                    distance = abs(tz-cz)
                    observed.add(distance)
                    self.assertEqual(abs(tx-cx), 2)
                    self.assertTrue(2 <= distance <= min(maximum, 42))
                    if distance >= 18:
                        self.assertGreater(sum("repeater[" in s for s in plate["block_states"]), 2)
            self.assertIn(2, observed)
            if maximum > 5:
                self.assertGreater(max(observed), 8)
            else:
                self.assertEqual(observed, set(range(2, maximum+1)))

    def test_remote_controls_are_one_random_group(self):
        kinds = []
        for seed in range(60):
            gates = plan_interactions(seed, REMOTE, "random", [], roads())
            self.assertEqual(gates, plan_interactions(seed, REMOTE, "random", [], roads()))
            self.assertEqual(len(gates), 3)
            kinds.extend(g["kind"] for g in gates)
        self.assertTrue(.35 < kinds.count("lever") / len(kinds) < .65)

    def test_clearance_and_repeatability(self):
        network = roads()
        network["obstacles"] = [dict(road_segment_id="0",center=[0,5,0])]
        network["nodes"].append(dict(world_pos=[20,5,0]))
        network["segments"][2]["kind"]="spur"
        network["segments"][3]["axis"]="diag"
        buildings = [dict(worldgen_tier="prop", footprint_xz=dict(min=[82,-10],max=[84,10]))]
        original = copy.deepcopy(network)
        sites = plan_interactions(13,("button",),"random",buildings,network)
        self.assertEqual(sites,plan_interactions(13,("button",),"random",buildings,network))
        self.assertEqual(network,original)
        self.assertEqual({s["road_segment_id"] for s in sites},{"5","6"})
        with self.assertRaisesRegex(ValueError, "safe gate sites"):
            plan_interactions(13,KINDS,"random",buildings,network)

    @unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").is_file(), "requires template library")
    def test_standalone_save_and_tamper_detection(self):
        with TemporaryDirectory() as tmp:
            original, active=Path(tmp)/"original",Path(tmp)/"active"
            settings=dict(seed=620100, style="plains", building_count=36)
            generate_world(WorldSpec(original,**settings))
            receipt=generate_world(WorldSpec(active, interaction_mode="on", **settings))
            self.assertEqual(set(receipt["interaction_counts"]),set(KINDS))
            path=active/"manifest.json"
            pristine=path.read_bytes()
            data=json.loads(pristine)
            base=json.loads((original/"manifest.json").read_bytes())
            self.assertNotIn("interactions",base)
            self.assertFalse({"button_side", "interaction_mode", "interaction_types"}.intersection(base["spec"]))
            self.assertEqual(data["spec"]["interaction_mode"], "on")
            self.assertEqual(data["spec"]["min_trigger_distance"], 2)
            self.assertEqual(data["spec"]["max_trigger_distance"], 5)
            self.assertNotIn("min_trigger_distance", base["spec"])
            self.assertNotIn("max_trigger_distance", base["spec"])
            invalid = copy.deepcopy(data)
            invalid["spec"]["min_trigger_distance"] = 1
            path.write_text(json.dumps(invalid), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "min_trigger_distance"):
                verify_generated_map(active)
            invalid = copy.deepcopy(data)
            invalid["spec"]["max_trigger_distance"] = 1
            path.write_text(json.dumps(invalid), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "max_trigger_distance"):
                verify_generated_map(active)
            path.write_bytes(pristine)
            self.assertEqual(data["spec"]["interaction_types"], list(KINDS))
            # Preserve comparable camera runs when the master switch suppresses preset defaults.
            disabled = Path(tmp) / "disabled"
            generate_world(WorldSpec(disabled, interaction_mode="off", interaction_types=KINDS,
                                     button_side="right", **settings))
            self.assertEqual(base, json.loads((disabled / "manifest.json").read_bytes()))
            with np.load(original / "voxels.npz") as before, np.load(disabled / "voxels.npz") as after:
                np.testing.assert_array_equal(before["grid"], after["grid"])
            for key in ("road_network","buildings","world"):
                self.assertEqual(base[key],data[key])
            with np.load(original/"voxels.npz") as before, np.load(active/"voxels.npz") as after:
                changed=np.argwhere(before["grid"]!=after["grid"])+after["origin"]
                expected={tuple(p) for gate in data["interactions"] for p in gate["blocks"]}
                self.assertEqual(set(map(tuple,changed)),expected)
                vox=dict(after)
            gate=next(g for g in data["interactions"] if g["kind"]=="button")
            data["spec"]["interaction_mode"] = "off"
            path.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "unexpected interaction gates"):
                verify_generated_map(active)
            data["spec"]["interaction_mode"] = "on"
            gate["button_side"]="right" if gate["button_side"]=="left" else "left"
            path.write_text(json.dumps(data),encoding="utf8")
            with self.assertRaisesRegex(ValueError,"gate plan"):
                verify_generated_map(active)
            path.write_bytes(pristine)
            remote = next(g for g in data["interactions"] if g["kind"] in REMOTE)
            tx, _, tz = remote["trigger"]
            pos = tuple(np.array([tx, data["world"]["surface_y"]-2, tz])-vox["origin"])
            dirt = vox["grid"][pos]
            vox["grid"][pos] = 0
            np.savez_compressed(active / "voxels.npz", **vox)
            with self.assertRaisesRegex(ValueError, "missing support under remote circuit"):
                verify_generated_map(active)
            vox["grid"][pos] = dirt
            pos=tuple(np.array(gate["buttons"][0])-vox["origin"])
            vox["grid"][pos]=0
            np.savez_compressed(active/"voxels.npz",**vox)
            with self.assertRaisesRegex(ValueError,"gate voxel"):
                verify_generated_map(active)

    @unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").is_file(), "requires template library")
    def test_gates_keep_pits_and_lava_unchanged(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "gaps"
            generate_world(WorldSpec(root, seed=42, style="plains", road_geometry="diagonal",
                                     obstacle_mode="gaps", interaction_types="button", button_side="left"))
            data = json.loads((root / "manifest.json").read_bytes())
            obstacles = data["road_network"]["obstacles"]
            self.assertEqual({o["kind"] for o in obstacles}, {"jump"})
            self.assertEqual({o["template_id"] for o in obstacles}, {"road_pit", "lava_trench"})
            for gate in data["interactions"]:
                self.assertEqual((gate["kind"], gate["button_side"]), ("button", "left"))
                self.assertNotIn(gate["road_segment_id"], {o["road_segment_id"] for o in obstacles})
