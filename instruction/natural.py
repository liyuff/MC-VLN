"""English directions from planned cues. Never change the route or select new landmarks."""

from .events import _road_heading, _xz
from .language import _make_rng, _with_side
from .obstacles import _action, _crossings, _spoken
from .relations import _axis, _delta


def plural_reference(ref):
    """Use the head of a label, e.g. a row of houses vs. the palm trees."""
    head = ref.split(" with ")[0].split(" of ")[0]
    return head.endswith("s") and not head.endswith("ss")


def _plain_pass(cue, events):
    if cue["group_id"] != "PAST_LANDMARK":
        return None
    eid = cue["slots"].get("landmark_event_id")
    for event in events[slice(*cue["event_span"])]:
        if event["event_id"] != eid or event["type"] != "PASS_BUILDING":
            continue
        meta, slots = event["metadata"], event["slots"]
        info = meta.get("landmark", {})
        side = slots.get("side")
        ref = slots["building_ref"]
        if (info.get("role") == "confirmation" and info.get("status") == "selected"
                and info.get("unique") and side in ("left", "right")
                and ref.startswith("the ") and " on your " not in ref
                and "building_ordinal" not in meta and "house_ordinal" not in meta
                and cue["slots"].get("landmark_ref") == _with_side(ref, side)):
            return event
    return None


def paired_pass(route, events, variant, first, second):
    """Coordinate two separately timed passes, even with an unspoken obstacle between."""
    if not first or first["path_span"][1] != second["path_span"][0]:
        return None
    a, b = _plain_pass(first, events), _plain_pass(second, events)
    if not a or not b:
        return None
    ref = a["slots"]["building_ref"]
    ids = [e["source_ids"].get("building_id") for e in (a, b)]
    # Use "another" only for singular, distinct instances with the same description.
    if (not all(ids) or ids[0] == ids[1] or b["slots"]["building_ref"] != ref
            or plural_reference(ref) or a["slots"]["side"] == b["slots"]["side"]):
        return None
    start, stop = first["path_span"][0], second["path_span"][1]
    path = route["path_world"]
    heading = _delta(_xz(path[start]), _xz(path[start+1]))
    if heading not in ((0, 1), (0, -1), (1, 0), (-1, 0)) or any(
            _delta(_xz(path[i]), _xz(path[i+1])) != heading for i in range(start+1, stop)):
        return None
    for event in events[first["event_span"][0]:second["event_span"][1]]:
        if event["type"] in ("JUMP", "BYPASS") and not variant.get("obstacle_hint"):
            continue
        if event["type"] == "JUNCTION":
            if event["slots"]["direction"] != "straight" or event["metadata"].get("road_relation"):
                return None
        elif event["type"] == "PASS_BUILDING":
            if event not in (a, b) and event["slots"]["building_ref"] == ref:
                return None
        elif event["type"] != "FOLLOW":
            return None
    return (f"Go straight past {first['slots']['landmark_ref']},",
            f"then past another on your {b['slots']['side']}.")


def preview_forms(direction, facts, actions):
    """Keep the actual turn relation. The reference must already be a selected landmark."""
    relation = facts.get("turn_relation")
    ref = facts["building_ref"]
    if relation not in ("before", "after", "alongside"):
        return ()
    name = _with_side(ref, facts.get("turn_side"))
    pronoun = "them" if plural_reference(ref) else "it"
    when = {"before": "just before you reach", "after": "just after you pass",
            "alongside": "when you're alongside"}[relation]
    lead = "".join(action[:1].upper() + action[1:] + ". " for action in actions)
    return tuple(f"{lead}{look} {name}. Turn {direction} {when} {pronoun}."
                 for look in ("Look for", "Watch for"))


def _t_shape(scene, path, junction):
    """A T approached from a crossbar still has a road ahead."""
    ids, i = junction["source_ids"], junction["route_index"]
    node = ids.get("node_id")
    exits = scene.exits.get(node, ())
    if len(exits) != 3 or junction["slots"].get("junction_kind") != "t_junction":
        return None
    point = _xz(path[i])
    u = _road_heading(scene, ids.get("incoming_segment_id"), node, True, point)
    heading = _axis(u or _delta(_xz(path[i-1]), point))
    if not heading:
        return None
    dx, dz = heading
    if exits == {(-dx, -dz), (-dz, dx), (dz, -dx)}:
        return "end"
    if heading in exits and (-dx, -dz) in exits:
        return "branch"
    return None


