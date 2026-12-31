"""Check navigation labels independently of the renderer, before publishing a batch."""

from itertools import accumulate
from math import atan2, degrees, isfinite
import re

from .connectors import entrance_turns
from .count_prompts import navigation_only, selected_counts
from .events import _anchor_lookup
from .house_ordinals import ordinal
from .intervals import can_merge, counted_run
from .landmarks import sentence_mentions
from .natural import paired_pass, preview_forms
from .obstacles import _action, _spoken, check_obstacle_hints, interaction_hint, route_hint
from .return_to_start import RETURN_CUE, TASK
from .road_choices import winning_gap


def check_route(route, anchors, scene):
    """Validate the route fields used to position cues, including optional legacy fields."""
    path = route["path_world"]
    if len(path) < 2 or any(len(p) != 3 or not all(isfinite(x) for x in p) for p in path):
        raise ValueError("path_world must contain at least two finite XYZ positions")
    if route.get("num_steps", len(path) - 1) != len(path) - 1:
        raise ValueError("num_steps does not match path_world")
    if "path_grid" in route:
        grid = route["path_grid"]
        if len(grid) != len(path):
            raise ValueError("path_grid and path_world have different lengths")
        x0, z0 = path[0][0] - grid[0][0], path[0][2] - grid[0][1]
        for i, ((x, z), point) in enumerate(zip(grid, path)):
            if (point[0], point[2]) != (x + x0, z + z0):
                raise ValueError(f"path_world[{i}] disagrees with path_grid")
    ids = route.get("anchor_ids")
    if not ids:
        return
    if (route.get("start_anchor_id", ids[0]) != ids[0]
            or route.get("goal_anchor_id", ids[-1]) != ids[-1]):
        raise ValueError("start/goal anchor does not match anchor_ids")
    if "edge_distances" in route:
        # extract_events also checks interval count, positive lengths and total.
        lookup = _anchor_lookup(route, anchors)
        for key, step in zip(ids, accumulate(route["edge_distances"], initial=0)):
            anchor = lookup.get(str(key), {})
            pos = anchor.get("world_pos")
            if pos is not None and (not 0 <= step < len(path) or list(pos) != list(path[step])):
                raise ValueError(f"anchor {key} is not at path_world[{step}]")
            # Native route anchors carry a typed reference to the manifest.
            # Older inputs can omit this reference or carry only a route_index.
            source = str(anchor.get("source_id"))
            if anchor.get("source_kind") == "road_node":
                node = scene.nodes.get(source)
                if node is None or (node.get("world_pos") is not None and
                                    list(node["world_pos"]) != list(path[step])):
                    raise ValueError(f"anchor {key} disagrees with map node {source}")
            elif anchor.get("source_kind") == "building":
                entries = scene.building_entrances.get(source, [])
                if not any(e.get("approach_world_pos") is not None and
                           list(e["approach_world_pos"]) == list(path[step]) for e in entries):
                    raise ValueError(f"anchor {key} has no matching entrance on building {source}")


def _check_ordinal(event):
    """An ordinal must identify a distinct, ordered prefix ending at the named instance."""
    meta = event["metadata"]
    if "building_ordinal" in meta:
        n, side = meta["building_ordinal"], meta["ordinal_side"]
        ids, steps = meta["counted_building_ids"], meta["counted_building_indices"]
        noun = meta["ordinal_name"]
        if (not meta.get("ordinal_template_id") or not noun or noun.casefold() == "house"
                or type(n) is not int or n < 2):
            raise ValueError("inconsistent building ordinal")
    else:
        n, side = meta["house_ordinal"], meta["house_side"]
        ids, steps = meta["counted_house_ids"], meta["counted_house_indices"]
        noun = "house"
    start = meta["count_from_index"]
    if (type(n) is not int or n < 1 or n != len(ids) or n != len(steps) or len(set(ids)) != n
            or side not in ("left", "right") or event["slots"].get("side") != side
            or event["slots"]["building_ref"] != f"the {ordinal(n)} {noun} on your {side}"
            or ids[-1] != event["source_ids"]["building_id"] or steps[-1] != event["route_index"]
            or not 0 <= start < steps[0] or any(a >= b for a, b in zip(steps, steps[1:]))):
        raise ValueError(f"{event['event_id']}: inconsistent house ordinal")


