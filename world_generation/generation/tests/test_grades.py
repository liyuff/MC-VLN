"""Geometry, saved blocks and failure paths for opt-in terrain layouts."""
from copy import deepcopy
from itertools import pairwise
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from grades import _profile, grade_plan, read_pavement, xz
from generation import WorldSpec, generate_world, verify_generated_map
from generation.forks import verify_forks
from generation.geometry import overlaps
from generation.layout import _landmark_views
from generation.terrain import SLAB, verified_base
from generation.verifier import _surface


class GradeRules(unittest.TestCase):
    def test_profiles_are_reversible_and_have_flat_landings(self):
        for length in range(12, 130):
            for margin, rate in ((2, 8), (3, 6)):
                for rise in range(1, min(5, (length-2*margin)//rate)+1):
                    forward = _profile(length, 1, 1+rise, margin)
                    self.assertEqual(forward, _profile(length, 1+rise, 1, margin)[::-1])
                    self.assertEqual(len(forward), length+1)
                    self.assertEqual(forward[:margin+1], [2]*(margin+1))
                    self.assertEqual(forward[-margin-1:], [2+2*rise]*(margin+1))
                    changes = [i for i, (a, b) in enumerate(pairwise(forward)) if a != b]
                    self.assertEqual(len(changes), 2*rise)
                    self.assertTrue(all(b-a >= rate//2 for a,b in pairwise(changes)))
        with self.assertRaisesRegex(ValueError, "too short"):
            _profile(8, 0, 3)

    def test_protected_streets_are_level(self):
        def segment(i):
            return dict(segment_id=str(i), axis="x", kind="main",
                        centerline=[[32*i, 5, 0], [32*i+32, 5, 0]],
                        bbox_xz={"min":[32*i,-1], "max":[32*i+32,1]})
        roads = dict(segments=[segment(i) for i in range(6)], obstacles=[dict(road_segment_id="0")])
        for mode in ("gentle", "rolling"):
            nodes, profiles, _ = grade_plan(roads, [0,5,0], mode, [dict(road_segment_id="1")],
                                             [dict(road_segment_id="2")])
            self.assertEqual(min(nodes.values()), 0)
            self.assertGreater(max(nodes.values()), 0)
            for sid in ("0", "1", "2"):
                self.assertEqual(set(profiles[sid]), {0})
            self.assertLessEqual(max(nodes.values()), 4 if mode == "gentle" else 5)
        with self.assertRaisesRegex(ValueError, "no usable grade"):
            grade_plan(dict(segments=[segment(0)], obstacles=roads["obstacles"]), [0,5,0], "gentle")

    def test_modes_and_limits(self):
        for options in (dict(terrain="steep"), dict(bridge_mode="dry"), dict(junction_mode="x"),
                        dict(landmark_set="unlisted"), dict(junction_mode="y", max_diagonal_roads=1),
                        dict(junction_mode="y", topology="multi_cluster"), dict(block_layout="ring", building_count=25)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                WorldSpec(**options)

    def test_clear_sightline_respects_orientation_and_classic_library(self):
        for axis in ("x","z"):
            for sign in (-1,1):
                def pt(x,z):
                    return [x*sign,z] if axis=="x" else [z,x*sign]
                ends = [pt(5,-6),pt(17,6)]
                bounds = dict(min=list(map(min, zip(*ends))), max=list(map(max, zip(*ends))))
                building = dict(footprint_xz=bounds, template_id="mcvln:local_landmarks/desert/draw_well")
                spurs = [((0,0),pt(4,0),axis,building)]
                views = list(_landmark_views(spurs))
                for z in (-12,12,0):
                    point = pt(3,z)
                    self.assertTrue(any(overlaps({"min":point,"max":point}, r) for r in views))
                far = pt(4,20)
                self.assertFalse(any(overlaps({"min":far,"max":far}, r) for r in views))
                building["template_id"] = "minecraft:village/desert/houses/desert_small_house_1"
                self.assertEqual(list(_landmark_views(spurs)), [])


class TerrainSave(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)/"snow"
        spec = WorldSpec(output_dir=cls.folder, seed=95304, style="snowy", building_count=36,
                         road_geometry="diagonal", template_reuse=0., terrain="rolling",
                         block_layout="irregular", junction_mode="y", bridge_mode="stream",
                         landmark_set="expanded")
        generate_world(spec)
        cls.manifest = json.loads((cls.folder/"manifest.json").read_bytes())
        cls.roads = cls.manifest["road_network"]
        cls.world = cls.manifest["world"]
        with np.load(cls.folder/"voxels.npz", allow_pickle=False) as data:
            cls.grid = data["grid"]
            cls.ids = {state:i for i,state in enumerate(data["palette"])}
            cls.origin = data["origin"]

    def test_saved_world_has_real_grades_and_connected_entrances(self):
        self.assertEqual(verify_generated_map(self.folder)["status"], "ok")
        pavement = read_pavement(self.manifest)
        self.assertGreater(max(pavement.values()), 2)
        pins = [b for b in self.manifest["buildings"] if b["entrances"]]
        self.assertTrue(any(b["origin"][1]+b["placement_ground_y"] > self.world["surface_y"] for b in pins))
        for b in pins:
            entry, = (e for e in b["entrances"] if e["is_primary"])
            approach = entry["approach_world_pos"]
            self.assertEqual(self.world["feet_y"] + pavement[xz(approach)]/2, approach[1])
        self.assertTrue(any(v%2 for v in pavement.values()))
        for (x,z), half in pavement.items():
            if half%2:
                i, y, k = (x, self.world["feet_y"]+half//2, z) - self.origin
                self.assertEqual(self.grid[i,y,k], self.ids[SLAB])
                self.assertFalse(self.grid[i,y+1:y+3,k].any())

    def test_three_exits_and_no_hidden_crossing(self):
        verify_forks(self.roads, True)
        forks = [n for n in self.roads["nodes"] if n.get("junction_type") == "y_fork"]
        self.assertTrue(forks)
        for hub in forks:
            incident = [s for s in self.roads["segments"] if hub["node_id"] in (s["from_node"], s["to_node"])]
            self.assertEqual(len(incident), 3)
            self.assertEqual(sum(s["axis"] == "diag" for s in incident), 2)
            self.assertTrue(all(len(set(s["grade_half_units"]))==1 for s in incident if s["axis"]=="diag"))
        broken = deepcopy(self.roads)
        broken["segments"].remove(next(s for s in broken["segments"] if s["segment_id"].startswith("road_fork_")))
        with self.assertRaisesRegex(ValueError, "two symmetric exits"):
            verify_forks(broken, True)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            verify_forks(self.roads, False)

    def test_forged_heights_are_rejected(self):
        self.assertEqual(read_pavement({"spec":{"terrain":"flat", "bridge_mode":"off"}}), {})
        with self.assertRaisesRegex(ValueError, "unexpected grade"):
            read_pavement({"road_network":{"segments":[{"grade_half_units":[1,0]}]}})
        for spec in ({"bridge_mode":"bogus"}, {"bridge_mode":"stream"}):
            with self.assertRaisesRegex(ValueError, "bridge option"):
                read_pavement({"spec":spec})
        for target in ("profile", "junction", "endpoint"):
            bad = deepcopy(self.manifest)
            roads = bad["road_network"]
            if target == "profile":
                roads["segments"][0]["grade_half_units"][0] += 1
            elif target == "junction":
                roads["nodes"][0]["world_pos"][1] += 1
            else:
                roads["segments"][0]["centerline"][0][1] += 1
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "incorrect"):
                read_pavement(bad)

    def test_bridge_and_slab_tampering(self):
        x, y, z = self.roads["bridge"]["center"]
        i, j, k = (x,y,z) - self.origin
        self.assertEqual(self.grid[i,j,k], self.ids["minecraft:stone_bricks"])
        self.assertEqual(self.grid[i,j-1,k], self.ids["minecraft:water[level=0]"])
        for pos, error in (((i,j,k), "bridge voxel"), (tuple(np.argwhere(self.grid == self.ids[SLAB])[0]),"slab")):
            wrong = self.grid.copy()
            wrong[pos] = 0
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                verified_base(self.manifest, wrong, self.ids, _surface(self.world))
