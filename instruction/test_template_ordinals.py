"""Ordinal cues must be reproducible from a visible, ordered prefix."""
import unittest
from copy import deepcopy
from unittest.mock import patch

from . import InstructionConfig, InstructionGenerationError, generate_from_data
from .count_prompts import MissingCountStart, add_count_prompts, navigation_only
from .events import build_scene_context, extract_events
from .house_ordinals import count_templates
from .test_house_instructions import street
from .validation import check_events


def mills(count=4):
    manifest, route = street()
    manifest["spec"] = dict(ordinal_mode="on", ordinal_template="mill.a", ordinal_count=count)
    nav = dict(can_be_landmark=True, can_be_destination=True, can_be_ordinal=True)
    manifest["buildings"] = [
        dict(instance_id=bid, template_id="mill.a", building_ref="the windmill",
             center=[x, 5, 4], navigation=nav.copy(), structure_kind="complete_building")
        for bid, x in (("m0", 5), ("m1", 10), ("h1", 15), ("h2", 20))]
    return manifest, route


class TemplateOrdinalTests(unittest.TestCase):
    def render(self, world, route, hidden=None, **options):
        config = InstructionConfig(".", seed=21, num_variants=2, landmark_mode="voxel", **options)
        with patch("instruction.visibility.VisibilityIndex") as factory:
            def visible(bid, path, start, end):
                return None if hidden == bid else [end - 4, end - 1]
            factory.return_value.visible_span.side_effect = visible
            return generate_from_data(world, route, config)

    def test_fourth_turn_has_three_predecessors_and_an_unambiguous_arrival(self):
        world, route = mills()
        for granularity in ("anchor", "decision"):
            data = self.render(world, route, granularity=granularity)
            for variant in data.instructions:
                self.assertIn("the fourth windmill on your right", variant["text"])
                self.assertIn("that windmill", variant["text"])
                self.assertNotIn("on your right on your right", variant["text"])
                self.assertNotIn("house", variant["text"])
            events = data.routes[0]["events"]
            event, = (e for e in events if "building_ordinal" in e["metadata"])
            meta = event["metadata"]
            self.assertEqual(meta["counted_building_ids"], ["m0", "m1", "h1", "h2"])
            self.assertEqual(meta["counted_building_indices"], [5, 10, 15, 20])
            self.assertEqual(meta["ordinal_template_id"], "mill.a")
            self.assertEqual(len(meta["counted_visible_spans"]), 4)
            meta["counted_building_ids"][0] = "m1"
            with self.assertRaisesRegex(ValueError, "ordinal"):
                check_events(route["path_world"], events, False)

    def test_departure_prompt_precedes_first_match_and_keeps_legacy_replay(self):
        world, route = mills()
        for granularity, wording in (("anchor", "classic"), ("natural", "classic"),
                                     ("natural", "expanded")):
            with self.subTest(granularity=granularity, wording=wording):
                options = dict(granularity=granularity, wording_set=wording)
                current = self.render(world, route, **options)
                old = self.render(world, route, count_prompt_version=1, **options)
                self.assertNotIn("count_prompt_version", old.config)
                self.assertEqual(current.config["count_prompt_version"], 2)
                prefix = "From the starting point, count each windmill on your right. "
                self.assertEqual(old.routes[0]["events"], current.routes[0]["events"])
                for before, after in zip(old.instructions, current.instructions):
                    self.assertNotIn("count each", before["text"])
                    self.assertTrue(after["sentences"][0]["text"].startswith(prefix))
                    self.assertEqual(after["text"].count("count each"), 1)
                    self.assertEqual(after["text"].count("the fourth windmill"), 1)
                    self.assertNotIn("start of this straight stretch", after["text"])
                    self.assertEqual([s["path_span"] for s in before["sentences"]],
                                     [s["path_span"] for s in after["sentences"]])
                    for cue in after["sentences"]:
                        self.assertEqual(after["text"][slice(*cue["char_span"])], cue["text"])

    def test_turn_origin_ignores_straight_junctions_and_return(self):
        route = dict(path_world=[[0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 0, 1],
                                 [2, 0, 2], [2, 0, 3], [2, 0, 4]])
        meta = dict(landmark={"status": "selected"}, building_ordinal=2, ordinal_side="left",
                    count_from_index=2, ordinal_name="snowman", counted_building_indices=[3, 6])
        events = [dict(type="JUNCTION", route_index=2, metadata={},
                       slots=dict(direction="right", junction_kind="t_junction")),
                  dict(type="JUNCTION", route_index=4, metadata={}, slots=dict(direction="straight")),
                  dict(type="LANDMARK", route_index=6, metadata=meta, slots={})]
        variant = dict(count_prompt_version=2, sentences=[
            dict(path_span=[0, 2], group_id="TURN", text="Turn right at the T-junction."),
            dict(path_span=[2, 4], group_id="STRAIGHT", text="Go straight."),
            dict(path_span=[4, 6], group_id="TURN_BY", text="Turn at the second snowman on your left."),
            dict(path_span=[6, 12], group_id="RETURN_TO_START", text="Return to the start.")])
        add_count_prompts(route, events, variant)
        prefix = "After the right turn at the T-junction, count each snowman on your left. "
        self.assertEqual(variant["sentences"][1]["text"], prefix + "Go straight.")
        self.assertEqual(variant["text"].count("count each"), 1)
        stripped = navigation_only(route, events, variant)
        self.assertEqual(stripped["text"], variant["text"].replace(prefix, ""))
        for changed in ("", prefix * 2, prefix.replace("left", "right"),
                        prefix.replace("right", "left"), prefix.replace("snowman", "windmill")):
            bad = deepcopy(variant)
            for item in [bad, bad["sentences"][1]]:
                item["text"] = item["text"].replace(prefix, changed)
            with self.assertRaises(ValueError):
                navigation_only(route, events, bad)
        with self.assertRaises(MissingCountStart):
            add_count_prompts(route, events[1:], stripped)
        meta["count_from_index"] = 4
        with self.assertRaises(ValueError):
            add_count_prompts(route, events, stripped)

    def test_hidden_predecessor_and_unverified_modes_are_rejected(self):
        world, route = mills()
        for hidden in ("m0", "m1", "h1", "h2"):
            with self.subTest(hidden=hidden), self.assertRaises(InstructionGenerationError):
                self.render(world, route, hidden)
        for mode in ("semantic", "legacy"):
            with self.assertRaisesRegex(ValueError, "voxel"):
                generate_from_data(world, route, InstructionConfig(".", landmark_mode=mode))

    def test_same_spelling_different_model_or_palette_does_not_count(self):
        for change in (dict(template_id="mill.b"), dict(palette_index=1),
                       dict(worldgen_tier="prop"), dict(navigation={"can_be_ordinal": False})):
            world, route = mills()
            world["buildings"][1].update(change)
            with self.assertRaises(InstructionGenerationError):
                self.render(world, route)
        world, route = mills()
        namesake = dict(world["buildings"][0], template_id="mill.b", instance_id="other", center=[7, 5, 4])
        world["buildings"].append(namesake)
        with self.assertRaises(InstructionGenerationError):
            self.render(world, route)
        namesake["center"][2] *= -1  # The other side is independent.
        self.assertIn("fourth windmill", self.render(world, route).instructions[0]["text"])

    def test_turn_resets_order_and_overlapping_prefix_is_unusable(self):
        world, route = mills()
        scene = build_scene_context(world)
        points = [p[::2] for p in route["path_world"]]
        self.assertFalse(list(count_templates(points[6:], scene, 6)))
        self.assertFalse(list(count_templates(points[:10] + [(9, 1), (10, 1)] + points[10:], scene, 6)))
        world["buildings"][0]["footprint_xz"] = {"min": [3, 2], "max": [10, 5]}
        self.assertFalse(list(count_templates(points, build_scene_context(world), 6)))

    def test_explicit_off_overrides_the_old_house_flag(self):
        world, route = street()
        world["spec"] = {"ordinal_mode": "off"}
        events = extract_events(route, world)
        self.assertFalse(any(e.metadata.get("house_ordinal") or e.metadata.get("building_ordinal")
                             for e in events))

    def test_off_does_not_change_archived_house_replay(self):
        from common.world_context import WorldContext
        world, route = street()
        context = WorldContext(world, ".")
        config = InstructionConfig(".", seed=43, ordinal_mode="off", landmark_mode="semantic")
        # Without a number the identical house entrances no longer identify a unique goal.
        with self.assertRaisesRegex(InstructionGenerationError, "destination_ambiguous"):
            generate_from_data(context, route, config)
        plain = generate_from_data(context, dict(route, goal_building_id=None), config)
        self.assertFalse(any("house_ordinal" in e["metadata"] for e in plain.routes[0]["events"]))
        self.assertEqual(context.scene.ordinal_mode, "legacy")
        archived = generate_from_data(context, route, InstructionConfig(".", seed=43, landmark_mode="semantic"))
        self.assertIn("second house", archived.instructions[0]["text"])

    def test_automatic_mode_keeps_one_count_per_straight_approach(self):
        world, route = mills()
        del world["spec"]["ordinal_count"]
        result = self.render(world, route)
        for variant in result.instructions:
            self.assertIn("the fourth windmill", variant["text"])
            self.assertNotIn("second windmill", variant["text"])
            self.assertNotIn("third windmill", variant["text"])

    def test_ordinary_house_cannot_sneak_into_a_counting_world(self):
        world, route = mills()
        world["buildings"][1]["building_ref"] = "the house"
        with self.assertRaisesRegex(ValueError, "ordinary houses"):
            extract_events(route, world)

    def test_destination_permission_is_independent_of_the_name(self):
        world, route = mills()
        world["buildings"][-1]["navigation"]["can_be_destination"] = False
        with self.assertRaisesRegex(InstructionGenerationError, "destination_not_permitted"):
            self.render(world, route)