def _check_landmark_text(sentence, event, previous=None):
    """Bind selected names and ordinals to the utterance, allowing coordinated references."""
    slots = event["slots"]
    label = slots["building_ref"].casefold()
    if sentence["group_id"] == "SPUR_STOP" or "stop_after_turn" in event["metadata"]:
        if (event["type"] != "ARRIVE" or event["metadata"]["goal_kind"] != "building"
                or sentence["group_id"] != "SPUR_STOP" or sentence["text"] != "and stop there."
                or not previous or previous["group_id"] != "SPUR_TURN_STOP"
                or previous["slots"].get("landmark_event_id") != event["metadata"].get("stop_after_turn")
                or previous["slots"].get("landmark_ref") != slots["building_ref"]
                or not previous["text"].casefold().endswith("leading to " + label)):
            raise ValueError("spur stop does not refer to the preceding destination")
        return
    numbered = "building_ordinal" in event["metadata"] or "house_ordinal" in event["metadata"]
    if not numbered and event["type"] == "PASS_BUILDING":
        side = slots.get("turn_side") or slots.get("side")
        if side and not label.endswith((" on your left", " on your right")):
            label += " on your " + side
    text = sentence["text"].casefold()
    if re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", text):
        return
    noun, _, side = label.rpartition(" on your ")
    if sentence.get("group_id") == "STRAIGHT_RUN":
        refs = [s.casefold() for s in sentence["slots"].get("landmark_refs", [])]
        if (label in refs and re.search(r"(?<!\w)" + re.escape(noun) + r"(?=,| and then )", text)
                and re.search(r", (?:both|all) on your " + re.escape(side) + r"\b", text)):
            return
        if (len(refs) == 2 and label == refs[1] and refs[0].rpartition(" on your ")[0] == noun
                and f"past {refs[0]}, then past the one on your {side}." in text):
            return
    kind = "ordinal landmark" if numbered else "landmark"
    raise ValueError(f"{sentence['sentence_id']}: {kind} text does not match {label!r}")


def check_events(path, events, returning):
    end = len(path) - 1
    expected = ["WAYPOINT", "RETURN_TO_START"] if returning else ["ARRIVE"]
    terminal = [e["type"] for e in events if e["type"] in ("ARRIVE", "WAYPOINT", "RETURN_TO_START")]
    if terminal != expected or [e["type"] for e in events[-len(expected):]] != expected:
        raise ValueError("invalid arrival or return events")
    cursor = 0
    for index, event in enumerate(events, 1):
        name, kind = event["event_id"], event["type"]
        start, stop = event["path_span"]
        if (name != f"event_{index:04d}" or event["route_index"] != start or start != cursor
                or not 0 <= start <= end or list(event["world_pos"]) != list(path[start])):
            raise ValueError(f"{name}: event position or order disagrees with path_world")
        if kind == "FOLLOW":
            if not start < stop <= end:
                raise ValueError(f"{name}: invalid FOLLOW interval")
        elif kind == "RETURN_TO_START":
            if [start, stop] != [end, 2 * end]:
                raise ValueError(f"{name}: invalid return interval")
        elif stop != start or (kind in ("ARRIVE", "WAYPOINT") and start != end):
            raise ValueError(f"{name}: invalid point event")
        if kind == "PASS_BUILDING" and {"building_ordinal", "counted_house_indices",
                                         "counted_building_indices"}.intersection(event.get("metadata", {})):
            _check_ordinal(event)
        if kind == "JUNCTION":
            # Decisions follow the signed road heading, not each one-block lane adjustment.
            angle = event["metadata"]["turn_angle_degrees"]
            direction = "straight" if abs(angle) <= 30 else "right" if angle > 0 else "left"
            if (not isfinite(angle) or event["slots"]["direction"] != direction
                    or (event["slots"].get("junction_kind") == "bend" and direction == "straight")):
                raise ValueError(f"{name}: direction disagrees with junction heading")
            transition = event["slots"].get("diagonal_transition")
            if transition:
                if not 0 < start < end:
                    raise ValueError(f"{name}: missing diagonal approach or departure")
                a, b, c = path[start-1:start+2]
                dx, dz = b[0]-a[0], b[2]-a[2]
                ex, ez = c[0]-b[0], c[2]-b[2]
                measured = degrees(atan2(dx*ez - dz*ex, dx*ex + dz*ez))
                if (abs(angle) != 45 or angle != measured
                        or transition != ("enter" if ex and ez else "exit")):
                    raise ValueError(f"{name}: expected a 45-degree diagonal turn")
        cursor = stop


