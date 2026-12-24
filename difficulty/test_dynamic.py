"""The world, path and both prompt settings must describe the same timed crossings."""
import json
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dataset_tools.validation import check_path, world_geometry
from world_generation.dynamic_types import KINDS
from .profiles import make_plan
from .pipeline import generate


class DynamicPipelineTest(unittest.TestCase):
    def test_disabled_and_invalid_options(self):
        args = dict(difficulty="easy", seed=620102)
        self.assertEqual(make_plan(**args), make_plan(**args, dynamic_types=(), min_dynamic_obstacles=0))
        for value in ("minecart,minecart", "wrong", "rising_pillar,"):
            with self.assertRaises(ValueError):
                make_plan(**args, dynamic_types=value)
        with self.assertRaises(ValueError):
            make_plan(**args, dynamic_types="rising_gate", min_dynamic_obstacles=2)

    def test_seeded_world_both_hints(self):
        args = dict(difficulty="easy", seed=620102, style="plains", dynamic_types="all",
                    route_seed=42, instruction_seed=42, num_routes=5)
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "map"
            batches = []
            for hint in ("on", "off"):
                plan = make_plan(**args, obstacle_hint=hint)
                result = generate(root, plan, reuse_world=bool(batches))
                routes = json.loads(Path(result["routes_path"]).read_bytes())["routes"]
                batches.append(routes)
                records = json.loads(Path(result["instructions_path"]).read_bytes())["routes"]
                manifest = json.loads((root / "manifest.json").read_bytes())
                scene = world_geometry(manifest)
                kinds = set()
                for route, record in zip(routes, records):
                    check_path(scene, route)
                    crossings = route["dynamic_obstacles"]
                    self.assertTrue(crossings)
                    kinds.update(o["kind"] for o in crossings)
                    text = record["instructions"][0]["text"].lower()
                    self.assertEqual("wait for" in text, hint == "on")
                self.assertEqual(kinds, set(KINDS))
            self.assertEqual(batches[0], batches[1])
            sites = manifest["dynamic_obstacles"]
            self.assertEqual(len(sites), 4)
            for i, site in enumerate(sites):
                self.assertTrue(all(dist(site["center"], n["world_pos"]) >= 10
                                    for n in manifest["road_network"]["nodes"]))
                self.assertTrue(all(dist(site["center"], other["center"]) >= 20 for other in sites[:i]))
            tick = root / "world/datapacks/mcvln_dynamic/data/mcvln_dynamic/functions/tick.mcfunction"
            tick.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "World settings or files changed"):
                generate(root, plan, reuse_world=True)
