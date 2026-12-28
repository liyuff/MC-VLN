import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from capture import CaptureConfig
from instruction import (GenerationResult, InstructionConfig, InstructionGenerationError, generate_from_data,
                           generate_instructions, verify_instructions)
from . import RouteConfig, generate_routes


class ResampleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        nodes = [dict(node_id=str(i), world_pos=[12*(i%3), 5, 12*(i//3)]) for i in range(9)]
        roads = []
        for i, node in enumerate(nodes):
            for j in (i+1, i+3):
                if j < 9 and (j == i+3 or j%3):
                    a, b = node["world_pos"], nodes[j]["world_pos"]
                    roads.append(dict(segment_id=f"{i}-{j}", from_node=str(i), to_node=str(j),
                                      width=1, centerline=[a, b],
                                      bbox_xz=dict(min=a[::2], max=b[::2])))
        buildings = [dict(instance_id=str(i), building_ref=f"the inn number {i}",
                          worldgen_tier="core_building", footprint_xz=dict(
                              min=[x+2, z+2], max=[x+4, z+4]))
                     for i, (x, _, z) in enumerate(n["world_pos"] for n in nodes)]
        for b in buildings:
            lo, hi = b["footprint_xz"].values()
            b["bbox"] = dict(min=[lo[0], 5, lo[1]], max=[hi[0], 9, hi[1]])
        self.manifest = dict(world=dict(feet_y=5, bounds=dict(min=[0, 0, 0], size=[32, 16, 32])),
                             road_network=dict(nodes=nodes, segments=roads), buildings=buildings)
        (self.root / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf8")
        self.config = RouteConfig.from_map_dir(
            self.root, min_steps=24, max_steps=36, num_routes=3, max_sampling_attempts=60,
            min_landmark_decisions=1, min_landmark_dependent_junctions=0)
        self.batch = generate_routes(self.config)
        self.input = InstructionConfig(self.root, seed=7, num_variants=2)

    def add_voxels(self, hidden):
        grid = np.zeros((32, 16, 32), dtype=np.uint16)
        for b in self.manifest["buildings"]:
            (x, y, z), (u, v, w) = b["bbox"].values()
            grid[x:u+1, y:v+1, z:w+1] = 1
            if b["instance_id"] in hidden:
                grid[x-1:u+2, y:v+3, z-1:w+2] = 1
        np.savez(self.root / "voxels.npz", grid=grid, origin=[0, 0, 0], surface_y=4,
                 block_names=["minecraft:air", "minecraft:stone"])

    def test_pre_diagonal_report_replays_without_changing_digest(self):
        from .long_route import sampling_digest
        from .resample import _restore
        report = dict(self.batch.report)
        options = dict(report["sampling_config"])
        del options["min_diagonal_segments"], options["max_diagonal_segments"]
        data = json.loads(self.batch.routes_path.read_bytes())
        report.update(sampling_config=options, sampling_digest=sampling_digest(self.manifest, options, data))
        restored, _ = _restore(self.root, self.manifest, data, report)
        self.assertIsNone(restored.min_diagonal_segments)
        self.assertEqual(restored.max_diagonal_segments, 2)
        options["max_steps"] += 1
        with self.assertRaisesRegex(ValueError, "Sampling settings"):
            _restore(self.root, self.manifest, data, report)

    def test_older_sampler_settings_keep_original_selection_policy(self):
        from .long_route import sampling_digest
        from .resample import _restore
        report = dict(self.batch.report)
        options = dict(report["sampling_config"])
        options.pop("route_diversity")
        data = json.loads(self.batch.routes_path.read_bytes())
        report.update(sampling_config=options, sampling_digest=sampling_digest(self.manifest, options, data))
        restored, _ = _restore(self.root, self.manifest, data, report)
        self.assertEqual(restored.route_diversity, "off")
        options["route_diversity"] = "prefer"
        with self.assertRaisesRegex(ValueError, "Sampling settings"):
            _restore(self.root, self.manifest, data, report)

    def test_blocked_landmark_repairs_only_its_slot_and_replays(self):
        self.add_voxels({"5"})
        original = self.batch.routes_path.read_bytes()
        with self.assertRaisesRegex(InstructionGenerationError, "too_few_landmark"):
            generate_from_data(self.manifest, self.batch.routes, self.input)
        result = generate_instructions(self.input)
        latest = InstructionConfig(self.root)
        self.assertEqual(latest.output_path, result.output_path)
        self.assertEqual(latest.routes_path, CaptureConfig(self.root).routes_path)
        self.assertEqual(str(latest.routes_path), result.config["routes_path"])
        self.assertEqual(self.batch.routes_path.read_bytes(), original)
        self.assertFalse(self.input.output_path.exists())
        self.assertEqual(verify_instructions(latest)["num_instructions"], 6)
        data = json.loads(latest.routes_path.read_bytes())
        routes = data["routes"]
        self.assertEqual([i for i, (a, b) in enumerate(zip(self.batch.routes, routes)) if a != b], [1])
        self.assertEqual(routes[1]["route_id"], "route_000002")
        self.assertIn(routes[1]["num_steps"], (24, 36))
        report = json.loads((latest.routes_path.parent / "generation_report.json").read_bytes())
        change, = report["instruction_resampling"][-1]["changes"]
        self.assertEqual(change["new_seed"], routes[1]["seed"])
        self.assertEqual(change["instruction_rejections"], {"too_few_landmark_decisions": 1})
        # Repeating with the same pinned source must not pick up the new default.
        again = generate_instructions(self.input)
        self.assertEqual(again.routes, result.routes)
        self.assertEqual(json.loads(Path(again.config["routes_path"]).read_bytes()), data)

    def test_multiple_rejections_reserve_other_paths_and_recheck_all_variants(self):
        # The original fixture needs both directions of the street at node 7.
        # Default diversity now avoids that pair before landmark resampling.
        self.assertEqual(self.batch.report["diversity"]["road_overlap"]["after"]["maximum"], 0)
        self.batch = generate_routes(replace(self.config, route_diversity="off"))
        self.assertEqual(self.batch.routes[0]["path_grid"], self.batch.routes[2]["path_grid"][::-1])
        self.add_voxels({"7"})
        self.input = InstructionConfig(self.root, seed=7, num_variants=2, return_to_start=True)
        result = generate_instructions(self.input)
        latest = InstructionConfig(self.root, return_to_start=True)
        self.assertEqual(verify_instructions(latest)["num_instructions"], 6)
        routes = json.loads(latest.routes_path.read_bytes())["routes"]
        self.assertEqual(routes[1], self.batch.routes[1])
        self.assertEqual(len({str(row["path_grid"]) for row in self.batch.routes + routes}), 5)
        for variant in result.instructions:
            self.assertGreaterEqual(variant["landmark_counts"]["landmark_decisions"], 1)

    def test_exhaustion_keeps_source_and_prior_output(self):
        self.add_voxels(set("012345678"))
        self.input.output_path.parent.mkdir()
        self.input.output_path.write_bytes(b"prior")
        with self.assertRaisesRegex(InstructionGenerationError, "Resampling failed .*limit 60"):
            generate_instructions(self.input)
        self.assertEqual(self.input.output_path.read_bytes(), b"prior")
        self.assertEqual(InstructionConfig(self.root).routes_path, self.batch.routes_path)
        self.assertEqual(len(list(self.config.output_dir.iterdir())), 1)

    def test_corrupt_settings_do_not_fall_back_to_defaults(self):
        self.add_voxels({"5"})
        for invalid in (None, dict(self.batch.report["sampling_config"], max_steps=240)):
            report = dict(self.batch.report, sampling_config=invalid)
            self.batch.report_path.write_text(json.dumps(report), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Sampling settings"):
                generate_instructions(self.input)
        self.assertFalse(self.input.output_path.exists())

    def test_rejection_in_second_variant_uses_bounded_sampler(self):
        # A templating choice can invalidate only one variant of a route.
        from instruction import generator
        original = generator.unmet_requirement
        calls = 0

        def reject_once(counts, requirements):
            nonlocal calls
            calls += 1
            if calls == 4:
                return "too_few_landmark_dependent_junctions"
            return original(counts, requirements)

        with patch.object(generator, "unmet_requirement", side_effect=reject_once):
            result = generate_instructions(self.input)
        report = json.loads((result.output_path.parent.parent / "generation_report.json").read_bytes())
        change, = report["instruction_resampling"][-1]["changes"]
        self.assertEqual((change["route_id"], change["rejected_variant"]), ("route_000002", 1))
        self.assertEqual(verify_instructions(InstructionConfig(**result.config))["num_instructions"], 6)

    def test_custom_export_and_protection_of_other_batches(self):
        self.add_voxels({"5"})
        self.input.output_dir = self.root / "export"
        result = generate_instructions(self.input)
        self.assertEqual(self.input.output_path.read_bytes(), result.output_path.read_bytes())
        self.input.output_dir = result.output_path.parent
        with self.assertRaisesRegex(ValueError, "another route batch"):
            generate_instructions(self.input)
        self.assertEqual(verify_instructions(InstructionConfig(**result.config))["num_instructions"], 6)

    def test_invalid_voxels_do_not_trigger_resampling(self):
        (self.root / "voxels.npz").write_bytes(b"broken")
        with self.assertRaises(ValueError):
            generate_instructions(self.input)
        self.assertEqual(len(list(self.config.output_dir.iterdir())), 1)

    def test_write_error_never_selects_partial_replacement(self):
        self.add_voxels({"5"})
        with patch.object(GenerationResult, "save", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                generate_instructions(self.input)
        self.assertEqual(InstructionConfig(self.root).routes_path, self.batch.routes_path)