_TURN = re.compile(
    r"\b(?:bear |turn (?:slightly )?|take (?:a |the next )|make a (?=(?:left|right) turn\b)|"
    r"follow the bend to the |follow the road as it bends |"
    r"follow the road around the (?=(?:left|right) bend\b))(left|right)\b", re.I,
)


def _decision_ends(route, variant, events, ends):
    """Consume whole reference edges, including a standalone return if present."""
    if not ends:
        raise ValueError(f"{variant['granularity']} granularity requires anchor intervals")
    stops = []
    edge = start = 0
    for sentence in variant["sentences"]:
        first, stop = sentence["path_span"]
        if first != start or edge >= len(ends):
            raise ValueError("non-contiguous decision intervals")
        merged = stop != ends[edge]
        if merged:
            allowed = can_merge(route, events, start, stop)
            if not allowed and variant["granularity"] == "natural":
                wording = counted_run(route, events, start, stop)
                allowed = bool(wording and wording == sentence["text"])
            if (not allowed
                    or sentence.get("group_id") != "STRAIGHT_RUN"
                    or not (sentence.get("template_id") == "straight_run"
                            or (variant.get("wording_set") == "expanded"
                                and sentence["template_id"].startswith("expanded_v1.")))
                    or sentence.get("slots", {}).get("direction") != "straight"
                    or not re.search(r"\bstraight\b", sentence["text"], re.I)
                    or _TURN.search(sentence["text"])):
                raise ValueError("invalid merge across anchor intervals")
            edge = ends.index(stop, edge)
        elif sentence.get("group_id") == "STRAIGHT_RUN" or sentence.get("template_id") == "straight_run":
            raise ValueError("straight run must combine at least two intervals")
        stops.append(stop)
        edge += 1
        start = stop
    if edge != len(ends):
        raise ValueError("incomplete decision intervals")
    return stops


def _check_nearest(sentence, event, variant):
    data = event["metadata"].get("road_relation")
    ids, slots = event["source_ids"], sentence["slots"]
    if not data or sentence["group_id"] != "NEAREST_ROAD":
        raise ValueError("missing nearest-road evidence or instruction")
    target = ids.get("outgoing_segment_id")
    if "excluded_straight_segment_id" in data:
        straight = data["excluded_straight_segment_id"]
        if (not straight or straight in data["distances"] or straight == ids.get("incoming_segment_id")
                or event["slots"]["direction"] == "straight"):
            raise ValueError("invalid nearest-road main continuation")
    ref = data["building_ref"]
    info = event["metadata"].get("landmark", {})
    gap = winning_gap(data["distances"], target, data["min_gap"], data["max_distance"])
    if (gap is None or gap != data["gap"] or data["min_gap"] < 0
            or ids.get("incoming_segment_id") in data["distances"]
            or target != data["outgoing_segment_id"] or ids.get("building_id") != data["building_id"]
            or variant.get("landmark_planning", {}).get("mode") != "voxel"
            or info.get("status") != "selected" or info.get("role") != "decision"
            or slots.get("landmark_event_id") != event["event_id"] or slots.get("landmark_ref") != ref
            or slots.get("direction") != event["slots"]["direction"]
            or slots.get("diagonal_transition") != event["slots"].get("diagonal_transition")
            or not re.search(r"\b(?:closest|nearest) to " + re.escape(ref) + r"\.$", sentence["text"], re.I)
            or _TURN.search(sentence["text"])):
        raise ValueError("invalid nearest-road decision")


