"""Regression tests for exported Java 1.16.5 dynamic obstacle controls."""
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import nbtlib as nb

from generation.anvil_exporter import write_level
from generation.dynamic_pack import PACK, _files, _parts, install, verify_pack


def sites(axis):
    return [dict(id=f"dynamic_{n:03d}", center=[-60+25*n, 7, -19], axis=axis, kind=k,
                 period_ticks=100 if n == 1 else 132, initial_phase=16*n)
            for n, k in enumerate(("rising_pillar", "pendulum", "minecart", "rising_gate"), 1)]


def commands(files, path):
    return files[f"data/{PACK}/functions/{path}.mcfunction"].decode().splitlines()


class DynamicPackTests(unittest.TestCase):
    def test_install_and_verify(self):
        with TemporaryDirectory() as temp:
            outputs = []
            for idx in range(2):
                world = Path(temp) / str(idx)
                world.mkdir()
                level = world / "level.dat"
                write_level(level, SimpleNamespace(surface_y=6, seed=9), (1, 7, 3))
                original = level.read_bytes()
                install(world, [])
                verify_pack(world, [])
                self.assertEqual(original, level.read_bytes())
                self.assertFalse((world/"datapacks").exists())
                install(world, sites("x"))
                verify_pack(world, sites("x"))
                outputs.append(level.read_bytes())
                packs = nb.load(level)["Data"]["DataPacks"]
                self.assertEqual(packs["Enabled"], ["vanilla", f"file/{PACK}"])
                self.assertFalse(packs["Disabled"])
                with self.assertRaises(ValueError):
                    verify_pack(world, [])
                with self.assertRaises(ValueError):
                    verify_pack(world, sites("z"))
                hook = world / "datapacks" / PACK / "data" / PACK / "functions" / "tick.mcfunction"
                hook.write_text("invalid", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "tick.mcfunction"):
                    verify_pack(world, sites("x"))
            self.assertEqual(*outputs)

    def test_export_closure_and_phases(self):
        for axis in ("x", "z"):
            obstacles = sites(axis)
            files = _files(obstacles)
            for content in files.values():
                for name in re.findall(r"function mcvln_dynamic:([a-z0-9_/]+)", content.decode()):
                    self.assertIn(f"data/{PACK}/functions/{name}.mcfunction", files)
            for ob in obstacles:
                name = ob["id"]
                phase = ob["initial_phase"]
                reset = commands(files, f"{name}/reset")
                self.assertEqual(reset[0], f"scoreboard players set #{name} mcvln_tick {phase}")
                if ob["kind"] in ("rising_pillar", "rising_gate"):
                    self.assertIn("unless entity @a[", commands(files, f"{name}/draw")[-1])
                if ob["kind"] == "rising_gate":
                    links = "north=true,south=true" if axis == "x" else "east=true,west=true"
                    for blocked in range(4):
                        lines = commands(files, f"{name}/h{blocked}")
                        self.assertTrue(lines[0].endswith("minecraft:air"))
                        self.assertEqual(int(lines[0].split()[5]), 9)
                        lamp = "redstone_torch[lit=true]" if blocked else "soul_torch"
                        self.assertEqual(sum(s.endswith(lamp) for s in lines), 2)
                        self.assertFalse(any("glass" in s for s in lines))
                        if blocked:
                            self.assertEqual(len(lines), 4)
                            expected = lines[0].split()
                            expected[2] = str(10-blocked)
                            expected[-1] = f"minecraft:iron_bars[{links}]"
                            self.assertEqual(lines[1].split(), expected)
                        else:
                            self.assertEqual(len(lines), 3)
                    self.assertTrue(commands(files, f"{name}/open")[0].endswith(" 64"))
                    self.assertTrue(commands(files, f"{name}/closed")[0].endswith(" 0"))
                    continue
                if ob["kind"] == "rising_pillar":
                    cap = "minecraft:chiseled_stone_bricks"
                    for height in range(4):
                        fills = commands(files, f"{name}/h{height}")
                        self.assertEqual(len(fills), 4)
                        self.assertTrue(fills[height].endswith(cap))
                        self.assertEqual(int(fills[height].split()[2]), 6+height)
                        self.assertTrue(all(s.endswith("minecraft:air") for s in fills[height+1:]))
                    continue
                init = commands(files, f"{name}/init")
                summons = [s for s in init if "run summon" in s]
                self.assertEqual(len(summons), 16 if ob["kind"] == "pendulum" else 1)
                self.assertTrue(all("unless entity @e[type=minecraft:" in s and f"dx_{name}_" in s
                                    for s in summons))
                draw = commands(files, f"{name}/draw")
                phase_map = [s.split(" matches ")[1].split()[0] for s in draw if "/pose/" in s]
                self.assertEqual(list(map(int, phase_map)), list(range(132)))
                x, y, z = ob["center"]
                hits = commands(files, f"{name}/contact")
                for sign in (-1, 1):
                    dx, dz = (3*sign, 0) if axis == "x" else (0, 3*sign)
                    self.assertTrue(any(line.endswith(f"tp @s {x+.5+dx:.4f} {y} {z+.5+dz:.4f}")
                                        for line in hits))

    def test_center_collision_and_return_trip_symmetry(self):
        for ob in sites("z")[1:3]:
            for tick in range(132):
                first = list(_parts(ob, tick))
                mirror = list(_parts(ob, 132-tick))
                self.assertEqual(len(first), len(mirror))
                for (a, _, p), (b, _, q) in zip(first, mirror):
                    self.assertEqual(a, b)
                    self.assertLess(math.dist(p, q), 1e-10)
                u, h, _ = first[-1][2]
                if tick in (0, 66):
                    self.assertGreater(abs(u), 2.5)
                if tick in (33, 99):
                    self.assertAlmostEqual(u, 0)
                    self.assertLess(h, 1.8)

    def test_full_gate_cycle_and_track_chunk_guards(self):
        for axis in ("x", "z"):
            obstacles = sites(axis)
            files = _files(obstacles)
            phase = [0] * 132
            for cmd in commands(files, "dynamic_004/draw"):
                match = re.search(r" matches (\d+)\.\.(\d+) run scoreboard players set .* (\d+)$", cmd)
                if match:
                    lo, hi, blocked = map(int, match.groups())
                    phase[lo:hi+1] = [blocked] * (hi-lo+1)
            self.assertEqual(phase, [3]*56 + [2]*4 + [1]*4 + [0]*44 + [1]*4 + [2]*4 + [3]*16)
            x, _, z = obstacles[2]["center"]
            load = commands(files, "dynamic_003/reset")[-1]
            for i in (-6, 6):
                for j in (-1, 1):
                    dx, dz = (j, i) if axis == "x" else (i, j)
                    self.assertIn(f"if block {x+dx} 0 {z+dz} minecraft:bedrock", load)

    def test_minecart_only_rails_and_end_buffers(self):
        for axis in ("x", "z"):
            obstacles = sites(axis)
            init = commands(_files(obstacles), "dynamic_003/init")
            blocks = [s.split() for s in init if s.startswith("setblock ")]
            x, y, z = obstacles[2]["center"]
            track = {}
            for _, bx, by, bz, state in blocks:
                dx, dz = int(bx)-x, int(bz)-z
                along, across = (dx, dz) if axis == "x" else (dz, dx)
                self.assertEqual(along, 0)
                track[across, int(by)-y] = state
            shape = "north_south" if axis == "x" else "east_west"
            expected = {(i, 0): f"minecraft:rail[shape={shape}]" for i in range(-5, 6)}
            for end in (-6, 6):
                expected[end, 0] = "minecraft:polished_blackstone_bricks"
                expected[end, 1] = "minecraft:red_concrete"
            self.assertEqual(track, expected)

    def test_duplicate_or_untrusted_site_ids_rejected(self):
        ob = sites("x")[0]
        with self.assertRaises(ValueError):
            _files([ob, ob])
        for value in ("../../escape", "", "dynamic_01/extra"):
            with self.assertRaises(ValueError):
                _files([dict(ob, id=value)])