def _phrases(scene, route, window, cue, items):
    """Return supported forms only. Everything else keeps the checked source wording."""
    group, slots = cue["group_id"], cue["slots"]
    turns = [event for event in window if event["type"] == "JUNCTION"]
    if (len(turns) != 1 or turns[0]["route_index"] != cue["path_span"][1]
            or turns[0]["metadata"].get("road_relation") or "road_ref" in slots
            or any("interaction_hint" in item for item in items)
            or any(e["type"] in ("INTERACT", "WAIT_AND_PASS") for e in window)
            or any(k in e["metadata"] for e in window for k in ("house_ordinal", "building_ordinal"))):
        return None
    junction = turns[0]
    direction = junction["slots"]["direction"]
    if group == "TURN_BY" and "turn_locator" in slots:
        landmark = next((e for e in window if e["event_id"] == slots["landmark_event_id"]), None)
        # Split a long landmark description or a compound obstacle/turn cue.
        if (landmark and landmark["metadata"].get("landmark", {}).get("expected_visible_span")
                and (items or len(slots["landmark_ref"].split()) >= 5)):
            forms = preview_forms(direction, landmark["slots"], [_action(item) for item in items])
            if forms:
                return "preview", forms
    if items:
        return None
    approach = slots.get("approach_ref")
    if group == "JUNCTION_TURN" and slots.get("junction_ref") in (
            "the next T-junction", "the next crossroads", "the next intersection"):
        shape = _t_shape(scene, route["path_world"], junction)
        if shape == "end":
            prefix = f"Go past {approach}. " if approach else ""
            return "road_end", (f"{prefix}When the road ends in a T, turn {direction}.",
                                f"{prefix}Turn {direction} where the road ends in a T.")
        if shape == "branch":
            if approach:
                return "branch", (f"After you pass {approach}, take the next {direction}.",
                                  f"Go past {approach}, then take the next {direction}.")
            return "branch", (f"Take the next {direction}.", f"Turn {direction} at the next T-junction.")
        if approach:
            return "past_turn", (f"After you pass {approach}, turn {direction} at {slots['junction_ref']}.",
                                 f"Go past {approach}, then turn {direction} at {slots['junction_ref']}.")
    if approach and group == "JUNCTION_STRAIGHT" and slots.get("junction_ref") == "the next crossroads":
        return "past_cross", (f"After you pass {approach}, go straight through the next crossroads.",)
    if approach and group == "SIDE_ROAD":
        side = slots["side_road"]
        return "past_side", (f"Pass {approach} and keep straight at the side road on your {side}.",)
    if approach:
        return None
    if group == "SIDE_ROAD":
        side = slots["side_road"]
        return "side", (f"Keep straight past the side road on your {side}.",
                        f"Stay on this road as a path branches off to your {side}.",
                        f"Go straight past the path on your {side}.")
    if group == "PAST_LANDMARK":
        ref = slots["landmark_ref"]
        return "past", (f"Head straight past {ref}.", f"Keep going straight past {ref}.",
                        f"Go straight past {ref}.")
    if group == "JUNCTION_STRAIGHT" and slots.get("junction_ref") == "the next crossroads":
        return "cross", ("Go straight through the next crossroads.",
                         "Keep going straight at the next crossroads.")
    return None


def phrase_directions(route, events, variant, cues, scene):
    """Vary wording per language variant without drawing from route or obstacle RNGs."""
    rng = _make_rng(variant["seed"], variant["world_id"], variant["route_id"], variant["variant_id"])
    spoken = _spoken(route, variant.get("obstacle_hint"), variant.get("interaction_hint", "off"))
    previous = None
    last_used = {}
    for pos, (cue, items) in enumerate(_crossings(spoken, cues)):
        pair = (paired_pass(route, events, variant, previous, cue)
                if previous and previous["template_id"] != "natural_another" else None)
        if pair:
            previous.update(template_id="natural_pair", text=pair[0])
            cue.update(template_id="natural_another", text=pair[1])
        else:
            window = events[slice(*cue["event_span"])]
            result = _phrases(scene, route, window, cue, items)
            if result:
                kind, forms = result
                avoid = previous["text"].split()[0] if previous else ""
                choices = [i for i, s in enumerate(forms) if s.split()[0] != avoid]
                # A merged run already has its final wording. Vary the cue
                # before it too, so "Go straight" needn't repeat back to back.
                if pos + 1 < len(cues) and cues[pos+1]["group_id"] == "STRAIGHT_RUN":
                    following = cues[pos+1]["text"].split()[0]
                    choices = [i for i in choices if forms[i].split()[0] != following] or choices
                fresh = [i for i in choices if i != last_used.get(kind)]
                index = rng.choice(fresh or choices or range(len(forms)))
                last_used[kind] = index
                cue.update(template_id=f"natural_{kind}_{index+1:03d}", text=forms[index])
        previous = cue