def _check_natural(route, variant, events, index, window):
    """Validate cross-cue references and split turns even in a packaged capture."""
    cues = variant["sentences"]
    cue = cues[index]
    tag = cue["template_id"]
    if variant["granularity"] != "natural":
        raise ValueError("natural template outside natural granularity")
    if tag == "natural_pair":
        if index + 1 == len(cues) or cues[index+1]["template_id"] != "natural_another":
            raise ValueError("missing second landmark")
    elif tag == "natural_another":
        previous = cues[index-1] if index else None
        if (not previous or previous["template_id"] != "natural_pair"
                or paired_pass(route, events, variant, previous, cue) != (previous["text"], cue["text"])):
            raise ValueError("unresolved reference to another landmark")
    elif tag.startswith("natural_preview_"):
        slots = cue["slots"]
        source = next((e for e in window if e["type"] == "PASS_BUILDING"
                       and e["event_id"] == slots.get("landmark_event_id")), None)
        start, end = cue["path_span"]
        spoken = _spoken(route, variant.get("obstacle_hint"), variant.get("interaction_hint", "off"))
        actions = [_action(x) for x in spoken if start <= x["path_index"] < end]
        if (not source or cue["group_id"] != "TURN_BY"
                or source["slots"]["building_ref"] != slots.get("landmark_ref")
                or not source["metadata"].get("landmark", {}).get("expected_visible_span")
                or cue["text"] not in preview_forms(slots.get("direction"), source["slots"], actions)):
            raise ValueError("invalid landmark preview or turn relation")


def check_connector_turns(route, events):
    """Recompute the required maneuver from the verified outbound path."""
    expected = list(entrance_turns(route))
    found = [e for e in events if e["type"] == "CONNECTOR_TURN"]
    if len(expected) != len(found):
        raise ValueError("Missing or extra entrance connector turn. Regenerate the instructions.")
    for (at, direction, joining, building, segment), event in zip(expected, found):
        slots = event["slots"]
        if (event["route_index"] != at or slots.get("direction") != direction
                or slots.get("connector") != ("join" if joining else "leave")
                or event["source_ids"].get("building_id") != building
                or event["source_ids"].get("road_segment_id") != segment
                or event["metadata"].get("turn_angle_degrees") != (90 if direction == "right" else -90)):
            raise ValueError("Entrance connector turn disagrees with path")
    return [row[0] for row in expected]


