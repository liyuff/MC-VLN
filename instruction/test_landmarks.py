"""Integration checks for landmark planning, wording, and read-only replay."""
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from route_generation import RouteConfig, generate_routes
from . import (InstructionConfig, InstructionGenerationError, generate_from_data,
               generate_instructions, verify_instructions)
from .return_to_start import RETURN_CUE
from .validation import check_record
from .visibility import VisibilityIndex


def farm(key, x, z):
    return dict(instance_id=key, subcategory="farm",
                footprint_xz=dict(min=[x-1, z-1], max=[x+1, z+1]),
                bbox=dict(min=[x-1, 1, z-1], max=[x+1, 4, z+1]))


class LandmarkIntegrationTests(unittest.TestCase):
    def test_pass_events_use_one_walk_and_keep_exact_point_and_box_cutoffs(self):
        from . import events
        path = [(x, 1, 0) for x in range(-12, 13)]
        scene = events.build_scene_context(dict(buildings=[
            farm("box", -7, -7), farm("outside", -8, -8),
            dict(instance_id="point", center=[5, 1, 6]),
            dict(instance_id="far", center=[5, 1, 6.000001]),
            dict(instance_id="excluded", center=[0, 1, 2])]))
        self.assertEqual(len(scene.spatial), 5)  # Build the separate building index first.
        for legacy in (True, False):
            with patch.object(events, "_xz", wraps=events._xz) as xz:
                result = events._pass_events(path, scene, {"excluded"}, 6, 2, legacy)
            self.assertEqual(xz.call_count, len(path))
            self.assertEqual([(e.source_ids["building_id"], e.route_index) for e in result],
                             [("box", 5), ("point", 17)])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = InstructionConfig(folder.name, seed=42)
        self.config.routes_path.parent.mkdir(parents=True, exist_ok=True)
        self.buildings = [farm("near", 8, 11)]
        self.street([[x, 1, 8] for x in range(25)])

    def street(self, path):
        ids = list("abcd")[:1 + (len(path) - 1) // 8]
        self.route = dict(world_id="w", route_id="r", path_world=path, anchor_ids=ids,
                          start_anchor_id=ids[0], goal_anchor_id=ids[-1],
                          edge_distances=[8] * (len(ids)-1), num_steps=len(path)-1)
        nodes = [dict(id=key, world_pos=path[8*i],
                      kind="intersection" if key in ids[1:-1] else "endpoint")
                 for i, key in enumerate(ids)]
        self.manifest = dict(road_network=dict(nodes=nodes), buildings=self.buildings)

    def voxels(self, wall=False):
        grid = np.zeros((32, 8, 32), dtype=np.uint16)
        for building in self.buildings:
            lo, hi = building["bbox"]["min"], building["bbox"]["max"]
            grid[tuple(slice(a, b+1) for a, b in zip(lo, hi))] = 1
        if wall:
            grid[:, :, 9] = 1
        np.savez(self.config.map_dir / "voxels.npz", grid=grid, origin=[0, 0, 0],
                 surface_y=0, block_names=["minecraft:air", "minecraft:stone"])

    def generate(self, **options):
        return generate_from_data(self.manifest, self.route, replace(self.config, **options))

    def save(self, result):
        self.config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf8")
        self.config.routes_path.write_text(json.dumps(self.route), encoding="utf8")
        result.save()

    def test_prop_is_a_landmark_but_never_a_side_road(self):
        prop = self.buildings[0]
        prop.update(worldgen_tier="prop", subcategory="decoration", name_en="street lamp",
                    entrances=[], primary_entrance_id=None)
        network = self.manifest["road_network"]
        network["segments"] = [dict(id=a+b, kind="main", from_node=a, to_node=b)
                               for a, b in ("ab", "bc", "cd")]
        self.voxels()
        first = self.generate().instructions[0]["sentences"][0]
        self.assertIn("street lamp on your right", first["text"])
        self.assertEqual(first["landmark_mentions"][0]["building_id"], "near")

        # Older maps have this extra edge even when the lamp is not visible.
        network["nodes"].append(dict(id="lamp", world_pos=[8, 1, 9]))
        spur = dict(id="spur", kind="spur", from_node="b", to_node="lamp", target_building_id="near")
        network["segments"].append(spur)
        self.assertIn("street lamp on your right", self.generate().instructions[0]["text"])
        self.voxels(wall=True)
        first = self.generate().instructions[0]["sentences"][0]
        self.assertEqual(first["group_id"], "STRAIGHT_ROAD")
        self.assertEqual(first["landmark_mentions"], [])
        self.assertNotIn("side_road", first["slots"])

        # The same geometry leading to a regular building still counts.
        prop["worldgen_tier"] = "core_building"
        first = self.generate().instructions[0]["sentences"][0]
        self.assertEqual(first["slots"]["side_road"], "right")

    def test_off_route_names_can_be_ambiguous_even_without_another_pass(self):
        # The second farm is more than six blocks off the road. It has no PASS event.
        self.buildings.append(farm("distant", 9, 18))
        result = self.generate()
        self.assertEqual(result.config["landmark_mode"], "semantic")
        passes = [e for e in result.routes[0]["events"] if e["type"] == "PASS_BUILDING"]
        self.assertEqual([e["source_ids"]["building_id"] for e in passes], ["near"])
        self.assertEqual(passes[0]["metadata"]["landmark"]["status"], "ambiguous")
        self.assertNotIn("farm", result.instructions[0]["text"])
        self.assertEqual(result.instructions[0]["sentences"][0]["landmark_mentions"], [])
        closer = self.generate(visibility={"landmark_max_distance": 7})
        self.assertIn("farm on your right", closer.instructions[0]["text"])

    def test_opposite_sides_survive_merging_and_turnaround(self):
        self.buildings.extend([farm("second", 16, 5),
                               dict(farm("goal", 25, 10), subcategory="animal_pen")])
        self.route["goal_building_id"] = "goal"
        result = self.generate(granularity="decision", return_to_start=True, num_variants=2)
        for variant in result.instructions:
            run, waypoint, back = variant["sentences"]
            self.assertEqual(run["path_span"], [0, 16])
            self.assertLess(run["text"].index("right"), run["text"].index("left"))
            self.assertEqual([m["building_id"] for m in run["landmark_mentions"]], ["near", "second"])
            for m in run["landmark_mentions"]:
                self.assertEqual(m["role"], "confirmation")
                self.assertTrue(m["unique"])
                self.assertIsNone(m["expected_visible_span"])
                self.assertIn(m["event_id"], run["event_ids"])
            self.assertIn("animal pen", waypoint["text"])
            self.assertEqual(waypoint["landmark_mentions"][0]["role"], "destination")
            self.assertEqual(waypoint["landmark_mentions"][0]["building_id"], "goal")
            self.assertEqual(back["text"], RETURN_CUE)
            self.assertEqual(back["landmark_mentions"], [])

    def test_repeated_views_match_uncached_generation_without_sharing_records(self):
        self.voxels()
        routes = [self.route, dict(self.route, route_id="other")]
        measure = VisibilityIndex.measure
        with patch.object(VisibilityIndex, "measure", autospec=True, side_effect=measure) as calls:
            cached = generate_from_data(self.manifest, routes, self.config)
            count = calls.call_count
            calls.reset_mock()
            reference = generate_from_data(self.manifest, routes, self.config, cache_ratios=False)
            self.assertGreater(count, 0)
            self.assertLess(count, calls.call_count)
        self.assertEqual(cached.to_dict(), reference.to_dict())
        self.assertNotIn("cache_ratios", cached.config)
        self.assertIsNot(cached.routes[0]["events"], cached.routes[1]["events"])

    def test_pre_turn_view_and_wall_fallback(self):
        self.street([[x, 1, 8] for x in range(9)] + [[8, 1, z] for z in range(7, -1, -1)])
        self.buildings[0] = farm("corner", 11, 11)
        self.voxels()
        result = self.generate()
        self.assertEqual(result.config["landmark_mode"], "voxel")
        first = result.instructions[0]["sentences"][0]
        self.assertIn("farm", first["text"])
        mention, = first["landmark_mentions"]
        self.assertEqual(mention["role"], "decision")
        a, b = mention["expected_visible_span"]
        self.assertLess(b, 8)
        self.assertGreaterEqual(b-a, 3)
        self.voxels(wall=True)
        hidden = self.generate()
        first = hidden.instructions[0]["sentences"][0]
        self.assertEqual(first["landmark_mentions"], [])
        self.assertIn("left", first["text"])
        self.assertNotIn("farm", first["text"])
        rejected = next(e for e in hidden.routes[0]["events"] if e["type"] == "PASS_BUILDING")
        self.assertEqual(rejected["metadata"]["landmark"]["status"], "insufficient_view")
        self.assertIn("farm", self.generate(landmark_mode="semantic").instructions[0]["text"])

    def test_straight_approach_requires_a_visible_destination(self):
        self.buildings[:] = [farm("target", 24, 11)]
        self.route["goal_building_id"] = "target"
        self.voxels()
        result = self.generate(num_variants=2)
        for variant in result.instructions:
            final = variant["sentences"][-1]
            self.assertIn("the farm", final["text"])
            mention, = final["landmark_mentions"]
            self.assertEqual((mention["role"], mention["building_id"]), ("destination", "target"))
            self.assertTrue(mention["expected_visible_span"])
        # The same final eight blocks used to become a distance-only instruction.
        self.voxels(wall=True)
        with self.assertRaisesRegex(InstructionGenerationError, "destination_insufficient_view"):
            self.generate()

    def test_bent_approach_cannot_force_an_ambiguous_destination(self):
        self.street([[x, 1, 8] for x in range(21)] + [[20, 1, z] for z in range(9, 13)])
        self.buildings[:] = [farm("target", 23, 12), farm("twin", 23, 18)]
        self.route["goal_building_id"] = "target"
        with self.assertRaisesRegex(InstructionGenerationError, "destination_ambiguous"):
            self.generate(landmark_mode="semantic")

    def hidden_goal_batch(self, min_steps):
        # Three nodes along a 16-block street and a 3-block driveway to the farm.
        self.street([[x, 1, 8] for x in range(17)])
        roads = self.manifest["road_network"]
        roads["segments"] = []
        for a, b in zip(roads["nodes"], roads["nodes"][1:]):
            start, end = a["world_pos"], b["world_pos"]
            roads["segments"].append(dict(segment_id=a["id"]+b["id"], from_node=a["id"], to_node=b["id"],
                                           width=1, centerline=[start, end], bbox_xz=dict(min=start[::2], max=end[::2])))
        self.buildings[:] = [dict(farm("goal", 19, 11), entrances=[
            dict(id="front", approach_world_pos=[19, 1, 8], connected_road_segment_id="bc")])]
        self.manifest["world"] = dict(feet_y=1, bounds=dict(min=[0, 0, 0], size=[32, 8, 32]))
        self.config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf8")
        self.voxels(wall=True)
        config = RouteConfig.from_map_dir(self.config.map_dir, seed=42, num_routes=2,
                                          min_steps=min_steps, max_steps=19, max_sampling_attempts=60,
                                          min_landmark_decisions=0, min_landmark_dependent_junctions=0)
        batch = generate_routes(config)
        self.assertEqual(batch.routes[0]["goal_anchor_id"], "building:goal:entrance:front")
        self.config = InstructionConfig(self.config.map_dir, seed=42, num_variants=2)
        return batch

    def test_hidden_goal_resamples_only_its_slot_without_landmark_quotas(self):
        batch = self.hidden_goal_batch(16)
        original = batch.routes_path.read_bytes()
        result = generate_instructions(self.config)
        latest = InstructionConfig(self.config.map_dir)
        self.assertNotEqual(latest.routes_path, batch.routes_path)
        self.assertEqual(batch.routes_path.read_bytes(), original)
        self.assertEqual(latest.output_path, result.output_path)
        self.assertEqual(verify_instructions(latest)["num_instructions"], 4)
        first, second = json.loads(latest.routes_path.read_bytes())["routes"]
        self.assertEqual(first["route_id"], batch.routes[0]["route_id"])
        self.assertNotEqual(first["path_grid"], batch.routes[0]["path_grid"])
        self.assertEqual(second, batch.routes[1])
        report = json.loads((latest.routes_path.parent / "generation_report.json").read_bytes())
        change, = report["instruction_resampling"][-1]["changes"]
        self.assertEqual(change["instruction_rejections"]["destination_insufficient_view"], 1)
        for variant in result.instructions:
            self.assertNotIn("distance_stop", variant["template_ids"])

    def test_hidden_goal_without_an_alternative_keeps_the_original_batch(self):
        # Both directions of the only 19-block path are already taken.
        batch = self.hidden_goal_batch(19)
        original = batch.routes_path.read_bytes()
        with self.assertRaisesRegex(InstructionGenerationError, "destination_insufficient_view.*Resampling failed"):
            generate_instructions(self.config)
        self.assertEqual(batch.routes_path.read_bytes(), original)
        self.assertFalse(self.config.output_path.exists())
        self.assertEqual(list(batch.routes_path.parent.parent.iterdir()), [batch.routes_path.parent])

    def test_replay_v2_without_planning_and_without_reading_voxels(self):
        self.buildings.append(farm("conflict", 10, 17))
        result = self.generate(landmark_mode="legacy")
        self.assertEqual(result.template_version, "v2")
        result.config.pop("landmark_mode")
        result.config.pop("visibility")
        self.assertIn("farm", result.instructions[0]["text"])
        self.assertNotIn("landmark_planning", result.instructions[0])
        self.save(result)
        self.voxels(wall=True)
        before = self.config.output_path.read_bytes()
        self.assertEqual(verify_instructions(self.config)["num_routes"], 1)
        self.assertEqual(before, self.config.output_path.read_bytes())

    def test_forged_visibility_is_rejected_even_with_matching_event(self):
        self.voxels()
        result = self.generate(visibility={"visibility_lookahead": 7})
        self.save(result)
        self.assertEqual(verify_instructions(self.config)["num_routes"], 1)
        record = result.routes[0]
        mention, = result.instructions[0]["sentences"][0]["landmark_mentions"]
        mention["expected_visible_span"] = [0, 8]
        with self.assertRaises(ValueError):
            check_record(self.route, record, self.config)
        event = next(e for e in record["events"] if e["event_id"] == mention["event_id"])
        event["metadata"]["landmark"]["expected_visible_span"] = [0, 8]
        with self.assertRaises(ValueError):
            check_record(self.route, record, self.config)
        result.save()
        with self.assertRaisesRegex(ValueError, "expected_visible_span"):
            verify_instructions(self.config)

    def test_visibility_options_validation(self):
        for options in (dict(landmark_mode="unknown"), dict(visibility={"unused": 1}),
                        dict(visibility={"visibility_sample_step": True}),
                        dict(visibility={"min_visible_ratio": float("nan")})):
            with self.subTest(options=options), self.assertRaises(ValueError):
                replace(self.config, **options)
