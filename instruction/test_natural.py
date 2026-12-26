"""Natural rendering must preserve actions, timing and historical instructions."""
import json
from copy import deepcopy
from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import InstructionConfig, generate_from_data, verify_instructions
from .intervals import counted_run
from .test_granularity_validation import _reindex
from .validation import check_record


def street(*, through=False, obstacle=False):
    """Two matching shops and a left turn reached from either arm of a T."""
    path = [[x, 5, 0] for x in range(53)] + [[52, 5, -z] for z in range(1, 10)]
    nodes = [dict(id=k, world_pos=path[i]) for k, i in zip("abcde", [0, 10, 42, 52, 61])]
    for key, x, z in [("f", 10, -6), ("g", 42, 6), ("h", 60, 0) if through else ("h", 52, 6)]:
        nodes.append(dict(id=key, world_pos=[x, 5, z]))
    coords = {n["id"]: n["world_pos"] for n in nodes}
    segments = [dict(segment_id=a + b, from_node=a, to_node=b, kind="main", width=3,
                     axis="x" if coords[a][2] == coords[b][2] else "z", centerline=[coords[a], coords[b]])
                for a, b in ("ab", "bc", "cd", "de", "bf", "cg", "dh")]
    route = dict(world_id="town", route_id="walk", anchor_ids=list("abcde"),
                 edge_distances=[10, 32, 10, 9], road_segment_ids=["ab", "bc", "cd", "de"],
                 path_world=path, num_steps=61)
    buildings = [dict(instance_id=str(x), building_ref="the shop with a green-and-white awning",
                      footprint_xz=[x - 1, z - 1, x + 1, z + 1]) for x, z in [(10, -5), (42, 5)]]
    roads = dict(nodes=nodes, segments=segments, surface_y=4)
    if obstacle:
        bar = dict(obstacle_id="jump", road_segment_id="bc", axis="x", center=path[26],
                   kind="jump", material="minecraft:oak_planks", blocks=[[26, 5, z] for z in (-1, 0, 1)])
        roads.update(obstacle_mode="jump", obstacles=[bar])
        route["obstacles"] = [dict(bar, path_index=26, direction=[1, 0], side=None, reference_side=None)]
    return dict(buildings=buildings, road_network=roads), route


