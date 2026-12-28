"""The optional English bank must preserve planning, cue boundaries and task difficulty."""

import io
import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from tempfile import TemporaryDirectory

from . import InstructionConfig, generate_from_data, verify_instructions
from . import test_numbered_turns, test_road_choices
from .__main__ import main
from .phrases import turn_forms
from .return_to_start import RETURN_CUE, return_route
from .test_granularity_validation import _reindex
from .test_natural import street
from .validation import check_record, check_sentence_windows
from .variants import _meaning
from .wording import _preview_allowed, expand_wording
from .events import build_scene_context


class WordingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = InstructionConfig(folder.name, seed=42, granularity="natural", landmark_mode="semantic",
                                     num_variants=3, wording_set="expanded")
        self.world, self.route = street(obstacle=True)

    def test_classic_default_and_settings(self):
        original = InstructionConfig(self.cfg.map_dir, seed=3)
        self.assertNotIn("wording_set", original.to_dict())
        self.assertEqual(original.wording_set, "classic")
        self.assertEqual(InstructionConfig(**self.cfg.to_dict()), self.cfg)
        with self.assertRaisesRegex(ValueError, "wording_set"):
            replace(original, wording_set="arbitrary")
        result = generate_from_data(self.world, self.route, replace(original, return_to_start=True))
        variant = result.instructions[0]
        self.assertTrue(variant["text"].endswith(RETURN_CUE))
        self.assertNotIn("wording_style", variant)

    def test_cli_archive_uses_saved_style_and_rejects_tampering(self):
        cfg = self.cfg
        cfg.routes_path.parent.mkdir(parents=True, exist_ok=True)
        cfg.manifest_path.write_text(json.dumps(self.world), encoding="utf8")
        cfg.routes_path.write_text(json.dumps(self.route), encoding="utf8")
        args = ["--map-dir", str(cfg.map_dir), "--landmark-mode", "semantic", "--seed", "42"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(args + ["--wording-set", "expanded", "--num-variants", "3"]), 0)
            self.assertEqual(main(args + ["--verify-only"]), 0)
        doc = json.loads(cfg.output_path.read_text(encoding="utf8"))
        self.assertEqual(doc["config"]["wording_set"], "expanded")
        doc["routes"][0]["instructions"][0]["wording_style"] = "grounded"
        cfg.output_path.write_text(json.dumps(doc), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "wording_style"):
            verify_instructions(replace(cfg, wording_set="classic"))

    def test_prefix_stable_and_distinct(self):
        a = generate_from_data(self.world, self.route, self.cfg)
        b = generate_from_data(self.world, self.route, replace(self.cfg, num_variants=8))
        self.assertEqual(a.instructions, b.instructions[:3])
        self.assertEqual([v["wording_style"] for v in a.instructions], ["concise", "natural", "grounded"])
        self.assertEqual(len({v["text"] for v in a.instructions}), 3)
        self.assertTrue(all("jump" not in v["text"].lower() for v in a.instructions))

    def test_actions_and_reference_windows_preserved(self):
        for granularity in ("anchor", "natural"):
            cfg = replace(self.cfg, return_to_start=True, obstacle_hint="on", granularity=granularity)
            classic = generate_from_data(self.world, self.route, replace(cfg, wording_set="classic"))
            result = generate_from_data(self.world, self.route, cfg)
            row = result.routes[0]
            self.assertEqual(row["events"], classic.routes[0]["events"])
            full = return_route(self.route, row)
            returns = set()
            for old, new in zip(classic.instructions, result.instructions):
                self.assertEqual(_meaning(old), _meaning(new))
                self.assertEqual(new["text"].lower().count("jump over the low wooden barrier"), 1)
                waypoint, back = new["sentences"][-2:]
                self.assertEqual(back["group_id"], "RETURN_TO_START")
                self.assertEqual(back["path_span"], [61, 122])
                self.assertNotIn("stop", waypoint["text"].lower())
                self.assertIn("stop", back["text"].lower())
                self.assertNotRegex(back["text"], r"\b(?:left|right|shop|jump|roadside)\b")
                returns.add(back["text"])
                check_sentence_windows(full, new, row["events"], [10, 42, 52, 61, 122], True)
            self.assertEqual(len(returns), 3)

    def test_only_new_cues_are_redrawn_in_a_partial_revision(self):
        rec = generate_from_data(self.world, self.route, self.cfg).routes[0]
        kept = deepcopy(rec["instructions"])
        scene = build_scene_context(self.world)
        for v in rec["instructions"]:
            v["sentences"][0]["template_id"] = "pending"
        expand_wording(self.route, rec, 995, scene)
        for v, old in zip(rec["instructions"], kept):
            self.assertEqual([s["text"] for s in v["sentences"][1:]],
                             [s["text"] for s in old["sentences"][1:]])
        check_record(self.route, rec, self.cfg)
        rec["instructions"][1]["sentences"][1]["text"] = "Go the other way."
        with self.assertRaisesRegex(ValueError, "retained wording"):
            expand_wording(self.route, rec, 995, scene)

    def test_return_is_a_single_verified_memory_cue(self):
        cfg = replace(self.cfg, return_to_start=True)
        record = generate_from_data(self.world, self.route, cfg).routes[0]
        for replacement in ("Take any path back.", "Turn left and stop.", RETURN_CUE, ""):
            changed = deepcopy(record)
            v = changed["instructions"][1]
            v["sentences"][-1]["text"] = replacement
            _reindex(v)
            with self.assertRaises(ValueError):
                check_record(self.route, changed, cfg)
        v = record["instructions"][0]
        del v["wording_set"]
        with self.assertRaisesRegex(ValueError, "wording set"):
            check_record(self.route, record, cfg)

    def test_previews_must_still_be_visible_after_prior_actions(self):
        cue = dict(path_span=[108, 116], slots={"landmark_event_id": "well"})
        info = dict(status="selected", expected_visible_span=[100, 107])
        landmark = dict(type="PASS_BUILDING", event_id="well", metadata={"landmark": info})
        self.assertFalse(_preview_allowed(cue, [landmark]))
        info["expected_visible_span"] = [101, 113]
        self.assertTrue(_preview_allowed(cue, [landmark]))
        barrier = dict(type="JUMP", event_id="bar", route_index=112)
        self.assertFalse(_preview_allowed(cue, [barrier, landmark]))
        info["status"] = "alternative"
        self.assertFalse(_preview_allowed(cue, [landmark]))

    def test_nearest_excludes_through_road_without_revealing_the_turn(self):
        case = test_road_choices.NearestCueTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        roads = case.manifest["road_network"]
        roads["nodes"].append(dict(id="e", world_pos=[0, 1, 12]))
        roads["segments"].append(dict(id="be", from_node="b", to_node="e"))
        for segment in roads["segments"]:
            segment["kind"] = "main"
        cfg = replace(case.cfg, num_variants=6, wording_set="expanded")
        record = generate_from_data(case.manifest, case.route, cfg).routes[0]
        for variant in record["instructions"]:
            cue = variant["sentences"][0]
            self.assertEqual(cue["group_id"], "NEAREST_ROAD")
            self.assertNotRegex(cue["text"].lower(), r"\b(left|right)\b")
            self.assertRegex(cue["text"].lower(), r"\bturns?\b")
            self.assertIn("the bakery", cue["text"])
        variant = record["instructions"][0]
        variant["sentences"][0]["text"] = "Turn onto the north road nearest to the bakery."
        _reindex(variant)
        with self.assertRaisesRegex(ValueError, "wording"):
            check_record(case.route, record, cfg)

    def test_counting_starts_at_the_straight_section_even_if_the_caption_is_later(self):
        slots = dict(building_ref="the fourth windmill on your left", turn_side="left",
                     turn_relation="before")
        for text in turn_forms("right", slots, 2, {"building_ordinal": 4}):
            self.assertIn("the start of this straight stretch", text)
            self.assertEqual(text.count("fourth windmill on your left"), 1)
            self.assertIn("just before", text.lower())
            self.assertNotIn("third", text)
        for text in turn_forms("right", slots, 0, {"building_ordinal": 4}):
            self.assertNotIn("start", text)

    def test_ordinal_turn_counts_and_no_hidden_second_locator(self):
        case = test_numbered_turns.NumberedTurnTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        cfg = replace(case.config, num_variants=6, wording_set="expanded")
        record = generate_from_data(case.world, case.route, cfg).routes[0]
        for variant in record["instructions"]:
            turn = next(c for c in variant["sentences"] if c["group_id"] == "TURN_BY")
            self.assertIn("the second house on your right", turn["text"])
            self.assertEqual(turn["text"].count("on your right"), 1)
            self.assertEqual(variant["landmark_counts"]["landmark_dependent_junctions"], 1)
        turn["text"] = turn["text"].replace("second house", "third house")
        _reindex(variant)
        with self.assertRaises(ValueError):
            check_record(case.route, record, cfg)
