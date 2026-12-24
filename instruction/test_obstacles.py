"""Instruction checks on a right/left bypass followed by a left turn and a jump."""

from copy import deepcopy
from dataclasses import replace
from itertools import product
import json
from tempfile import TemporaryDirectory
import unittest

from . import (InstructionConfig, InstructionGenerationError, generate_from_data,
               generate_instructions, verify_instructions)
from .events import extract_events
from .obstacles import _NAMES, check_obstacle_hints
from .return_to_start import RETURN_CUE, return_route


class ObstacleInstructions(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = InstructionConfig(folder.name, seed=42, obstacle_hint="on", num_variants=3)
        path = [[x, 5, 0] for x in range(33)] + [[32, 5, -z] for z in range(1, 33)]
        post = dict(obstacle_id="o1", road_segment_id="ab", axis="x", center=path[16],
                    kind="bypass", material="minecraft:oak_planks", blocks=[path[16], [16, 6, 0]])
        bar = dict(obstacle_id="o2", road_segment_id="bc", axis="z", center=path[48],
                   kind="jump", material="minecraft:oak_planks", blocks=[[x, 5, -16] for x in (31, 32, 33)])
        self.route = dict(
            route_id="r1", world_id="map", path_world=path, num_steps=64,
            anchor_ids=["a", "b", "c"], start_anchor_id="a", goal_anchor_id="c",
            edge_distances=[32, 32], road_segment_ids=["ab", "bc"], obstacles=[
                dict(post, path_index=16, direction=[1, 0], side="right", reference_side="right"),
                dict(bar, path_index=48, direction=[0, -1], side=None, reference_side=None),
            ])
        self.manifest = {"road_network": dict(
            nodes=[dict(id="a", kind="endpoint", world_pos=path[0]),
                   dict(id="b", kind="intersection", world_pos=path[32]),
                   dict(id="c", kind="endpoint", world_pos=path[64])],
            segments=[dict(segment_id="ab", from_node="a", to_node="b", kind="main",
                           axis="x", width=3, centerline=[path[0], path[32]]),
                      dict(segment_id="bc", from_node="b", to_node="c", kind="main",
                           axis="z", width=3, centerline=[path[32], path[64]])],
            surface_y=4, obstacle_mode="mixed", obstacles=[post, bar])}

    def test_side_and_turn_are_distinct_and_jump_precedes_stop(self):
        for side in ("left", "right", "either"):
            with self.subTest(side=side):
                self.route["obstacles"][0].update(side=side, reference_side="left" if side == "either" else side)
                result = generate_from_data(self.manifest, self.route, self.config)
                self.assertTrue(result.routes[0]["obstacle_hint"])
                for variant in result.instructions:
                    self.assertTrue(variant["obstacle_hint"])
                    first, last = variant["sentences"]
                    cue = "Go around" if side == "either" else f"Pass to the {side} of"
                    self.assertTrue(first["text"].startswith(cue + " the wooden post"))
                    self.assertIn("left", first["text"].split("wooden post", 1)[1])
                    self.assertTrue(last["text"].startswith("Jump over the low wooden barrier"))
                    self.assertRegex(last["text"], "stop|finish the route|end your walk")
                    self.assertEqual([first["path_span"], last["path_span"]], [[0, 32], [32, 64]])
                    for sentence in (first, last):
                        self.assertEqual(sentence["text"], variant["text"][slice(*sentence["char_span"])])

    def test_timed_cues_hidden_and_round_trip(self):
        from route_generation.dynamic import dynamic_encounters, validate_dynamic

        self.route.pop("obstacles")
        self.manifest["road_network"].update(obstacles=[], obstacle_mode="none")
        sites = [dict(id="d1", kind="rising_pillar", road_segment_id="ab", axis="x", center=[16,5,0],
                      period_ticks=100, initial_phase=27),
                 dict(id="d2", kind="minecart", road_segment_id="bc", axis="z", center=[32,5,-16],
                      period_ticks=132, initial_phase=56)]
        self.manifest["dynamic_obstacles"] = sites
        for kind, name in (("minecart", "minecart"), ("pendulum", "pendulum"),
                           ("rising_gate", "barrier gate to rise and walk under it")):
            sites[1]["kind"] = kind
            self.route["dynamic_obstacles"] = dynamic_encounters(self.route, sites)
            for mode in ("on", "off", "mixed"):
                config = replace(self.config, return_to_start=True, obstacle_hint=mode)
                record, = generate_from_data(self.manifest, self.route, config).routes
                expected = record["obstacle_hint"] if mode == "mixed" else mode == "on"
                self.assertEqual([e["route_index"] for e in record["events"]
                                  if e["type"] == "WAIT_AND_PASS"], [16,48])
                expanded = return_route(self.route, record)
                validate_dynamic(expanded, self.manifest)
                self.assertEqual([o["path_index"] for o in expanded["dynamic_obstacles"]], [16,48,80,112])
                self.assertEqual([o["direction"] for o in expanded["dynamic_obstacles"]],
                                 [[1,0], [0,-1], [0,1], [-1,0]])
                for variant in record["instructions"]:
                    self.assertEqual(variant["obstacle_hint"], expected)
                    first, second, last = variant["sentences"]
                    self.assertEqual("stone pillars" in first["text"], expected)
                    self.assertEqual(name in second["text"], expected)
                    if kind == "rising_gate":
                        self.assertEqual("barrier gate" in second["text"], expected)
                    self.assertEqual(last["text"], RETURN_CUE)
                    self.assertEqual(variant["text"].lower().count("wait for"), 2 if expected else 0)
                    check_obstacle_hints(expanded, variant, events=record["events"])
                if not expected:
                    other = deepcopy(variant)
                    other["sentences"][0]["text"] = "Wait for the stone pillars to lower."
                    with self.assertRaisesRegex(ValueError, "Wrong obstacle hint"):
                        check_obstacle_hints(expanded, other, events=record["events"])
        self.route["dynamic_obstacles"].pop()
        with self.assertRaises(InstructionGenerationError):
            generate_from_data(self.manifest, self.route, self.config)

    def test_template_cues_and_hidden_variants(self):
        from world_generation.obstacles import GAP_MODES, TEMPLATES, template_fields

        self.assertEqual(set(_NAMES), set(TEMPLATES["bypass"]) | set(TEMPLATES["jump"]))
        self.assertTrue(set(GAP_MODES["gaps"]).issubset(TEMPLATES["jump"]))
        gap_cues = {"road_pit": "jump across the deep pit from the near edge",
                    "lava_trench": "jump across the lava trench"}
        for post, bar in product(TEMPLATES["bypass"], TEMPLATES["jump"]):
            with self.subTest(post=post, bar=bar):
                for i, name in enumerate((post, bar)):
                    site = self.manifest["road_network"]["obstacles"][i]
                    fields = template_fields(site["center"], site["axis"], site["kind"], name)
                    site.update(fields)
                    self.route["obstacles"][i].update(fields)
                config = replace(self.config, return_to_start=True)
                shown, hidden = [generate_from_data(self.manifest, self.route,
                                                    replace(config, obstacle_hint=mode)).routes[0]
                                 for mode in ("on", "off")]
                self.assertEqual(shown["events"], hidden["events"])
                self.assertEqual([(e["type"], e["route_index"]) for e in shown["events"]
                                  if e["type"] in ("BYPASS", "JUMP")], [("BYPASS", 16), ("JUMP", 48)])
                reference = return_route(self.route, shown)
                self.assertEqual([o["template_id"] for o in reference["obstacles"]], [post, bar, bar, post])
                cue = gap_cues.get(bar, "jump over the " + _NAMES[bar])
                for a, b in zip(shown["instructions"], hidden["instructions"], strict=True):
                    for variant in (a, b):
                        check_obstacle_hints(reference, variant, events=shown["events"])
                    self.assertEqual(a["template_ids"], b["template_ids"])
                    self.assertEqual(a["text"].lower().count("pass to the right of the " + _NAMES[post]), 1)
                    self.assertEqual(a["text"].lower().count(cue), 1)
                    self.assertNotIn("sprint", a["text"].lower())
                    self.assertNotRegex(b["text"].lower(), r"\b(pit|lava|trench|sprint|jump|pass to the right of)\b")
                bad = deepcopy(hidden["instructions"][0])
                bad["sentences"][0]["text"] += " Go around the " + _NAMES[post] + "."
                bad["text"] = " ".join(s["text"] for s in bad["sentences"])
                with self.assertRaisesRegex(ValueError, "Wrong obstacle hint"):
                    check_obstacle_hints(reference, bad)

    def _use_gaps(self):
        from world_generation.obstacles import template_fields

        roads = self.manifest["road_network"]
        roads["obstacle_mode"] = "gaps"
        for i, template in enumerate(("road_pit", "lava_trench")):
            site = roads["obstacles"][i]
            site.update(kind="jump", **template_fields(site["center"], site["axis"], "jump", template))
            self.route["obstacles"][i].update(site, side=None, reference_side=None)

    def test_gap_hints_have_matching_variants_and_return_labels(self):
        self._use_gaps()
        original = deepcopy(self.route)
        for landmark_mode, granularity in (("auto", "decision"), ("legacy", "anchor")):
            with self.subTest(landmarks=landmark_mode):
                config = replace(self.config, landmark_mode=landmark_mode, granularity=granularity,
                                 return_to_start=True)
                shown, hidden = [generate_from_data(self.manifest, self.route,
                                                    replace(config, obstacle_hint=mode)).routes[0]
                                 for mode in ("on", "off")]
                self.assertEqual(shown["events"], hidden["events"])
                if landmark_mode == "auto":
                    self.assertEqual([e["route_index"] for e in shown["events"] if e["type"] == "JUMP"],
                                     [16, 48])
                reference = return_route(self.route, shown)
                self.assertEqual([ob["template_id"] for ob in reference["obstacles"]],
                                 ["road_pit", "lava_trench", "lava_trench", "road_pit"])
                for a, b in zip(shown["instructions"], hidden["instructions"], strict=True):
                    self.assertTrue(a["obstacle_hint"])
                    self.assertFalse(b["obstacle_hint"])
                    self.assertEqual(a["template_ids"], b["template_ids"])
                    self.assertEqual(a["text"].lower().count("deep pit"), 1)
                    self.assertEqual(a["text"].lower().count("lava trench"), 1)
                    self.assertIn("Jump across the deep pit from the near edge", a["sentences"][0]["text"])
                    self.assertIn("Jump across the lava trench", a["sentences"][1]["text"])
                    self.assertNotIn("sprint", a["text"].lower())
                    self.assertNotRegex(b["text"].lower(), r"pit|lava|trench|sprint|jump")
                    for variant in (a, b):
                        check_obstacle_hints(reference, variant, events=shown["events"])
                        self.assertEqual(variant["sentences"][-1]["text"], RETURN_CUE)
                        for s in variant["sentences"]:
                            self.assertEqual(variant["text"][slice(*s["char_span"])], s["text"])
        self.assertEqual(original, self.route)

    def test_legacy_three_block_trench_keeps_sprint_cue(self):
        from world_generation.obstacles import _gap_fields

        self._use_gaps()
        site = self.manifest["road_network"]["obstacles"][1]
        site.update(_gap_fields(site["center"], site["axis"], "lava_trench", legacy=True))
        self.route["obstacles"][1].update(site)
        shown = generate_from_data(self.manifest, self.route, self.config).instructions[0]
        self.assertIn("Sprint and jump across the lava trench", shown["text"])
        check_obstacle_hints(self.route, shown)
        # Earlier synthetic labels also have no explicit block geometry.
        self.route["obstacles"][1].pop("blocks")
        self.route["obstacles"][1].pop("block_states")
        check_obstacle_hints(self.route, shown)
        s = shown["sentences"][1]
        s["text"] = s["text"].replace("Sprint and jump", "Jump")
        shown["text"] = " ".join(s["text"] for s in shown["sentences"])
        with self.assertRaisesRegex(ValueError, "Wrong obstacle hint"):
            check_obstacle_hints(self.route, shown)

    def test_gap_readback_rejects_unnecessary_sprint_or_revealed_hazard(self):
        self._use_gaps()
        self.config.routes_path.parent.mkdir(parents=True)
        self.config.routes_path.write_text(json.dumps([self.route]), encoding="utf-8")
        self.config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        for mode in ("on", "off"):
            config = replace(self.config, obstacle_hint=mode, output_dir=mode)
            saved = generate_instructions(config).to_dict()
            self.assertEqual(verify_instructions(config)["num_instructions"], 3)
            variant = saved["routes"][0]["instructions"][0]
            if mode == "on":
                s = variant["sentences"][1]
                s["text"] = s["text"].replace("Jump across", "Sprint and jump across")
            else:
                variant["sentences"][0]["text"] += " Watch for the deep pit."
            variant["text"] = " ".join(s["text"] for s in variant["sentences"])
            with self.assertRaisesRegex(ValueError, "Wrong obstacle hint"):
                check_obstacle_hints(self.route, variant)
            config.output_path.write_text(json.dumps(saved), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_instructions(config)

    def test_landmark_order_matches_route(self):
        self.manifest["buildings"] = [
            dict(instance_id="farm", subcategory="farm", center=[9, 5, -2]),
            dict(instance_id="pen", subcategory="animal_pen", center=[34, 5, -23]),
        ]
        for returning in (False, True):
            config = replace(self.config, return_to_start=returning)
            for variant in generate_from_data(self.manifest, self.route, config).instructions:
                text = variant["text"]
                self.assertLess(text.index("the farm"), text.index("wooden post"))
                self.assertLess(text.index("wooden barrier"), text.index("the animal pen"))

    def test_obstacle_events_are_outbound_and_independent_of_hint_visibility(self):
        old = extract_events(self.route, self.manifest)
        self.assertFalse(any(e.type in ("BYPASS", "JUMP") for e in old))
        for granularity in ("anchor", "decision"):
            config = replace(self.config, granularity=granularity, return_to_start=True)
            shown, hidden = [generate_from_data(self.manifest, self.route, replace(config, obstacle_hint=mode))
                             .routes[0] for mode in ("on", "off")]
            events = shown["events"]
            self.assertEqual(events, hidden["events"])
            self.assertEqual([e["type"] for e in events], [
                "FOLLOW", "BYPASS", "FOLLOW", "JUNCTION", "FOLLOW", "JUMP", "FOLLOW",
                "WAYPOINT", "RETURN_TO_START"])
            self.assertEqual([events[i]["path_span"] for i in (1, 5)], [[16, 16], [48, 48]])
            self.assertEqual(events[1]["slots"], {"side": "right"})
            variant = hidden["instructions"][0]
            self.assertNotIn("wooden", variant["text"])
            self.assertEqual([s["event_span"] for s in variant["sentences"]], [[0, 4], [4, 8], [8, 9]])
            reference = return_route(self.route, hidden)
            check_obstacle_hints(reference, variant, events=events)
            bad = deepcopy(events)
            bad[1]["slots"]["side"] = "left"
            with self.assertRaisesRegex(ValueError, "Obstacle events"):
                check_obstacle_hints(reference, variant, events=bad)

    def test_simultaneous_landmark_and_obstacle_share_one_action(self):
        self.manifest["buildings"] = [
            dict(instance_id="farm", subcategory="farm", center=[16, 5, -3]),
        ]
        record = generate_from_data(self.manifest, self.route, self.config).routes[0]
        events = record["events"]
        self.assertEqual([e["type"] for e in events if e["route_index"] == 16],
                         ["BYPASS", "PASS_BUILDING", "FOLLOW"])
        for variant in record["instructions"]:
            first = variant["sentences"][0]
            self.assertIn("wooden post as you go by the farm on your left, then ", first["text"])
            bad = deepcopy(variant)
            sentence = bad["sentences"][0]
            sentence["text"] = sentence["text"].replace(" as you go by ", ", then go past ")
            bad["text"] = " ".join(s["text"] for s in bad["sentences"])
            with self.assertRaisesRegex(ValueError, "landmark and obstacle"):
                check_obstacle_hints(self.route, bad, events=events)

    def test_mixed_is_stable_per_route_and_does_not_change_hidden_text(self):
        routes = [dict(self.route, route_id=str(i)) for i in range(16)]
        config = replace(self.config, obstacle_hint="mixed")
        result = generate_from_data(self.manifest, routes, config)
        flags = {row["route_id"]: row["obstacle_hint"] for row in result.routes}
        self.assertEqual(set(flags.values()), {True, False})
        reverse = generate_from_data(self.manifest, routes[::-1], replace(config, num_variants=1))
        self.assertEqual(flags, {row["route_id"]: row["obstacle_hint"] for row in reverse.routes})
        for variant in result.instructions:
            self.assertIs(variant["obstacle_hint"], flags[variant["route_id"]])
            self.assertEqual("wooden" in variant["text"], variant["obstacle_hint"])
        hidden = generate_from_data(self.manifest, self.route, replace(self.config, obstacle_hint="off"))
        for p in (0, 1):
            output = generate_from_data(self.manifest, self.route, replace(config, hint_probability=p))
            self.assertIs(output.routes[0]["obstacle_hint"], bool(p))
            if p == 0:
                self.assertEqual(output.instructions, hidden.instructions)
        clear = dict(self.route)
        clear.pop("obstacles")
        roads = dict(self.manifest["road_network"], obstacles=[], obstacle_mode="none")
        plain = generate_from_data({"road_network": roads}, clear, self.config)
        for a, b in zip(plain.instructions, hidden.instructions):
            self.assertNotIn("obstacle_hint", a)
            self.assertEqual(a["text"], b["text"])

    def test_round_trip_mirrors_reference_and_only_prompts_outbound(self):
        for side, back in (("right", "left"), ("either", "either")):
            self.route["obstacles"][0]["side"] = side
            original = deepcopy(self.route)
            result = generate_from_data(self.manifest, self.route, replace(self.config, return_to_start=True))
            reference = return_route(self.route, result.routes[0])
            self.assertEqual(original, self.route)
            crossings = reference["obstacles"]
            self.assertEqual([o["path_index"] for o in crossings], [16, 48, 80, 112])
            self.assertEqual([o["direction"] for o in crossings[2:]], [[0, 1], [-1, 0]])
            self.assertEqual([o["side"] for o in crossings], [side, None, None, back])
            self.assertEqual(crossings[-1]["reference_side"], "left")
            for variant in result.instructions:
                check_obstacle_hints(reference, variant)
                first, last, cue = variant["sentences"]
                self.assertNotIn("stop", first["text"] + last["text"])
                self.assertIn("Jump over", last["text"])
                self.assertEqual(cue["text"], RETURN_CUE)
                self.assertEqual(variant["text"].count("wooden"), 2)

    def test_readback_rejects_wrong_side_missing_jump_and_changed_world(self):
        config = self.config
        config.routes_path.parent.mkdir(parents=True)
        config.routes_path.write_text(json.dumps([self.route]), encoding="utf-8")
        config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        saved = generate_instructions(config).to_dict()
        self.assertEqual(verify_instructions(InstructionConfig(config.map_dir))["num_instructions"], 3)
        for index, before, after in ((0, "right", "left"), (1, "Jump over", "Walk to")):
            bad = deepcopy(saved)
            variant = bad["routes"][0]["instructions"][1]
            sentence = variant["sentences"][index]
            sentence["text"] = sentence["text"].replace(before, after)
            variant["text"] = " ".join(s["text"] for s in variant["sentences"])
            with self.assertRaises(ValueError):
                check_obstacle_hints(self.route, variant)
            config.output_path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_instructions(config)
        config.output_path.write_text(json.dumps(saved), encoding="utf-8")
        self.manifest["road_network"]["obstacles"][0]["obstacle_id"] = "new"
        config.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        with self.assertRaises(ValueError):
            verify_instructions(config)
        with self.assertRaises(InstructionGenerationError):
            generate_instructions(config)

    def test_bad_controls(self):
        for p in (float("nan"), False, -0.1, 1.1):
            with self.assertRaises(ValueError):
                replace(self.config, hint_probability=p)
        with self.assertRaises(ValueError):
            replace(self.config, obstacle_hint="unknown")