class NaturalTest(unittest.TestCase):
    def setUp(self):
        self.config = InstructionConfig(".", seed=42, granularity="natural", landmark_mode="semantic")

    def test_named_pair_retains_hidden_jump_and_distinct_intervals(self):
        world, route = street(obstacle=True)
        cfg = replace(self.config, return_to_start=True)
        out = generate_from_data(world, route, cfg)
        variant = out.instructions[0]
        first, second, turn = variant["sentences"][:3]
        self.assertEqual(variant["text"].count("green-and-white"), 1)
        self.assertIn("on your left, then past another on your right.", variant["text"])
        self.assertNotIn("jump", variant["text"].lower())
        self.assertIn("road ends in a T", turn["text"])
        self.assertEqual([first["path_span"], second["path_span"]], [[0, 10], [10, 42]])
        self.assertIn("JUMP", [e["type"] for e in out.routes[0]["events"]])
        self.assertEqual(variant["sentences"][-1]["path_span"], [61, 122])
        rec = out.routes[0]
        second["text"] = "then past another on your left."
        _reindex(variant)
        with self.assertRaisesRegex(ValueError, "another landmark"):
            check_record(route, rec, cfg)

    def test_explicit_obstacles_and_different_names_keep_their_own_cues(self):
        world, route = street(obstacle=True)
        shown = generate_from_data(world, route, replace(self.config, obstacle_hint="on")).instructions[0]
        self.assertEqual(shown["text"].count("green-and-white"), 2)
        self.assertIn("Jump over the low wooden barrier", shown["text"])
        world["buildings"][1]["building_ref"] = "the bakery"
        hidden = generate_from_data(world, route, self.config).instructions[0]
        self.assertNotIn("another", hidden["text"])
        self.assertIn("the bakery on your right", hidden["text"])

    def test_repeated_plural_landmarks_are_not_named_as_one_object(self):
        for obstacle in (False, True):
            world, route = street(obstacle=obstacle)
            for b in world["buildings"]:
                b["building_ref"] = "the palm trees"
            text = generate_from_data(world, route, self.config).instructions[0]["text"]
            self.assertIn("the palm trees on your left", text)
            self.assertIn("the palm trees on your right", text)
            self.assertNotIn("another", text)
            self.assertNotIn("the one on your", text)

    def test_forward_exit_is_not_a_road_end(self):
        world, route = street(through=True)
        cfg = replace(self.config, num_variants=12)
        variants = generate_from_data(world, route, cfg).instructions
        self.assertEqual(variants, generate_from_data(world, route, cfg).instructions)
        self.assertGreater(len({v["text"] for v in variants}), 1)
        for v in variants:
            self.assertNotIn("road ends", v["text"])
            self.assertIn("left", v["sentences"][-2]["text"])

    def test_preview_preserves_relative_direction_and_meaning(self):
        world, route = street(through=True)
        world["buildings"] = [dict(instance_id="g", building_ref="the gas station with a blue canopy",
                                   footprint_xz=[54, 3, 56, 6], worldgen_tier="core_building")]
        cfg = replace(self.config, landmark_mode="voxel", num_variants=3)
        with patch(__package__ + ".visibility.VisibilityIndex") as visibility:
            visibility.return_value.visible_span.side_effect = lambda bid, path, start, end: [end - 6, end - 1]
            out = generate_from_data(world, route, cfg)
            anchor = generate_from_data(world, route, replace(cfg, granularity="anchor"))
        self.assertEqual(out.routes[0]["events"], anchor.routes[0]["events"])
        for v in out.instructions:
            turn = v["sentences"][-2]
            self.assertIn("the gas station with a blue canopy on your right.", turn["text"])
            self.assertTrue(turn["text"].endswith("Turn left just before you reach it."))
        v = out.instructions[0]
        turn = v["sentences"][-2]
        turn["text"] = turn["text"].replace("before you reach", "after you pass")
        _reindex(v)
        with self.assertRaisesRegex(ValueError, "preview"):
            check_record(route, out.routes[0], cfg)

    def test_four_side_roads_require_four_matching_clear_intervals(self):
        path = [[i, 5, 0] for i in range(26)]
        nodes = [dict(id=k, world_pos=path[5 * i]) for i, k in enumerate("abcdef")]
        nodes += [dict(id=k, world_pos=[i * 5, 5, 4]) for i, k in enumerate("ghij", 1)]
        roads = [dict(id=a + b, from_node=a, to_node=b) for a, b in
                 ("ab", "bc", "cd", "de", "ef", "bg", "ch", "di", "ej")]
        route = dict(world_id="w", route_id="r", anchor_ids=list("abcdef"), edge_distances=[5] * 5,
                     road_segment_ids=["ab", "bc", "cd", "de", "ef"], path_world=path, num_steps=25)
        out = generate_from_data(dict(road_network=dict(nodes=nodes, segments=roads)), route, self.config)
        v = out.instructions[0]
        cue = v["sentences"][0]
        self.assertEqual(cue["path_span"], [0, 20])
        self.assertIn("four side roads on your right", cue["text"])
        events = out.routes[0]["events"]
        for key in ("obstacles", "dynamic_obstacles", "interactions"):
            bad = dict(route, **{key: [dict(path_index=12)]})
            self.assertIsNone(counted_run(bad, events, 0, 20))
        mixed = deepcopy(events)
        next(e for e in mixed if e["type"] == "JUNCTION")["slots"]["side_road"] = "left"
        self.assertIsNone(counted_run(route, mixed, 0, 20))
        cue["text"] = cue["text"].replace("four", "three")
        _reindex(v)
        with self.assertRaisesRegex(ValueError, "invalid merge"):
            check_record(route, out.routes[0], self.config)

    def test_old_decision_files_still_replay_exactly(self):
        world, route = street(obstacle=True)
        with TemporaryDirectory() as root:
            cfg = InstructionConfig(root, seed=42, granularity="decision", landmark_mode="semantic")
            self.assertEqual(cfg.granularity, "natural")
            cfg.routes_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.routes_path.write_text(json.dumps(route), encoding="utf8")
            cfg.manifest_path.write_text(json.dumps(world), encoding="utf8")
            # Build the same serialized record as the historical renderer.
            legacy = replace(cfg)
            legacy.granularity = "decision"
            out = generate_from_data(world, route, legacy)
            out.save()
            old = cfg.output_path.read_bytes()
            self.assertEqual(out.instructions[0]["text"].count("green-and-white"), 2)
            self.assertEqual(verify_instructions(cfg)["num_routes"], 1)
            self.assertEqual(old, cfg.output_path.read_bytes())
            current = generate_from_data(world, route, cfg).instructions[0]
            self.assertEqual(current["text"].count("green-and-white"), 1)