def check_sentence_windows(route, variant, events, ends, returning):
    """Validate text and event coverage and return the accepted sentence endpoints."""
    variant = navigation_only(route, events, variant)
    sentences = variant["sentences"]
    granularity = variant.get("granularity", "anchor")
    if any(e["type"] == "CONNECTOR_TURN" for e in events):
        ends = sorted(ends + check_connector_turns(route, events))
    if granularity in ("natural", "decision"):
        ends = _decision_ends(route, variant, events, ends)
    elif (granularity != "anchor" or any(s.get("group_id") == "STRAIGHT_RUN"
                                         or s.get("template_id") == "straight_run" for s in sentences)):
        raise ValueError("invalid sentence granularity")
    if not sentences or variant["template_ids"] != [s["template_id"] for s in sentences]:
        raise ValueError("missing sentence or mismatched template_ids")
    if ends and len(sentences) != len(ends):
        raise ValueError("sentence count does not match the route intervals")
    cursor = char = 0
    for index, sentence in enumerate(sentences):
        name, text = sentence["sentence_id"], sentence["text"]
        if (name != f"sentence_{index+1:04d}" or not text.strip()
                or sentence["char_span"] != [char, char + len(text)]
                or variant["text"][char:char + len(text)] != text):
            raise ValueError(f"{name}: invalid sentence text or char_span")
        char += len(text) + 1
        first, last = sentence["event_span"]
        window = events[first:last]
        if (first != cursor or not first < last <= len(events)
                or sentence["event_ids"] != [e["event_id"] for e in window]):
            raise ValueError(f"{name}: missing, repeated or out-of-order events")
        if sentence["template_id"].startswith("natural_"):
            _check_natural(route, variant, events, index, window)
        for event in window:
            meta = event["metadata"]
            if (meta.get("landmark", {}).get("status") == "selected"
                    and "building_ref" in event["slots"]):
                if (sentence["template_id"] == "natural_another"
                        and sentence["slots"]["landmark_event_id"] == event["event_id"]):
                    continue  # The exact pair, sides and antecedent were checked above.
                _check_landmark_text(sentence, event, sentences[index-1] if index else None)
        if variant.get("landmark_planning"):
            mentions = sentence_mentions(window)
            if sentence.get("landmark_mentions", []) != mentions:
                raise ValueError(f"{name}: landmark mentions do not match the selected events")
            for event in window:
                info = event["metadata"].get("landmark")
                if not info or info["status"] != "selected":
                    continue
                visible = info["expected_visible_span"]
                meta = event["metadata"]
                if "building_ordinal" in meta and variant["landmark_planning"]["mode"] != "voxel":
                    raise ValueError(f"{name}: building ordinal requires voxel evidence")
                steps = meta.get("counted_building_indices", meta.get("counted_house_indices"))
                if variant["landmark_planning"]["mode"] == "voxel" and steps is not None:
                    spans = meta.get("counted_visible_spans", [])
                    if (not spans or len(spans) != len(steps) or spans[-1] != visible
                            or any(not span or not meta["count_from_index"] <= span[0] < span[1] < at
                                   for span, at in zip(spans, steps))):
                        raise ValueError(f"{name}: missing view of a counted house")
                if (not info["unique"] or (variant["landmark_planning"]["mode"] == "voxel"
                        and not (visible and 0 <= visible[0] < visible[1] < event["route_index"]))):
                    raise ValueError(f"{name}: ambiguous landmark or invalid visibility window")
        span = [window[0]["path_span"][0], window[-1]["path_span"][1]]
        if (sentence["path_span"] != span
                or (granularity != "anchor" and window[0]["type"] not in ("FOLLOW", "RETURN_TO_START"))
                or (ends and span != [ends[index-1] if index else 0, ends[index]])):
            raise ValueError(f"{name}: path_span does not match events or anchors")
        if sentence["group_id"] == "NEAREST_ROAD" and not any(
                e["type"] == "JUNCTION" and e["route_index"] == span[1] for e in window):
            raise ValueError("nearest-road instruction without a junction")
        for event in window:
            if event["type"] == "CONNECTOR_TURN":
                facts = event["slots"]
                direction = facts["direction"]
                if (sentence["group_id"] != "CONNECTOR_TURN" or event["route_index"] != span[1]
                        or sentence["template_id"] != "connector_" + facts["connector"]
                        or sentence["slots"].get("direction") != direction
                        or _TURN.findall(text.lower()) != [direction]
                        or (facts["connector"] == "join" and "onto it" not in text)
                        or (facts["connector"] == "leave" and "off the road" not in text)):
                    raise ValueError(f"{name}: invalid entrance connector maneuver")
            if event["type"] == "JUNCTION" and event["route_index"] == span[1]:
                if event["metadata"].get("road_relation") or sentence["group_id"] == "NEAREST_ROAD":
                    _check_nearest(sentence, event, variant)
                    continue
                direction = event["slots"]["direction"]
                # A building on your left or a bypass on the left is not a left turn.
                commands = _TURN.findall(text.lower())
                if direction == "straight" and commands:
                    raise ValueError(f"{name}: unexpected turn on a straight segment")
                if direction != "straight" and (sentence["slots"].get("direction") != direction
                                                 or not commands or commands[-1] != direction):
                    raise ValueError(f"{name}: expected a {direction} turn")
                transition = event["slots"].get("diagonal_transition")
                if transition and (sentence["slots"].get("diagonal_transition") != transition
                                   or not re.search(rf"\b(?:bear|turn slightly) {direction}\b", text, re.I)):
                    raise ValueError(f"{name}: missing 45-degree maneuver")
        cursor = last
    if cursor != len(events) or variant["text"] != " ".join(s["text"] for s in sentences):
        raise ValueError("incomplete event coverage or inconsistent full text")
    if ("wording_set" in variant or "wording_style" in variant
            or any(t.startswith("expanded_v1.") for t in variant["template_ids"])):
        from .wording import check_expanded
        check_expanded(route, events, variant, returning)
    elif returning and (sentences[-1]["text"] != RETURN_CUE or variant["text"].count(RETURN_CUE) != 1):
        raise ValueError("expected exactly one final return cue")
    return ends


