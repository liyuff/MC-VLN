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
from common.interactions import encounters, reference_path, validate_interactions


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
        with self.assertRaises(ValueError):
            replace(self.config, interaction_hint="unknown")

    def _doors(self, *, keep_jump=False):
        # Travel east, then north. The outbound button is on the right.
        gates = [dict(interaction_id="g1", kind="button", center=[16, 5, 0], axis="x",
                      buttons=[[15, 6, 1], [17, 6, 1]])]
        self.route["obstacles"] = self.route["obstacles"][1:] if keep_jump else []
        roads = self.manifest["road_network"]
        roads["obstacles"] = roads["obstacles"][1:] if keep_jump else []
        roads["obstacle_mode"] = "jump" if keep_jump else "none"
        if not keep_jump:
            gates.append(dict(interaction_id="g2", kind="pressure_plate", center=[32, 5, -16],
                              axis="z", trigger=[34, 5, -13]))
        self.manifest["interactions"] = gates
        self.route["interactions"] = encounters(self.route, gates)
        if not keep_jump:
            self.route["reference_path_world"] = reference_path(self.route["path_world"], self.route["interactions"])

    def _remote_controls(self, side):
        self._doors()
        lever, plate = self.manifest["interactions"]
        lever.pop("buttons")
        lever.update(kind="lever", trigger=[13 + side, 6, 2 * side])
        plate["trigger"] = [32 + 2 * side, 5, -13 - side]
        self.route["interactions"] = encounters(self.route, [lever, plate])
        self.route["reference_path_world"] = reference_path(self.route["path_world"], self.route["interactions"])

    def test_remote_trigger_location_changes_only_the_execution_reference(self):
        for hint, granularity in product(("explicit", "partial", "off", "mixed"), ("anchor", "decision")):
            cfg = replace(self.config, interaction_hint=hint, granularity=granularity, return_to_start=True)
            self._remote_controls(1)
            shown = generate_from_data(self.manifest, self.route, cfg).routes[0]
            source = self.route["reference_path_world"]
            self._remote_controls(-1)
            record = generate_from_data(self.manifest, self.route, cfg).routes[0]
            self.assertEqual(shown, record)
            self.assertNotRegex(json.dumps(record), "trigger|branch_index|reference_path_world|visit")
            reference = self.route["reference_path_world"]
            self.assertNotEqual(source, reference)
            expanded = return_route(self.route, record)
            self.assertEqual(expanded["reference_path_world"], reference + reference[-2::-1])
            self.assertEqual(expanded["num_steps"], 128)
            validate_interactions(expanded, self.manifest)
            points = [e for e in record["events"] if e["type"] == "INTERACT"]
            self.assertEqual([e["route_index"] for e in points], [16, 48])
            self.assertEqual([e["slots"] for e in points], [{"kind": "lever"}, {"kind": "pressure_plate"}])
            for variant in record["instructions"]:
                level = variant["interaction_hint"]
                text = variant["text"].lower()
                self.assertNotIn("in front of", text)
                self.assertEqual(text.count("door"), 0 if level == "off" else 2)
                for action in ("flip the lever", "step on the pressure plate"):
                    prompt = f"find and {action} to open the iron door, then walk through it"
                    self.assertEqual(text.count(prompt), int(level == "explicit"))
                if level != "explicit":
                    self.assertNotRegex(text, "lever|pressure plate")
                self.assertEqual(variant["sentences"][-1]["text"], RETURN_CUE)
                check_obstacle_hints(expanded, variant, events=record["events"])

    def test_remote_control_metadata_and_locator_tampering(self):
        self._remote_controls(1)
        record = generate_from_data(self.manifest, self.route, self.config).routes[0]
        variant = record["instructions"][0]
        for field in ("slots", "metadata", "source_ids", None):
            events = deepcopy(record["events"])
            point = next(e for e in events if e["type"] == "INTERACT")
            (point[field] if field else point)["trigger"] = [9, 6, 4]
            with self.assertRaisesRegex(ValueError, "Interaction event"):
                check_obstacle_hints(self.route, variant, events=events)
        for change in ("Look to your left. ", "Walk five blocks. ", "By the farm, "):
            bad = deepcopy(variant)
            bad["sentences"][0]["text"] = change + bad["sentences"][0]["text"]
            bad["text"] = " ".join(s["text"] for s in bad["sentences"])
            with self.assertRaisesRegex(ValueError, "Wrong interaction hint"):
                check_obstacle_hints(self.route, bad, events=record["events"])
        self.route["reference_path_world"] = self.route["path_world"]
        with self.assertRaises(InstructionGenerationError):
            generate_from_data(self.manifest, self.route, self.config)

    def test_interactions_preserve_landmark_order_and_return_cue(self):
        self._doors()
        self.manifest["buildings"] = [
            dict(instance_id="farm", subcategory="farm", center=[9, 5, -2]),
            dict(instance_id="pen", subcategory="animal_pen", center=[34, 5, -23]),
        ]
        original = deepcopy(self.route)
        for granularity in ("anchor", "decision"):
            cfg = replace(self.config, granularity=granularity, return_to_start=True)
            record = generate_from_data(self.manifest, self.route, cfg).routes[0]
            self.assertEqual(record["interaction_hint"], "explicit")
            events = [e for e in record["events"] if e["type"] == "INTERACT"]
            self.assertEqual([e["route_index"] for e in events], [16, 48])
            expanded = return_route(self.route, record)
            self.assertEqual(self.route, original)
            validate_interactions(expanded, self.manifest)
            self.assertEqual([g["path_index"] for g in expanded["interactions"]], [16, 48, 80, 112])
            self.assertEqual(expanded["interactions"][-1]["side"], "left")
            self.assertEqual(expanded["interactions"][-1]["button"], [17, 6, 1])
            for variant in record["instructions"]:
                first, second, back = variant["sentences"]
                self.assertLess(first["text"].index("the farm"), first["text"].index("button on your right"))
                self.assertLess(second["text"].index("pressure plate"), second["text"].index("the animal pen"))
                self.assertEqual(back["text"], RETURN_CUE)
                check_obstacle_hints(expanded, variant, events=record["events"])
                bad = deepcopy(variant)
                sentence = bad["sentences"][0]
                sentence["text"] = sentence["text"].replace("button on your right", "button on your left")
                bad["text"] = " ".join(s["text"] for s in bad["sentences"])
                with self.assertRaisesRegex(ValueError, "Wrong interaction hint"):
                    check_obstacle_hints(expanded, bad, events=record["events"])

    def test_independent_door_and_obstacle_levels(self):
        self._doors(keep_jump=True)
        gate = self.manifest["interactions"][0]
        gate.update(kind="wooden_door")
        gate.pop("buttons")
        self.route["interactions"] = encounters(self.route, [gate])
        baseline = None
        for obstacle in ("on", "off"):
            for level in ("explicit", "partial", "off"):
                cfg = replace(self.config, obstacle_hint=obstacle, interaction_hint=level)
                record = generate_from_data(self.manifest, self.route, cfg).routes[0]
                if baseline is None:
                    baseline = record["events"]
                self.assertEqual(record["events"], baseline)
                for variant in record["instructions"]:
                    text = variant["text"].lower()
                    self.assertEqual("right-click" in text, level == "explicit")
                    self.assertEqual("go through the door" in text, level == "partial")
                    self.assertEqual("door" in text, level != "off")
                    self.assertEqual("jump over" in text, obstacle == "on")
                    self.assertEqual(variant["interaction_hint"], level)
        bad = deepcopy(variant)
        bad["sentences"][0]["text"] += " Press the button."
        bad["text"] = " ".join(s["text"] for s in bad["sentences"])
        with self.assertRaisesRegex(ValueError, "Wrong interaction hint"):
            check_obstacle_hints(self.route, bad, events=baseline)

    def test_mixed_door_hints_replay_without_overwriting_other_prompts(self):
        self._doors()
        routes = [dict(self.route, route_id=str(i)) for i in range(18)]
        cfg = replace(self.config, interaction_hint="mixed")
        result = generate_from_data(self.manifest, routes, cfg)
        levels = {r["route_id"]: r["interaction_hint"] for r in result.routes}
        self.assertEqual(set(levels.values()), {"off", "partial", "explicit"})
        reversed_batch = generate_from_data(self.manifest, routes[::-1], replace(cfg, num_variants=1))
        self.assertEqual(levels, {r["route_id"]: r["interaction_hint"] for r in reversed_batch.routes})
        for variant in result.instructions:
            self.assertEqual(variant["interaction_hint"], levels[variant["route_id"]])
        cfg.routes_path.parent.mkdir(parents=True)
        cfg.routes_path.write_text(json.dumps([self.route]), encoding="utf-8")
        cfg.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        outputs = []
        for level in ("explicit", "partial", "off", "mixed"):
            config = replace(cfg, interaction_hint=level, output_dir=cfg.map_dir / level)
            generate_instructions(config)
            outputs.append(config)
        for config in outputs:
            replay = replace(config, interaction_hint="off", seed=123)
            self.assertEqual(verify_instructions(replay)["num_instructions"], 3)
        self.route["interactions"][0]["side"] = "left"
        with self.assertRaises(InstructionGenerationError):
            generate_from_data(self.manifest, self.route, cfg)
