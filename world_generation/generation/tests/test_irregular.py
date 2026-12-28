"""Check optional street geometry, connectivity and exported maps."""
import unittest
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from generation import WorldSpec, generate_world, verify_generated_map
from generation.layout import Street, _irregular_streets


def ring():
    return [Street(a, k, -4, 4) for a in ("x", "z") for k in (-4, 4)]


class IrregularBlocks(unittest.TestCase):
    def test_shape(self):
        for blocks in (3, 4):
            for seed in range(50):
                spacing = 36 + (2 * seed) % 38
                rows = _irregular_streets(ring(), blocks, spacing, seed)
                self.assertEqual(rows, _irregular_streets(ring(), blocks, spacing, seed))
                edges = set()
                graph = defaultdict(set)
                for street in rows:
                    self.assertLess(street.lo, street.hi)
                    for i in range(street.lo, street.hi):
                        a, b = street.point(i), street.point(i+1)
                        self.assertNotIn((a, b), edges)
                        edges.add((a, b))
                        graph[a].add(b)
                        graph[b].add(a)
                start = (0, 4)
                seen, todo = {start}, [start]
                while todo:
                    a = todo.pop()
                    for b in graph[a] - seen:
                        todo.append(b)
                        seen.add(b)
                self.assertEqual(seen, set(graph))
                self.assertNotIn((0, 0), graph)
                self.assertGreaterEqual(min(map(len, graph.values())), 2)
                n_t = sum(len(d)==3 for (x,z),d in graph.items() if 4 < max(abs(x),abs(z)) < blocks*spacing//2)
                self.assertGreaterEqual(n_t, 2)
                self.assertTrue(all(len(graph[pt]) == 3 for pt in ((0,4),(0,-4),(-4,0),(4,0))))

    def test_guard(self):
        for options in (dict(building_count=25), dict(topology="multi_cluster"), dict(topology="auto")):
            with self.assertRaisesRegex(ValueError, "irregular blocks"):
                WorldSpec(block_layout="irregular", **options)
        with self.assertRaisesRegex(ValueError, "block_layout"):
            WorldSpec(block_layout="unknown")

    def test_real_bundles(self):
        with TemporaryDirectory() as t:
            for layout in ("regular","irregular"):
                folder = Path(t)/layout
                world = WorldSpec(output_dir=folder, seed=95301, building_count=36, style="plains",
                                  block_layout=layout, road_geometry="diagonal")
                generate_world(world)
                self.assertEqual(verify_generated_map(folder)["status"], "ok")
                import json
                m = json.loads((folder/"manifest.json").read_bytes())
                self.assertEqual("block_layout" in m["spec"], layout=="irregular")
                self.assertTrue(any(s["axis"]=="diag" for s in m["road_network"]["segments"]))