def check_record(route, record, config):
    events = record["events"]
    granularity = record.get("granularity", "anchor")
    if granularity != config.granularity:
        raise ValueError("record granularity differs from config")
    returning = config.return_to_start
    check_events(route["path_world"], events, returning)
    if config.connector_turn_version == 2:
        check_connector_turns(route, events)
    ends = list(accumulate(route.get("edge_distances", [])))
    if returning:
        n = len(route["path_world"]) - 1
        if (record["task"] != TASK or record["turnaround_index"] != n
                or record["turnaround_anchor_id"] != route["anchor_ids"][-1]
                or record["goal_anchor_id"] != route["anchor_ids"][0] or record["num_steps"] != 2 * n):
            raise ValueError("return task does not match the outbound route")
        ends.append(2 * n)
    if len(record["instructions"]) != config.num_variants:
        raise ValueError("incorrect number of language variants")
    if ((route.get("obstacles") or route.get("dynamic_obstacles"))
            and record.get("obstacle_hint") is not route_hint(record, config)):
        raise ValueError("Wrong obstacle_hint flag for this route and seed")
    if route.get("interactions") and record.get("interaction_hint") != interaction_hint(record, config):
        raise ValueError("Wrong interaction_hint for this route and seed")
    for i, variant in enumerate(record["instructions"]):
        expected_count_version = config.count_prompt_version if selected_counts(events) else 1
        if variant.get("count_prompt_version", 1) != expected_count_version:
            raise ValueError(f"variant {i}: count prompt version differs from config")
        if variant.get("wording_set", "classic") != config.wording_set:
            raise ValueError(f"variant {i}: wording set differs from config")
        if config.wording_set == "expanded" and variant.get("wording_version", 1) != config.wording_version:
            raise ValueError(f"variant {i}: wording version differs from config")
        if (variant["world_id"] != record["world_id"] or variant["route_id"] != record["route_id"]
                or variant["variant_id"] != i or variant["seed"] != config.seed):
            raise ValueError(f"variant {i}: wrong world, route, variant ID or seed")
        try:
            if variant.get("granularity", "anchor") != granularity:
                raise ValueError("inconsistent granularity across variants")
            check_sentence_windows(route, variant, events, ends, returning)
            if config.instruction_difficulty:
                count = sum(s["group_id"] == "NEAREST_ROAD" for s in variant["sentences"])
                if (count != variant["road_relation_counts"]["selected"]
                        or count < config.min_road_relation_decisions
                        or variant.get("instruction_difficulty") != config.instruction_difficulty):
                    raise ValueError("inconsistent road decision count or difficulty")
            if variant.get("obstacle_hint") is not record.get("obstacle_hint"):
                raise ValueError("Inconsistent obstacle_hint across variants")
            if variant.get("interaction_hint") != record.get("interaction_hint"):
                raise ValueError("Inconsistent interaction_hint across variants")
            check_obstacle_hints(route, variant, events=events)
        except ValueError as exc:
            raise ValueError(f"variant {i}: {exc}") from exc
