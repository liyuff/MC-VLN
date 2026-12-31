"""Optional, deterministic rewording of complete, already planned navigation cues."""

from collections import Counter
from typing import NamedTuple

from .count_prompts import selected_counts
from .intervals import bridge_in_count, counted_run
from .language import _make_rng, _road_feature, _with_side, turn_locator
from .obstacles import _action, _crossings, _ordered_actions, _spoken
from .phrases import (STYLES, _cap, _lower, approach, bridge_approach, bridge_command,
                      count_context, forms)
from .terrain import bridge_crossing, fork_hint, slope_hint
from .variants import MAX_WORDING_RETRIES, _words

_PREFIX = "expanded_v1."
_LINKABLE = {"JUNCTION_TURN", "DIAGONAL_ENTER", "DIAGONAL_EXIT", "SPUR_PATH", "BEND"}


class _Choice(NamedTuple):
    template_id: str
    text: str
    maneuver: str
    # Keep template selection independent of added approach directions.
    original_lead: str = ""

    @property
    def lead(self):
        return self.original_lead or self.text.split()[0]


def _straight_run(cue, window, style, deck):
    """Reconstruct the ordered landmarks or counted junctions from the original edges."""
    junctions = [e for e in window if e["type"] == "JUNCTION"]
    if not 2 <= len(junctions) <= 3:
        return ()  # Retain the existing exact validator for longer counted runs.
    selected = {e["metadata"].get("edge_index"): e for e in window
                if e["type"] == "PASS_BUILDING"
                and e["metadata"].get("landmark", {}).get("status") == "selected"}
    refs, parts, positions = [], [], []
    for junction in junctions:
        slots = junction["slots"]
        landmark = selected.get(junction["metadata"].get("edge_index"))
        positions.append((landmark or junction)["route_index"])
        if landmark:
            ref = _with_side(landmark["slots"]["building_ref"], landmark["slots"].get("side"))
            parts.append("past " + ref)
            refs.append(ref)
        elif slots.get("side_road"):
            parts.append("past the side road on your " + slots["side_road"])
        else:
            parts.append("through " + _road_feature(slots, slots["junction_ref"]))
    if refs != cue["slots"]["landmark_refs"]:
        return ()
    leads = (("Go straight", "Keep straight"), ("Keep going straight", "Carry on straight"),
             ("Continue straight ahead", "Stay on this road and go straight"))[style]
    if not refs:
        if len(set(parts)) != 1:
            return ()
        count = "two" if len(junctions) == 2 else "three"
        if parts[0].startswith("past the side road"):
            tail = f"past the next {count} side roads on your {slots['side_road']}"
        else:
            noun = "crossroads" if parts[0] == "through the next crossroads" else "junctions"
            tail = f"through the next {count} {noun}"
        if deck:
            tail = bridge_in_count(tail, positions, deck)
    else:
        if deck:
            # Rejected candidates can be much earlier than the spoken landmark.
            before = sum(at <= deck[0] for at in positions)
            if before < len(positions) and positions[before] < deck[1]:
                parts[before] = "across the bridge " + parts[before]
            else:
                parts.insert(before, "across the bridge")
        link = ", then " if len(parts) == 2 else ", and then "
        tail = ", ".join(parts[:-1]) + link + parts[-1]
    return tuple(lead + " " + tail + "." for lead in leads)


def _grade(path, cue, window):
    """The reference stores the return in two formats, outbound only or mirrored."""
    a, b = cue["path_span"]
    if cue["group_id"] == "RETURN_TO_START":
        return slope_hint(path, a, 0 if b >= len(path) else b)
    if (cue["group_id"] in ("TURN_BY", "NEAREST_ROAD") or cue["slots"].get("approach_ref")
            or any(e["type"] in ("JUMP", "BYPASS", "INTERACT", "WAIT_AND_PASS") for e in window)):
        return None
    return slope_hint(path, a, b)


def _with_grade(group, text, grade, style):
    if group == "RETURN_TO_START":
        return (f"Retrace your steps {grade} and stop where you started.",
                f"Turn around and head {grade} the way you came, then stop at your starting point.",
                f"Follow your original route {grade} in reverse and stop where you began.")[style]
    for lead in ("Go straight", "Keep straight", "Keep going straight", "Carry on straight",
                 "Continue straight", "Walk straight", "Stay on this road and go straight"):
        if text.startswith(lead + " "):
            tail = text[len(lead):].removeprefix(" ahead")
            return f"{lead} {grade}{tail}"
    if group in ("ARRIVE_AT", "ARRIVE_IN_FRONT", "WAYPOINT"):
        return (f"Head {grade} and ", f"Follow the road {grade}. ",
                f"Continue {grade}. ")[style] + (_lower(text) if style == 0 else text)
    if text.startswith(("Turn ", "Take ", "Bear ", "Follow the bend", "Ignore ")):
        return f"Continue {grade}, then {_lower(text)}"
    return (f"Head {grade}. ", f"Follow the road {grade}. ", f"Continue {grade}. ")[style] + text


def _maneuvers(cue, window, style, deck, *, early_count=False):
    group, slots = cue["group_id"], cue["slots"]
    if group == "STRAIGHT_RUN":
        return _straight_run(cue, window, style, deck)
    if "road_ref" in slots:
        return ()  # Older custom road names may themselves contain a maneuver.
    if group == "RETURN_TO_START":
        if len(window) != 1 or window[0]["type"] != group:
            raise ValueError("return wording must cover just the return event")
        return forms(group, slots, style, None, None)
    target = next((e for e in window if e["type"] in ("JUNCTION", "ARRIVE", "WAYPOINT")
                   and e["route_index"] == cue["path_span"][1]), None)
    if not target:
        return ()
    facts = target["slots"]
    source = next((e for e in window if e["event_id"] == slots.get("landmark_event_id")), None)
    if group == "TURN_BY" and (not source or source["type"] != "PASS_BUILDING"):
        return ()
    for role in ("landmark", "approach"):
        if role + "_event_id" not in slots:
            continue
        event = next((e for e in window if e["event_id"] == slots[role + "_event_id"]), None)
        if not event or (role == "approach" and event["type"] != "PASS_BUILDING"):
            raise ValueError("invalid approach or landmark event")
        if event["type"] == "PASS_BUILDING":
            location = event["slots"]
            ref = location["building_ref"]
            if role == "approach" or not location.get("turn_relation"):
                ref = _with_side(ref, location.get("side"))
            if slots.get(role + "_ref") != ref:
                raise ValueError("reference disagrees with its landmark")
            if role == "landmark":
                locator = turn_locator(ref, location)
                for key in ("turn_locator", "nearby", "locator"):
                    if key in slots and slots[key].strip().casefold() != locator.casefold():
                        raise ValueError("turn locator disagrees with its landmark")
    if group in ("ARRIVE_AT", "ARRIVE_IN_FRONT", "WAYPOINT") and target["type"] in ("ARRIVE", "WAYPOINT"):
        goal = facts.get("building_ref") or facts.get("goal_ref")
        if target["metadata"].get("goal_kind") == "building_entrance" and goal:
            goal = "the entrance to " + goal
        goal = _road_feature(facts, goal) if goal else "the end of this stretch"
        if slots.get("landmark_ref") and facts.get("junction_kind"):
            goal += " by " + slots["landmark_ref"]
        if slots.get("goal_ref") != goal:
            raise ValueError("destination disagrees with its event")
    if group in ("SIDE_ROAD", "KEEP_STRAIGHT") and slots.get("side_road") != facts.get("side_road"):
        raise ValueError("side road disagrees with junction")
    if group in ("JUNCTION_STRAIGHT", "JUNCTION_TURN"):
        if slots.get("junction_ref") != _road_feature(facts, facts["junction_ref"]):
            raise ValueError("junction name disagrees with road shape")
    if group in ("DIAGONAL_ENTER", "DIAGONAL_EXIT") and "fork" in target["metadata"]:
        fork = target["metadata"]["fork"]
        if fork != facts["direction"] + " fork" or abs(target["metadata"]["turn_angle_degrees"]) != 45:
            raise ValueError("fork disagrees with turn")
    return forms(group, slots, style, target, source, early_count=early_count)


def _preview_allowed(cue, window, deck=None):
    """Don't tell the walker to look ahead for a landmark already passed in view."""
    ref = cue["slots"].get("landmark_event_id")
    source = next((e for e in window if e["event_id"] == ref), None)
    if not source:
        return False
    info = source["metadata"].get("landmark", {})
    span = info.get("expected_visible_span")
    if info.get("status") != "selected" or not span:
        return False
    start, stop = cue["path_span"]
    if deck:
        start = max(start, deck[1])
    for event in window:
        if event["type"] in ("JUMP", "INTERACT", "BYPASS", "WAIT_AND_PASS"):
            start = max(start, event["route_index"] + 1)
    return max(start, span[0]) < min(stop, span[1])


def _alternatives(route, events, variant):
    """Build an independent list of legal realizations, also used for saved labels."""
    style = variant["variant_id"] % len(STYLES)
    cues = variant["sentences"]
    spoken = _spoken(route, variant.get("obstacle_hint"), variant.get("interaction_hint", "off"))
    early_count = variant.get("count_prompt_version", 1) == 2
    count_starts = {m["count_from_index"] for m in selected_counts(events)} if early_count else set()
    banks, linkable = [], []
    for cue, items in _crossings(spoken, cues):
        group, slots = cue["group_id"], cue["slots"]
        window = events[slice(*cue["event_span"])]
        deck = next((e["metadata"]["bridge_span"] for e in window
                     if e["type"] == "FOLLOW" and "bridge_span" in e["metadata"]), None)
        if deck and not cue["path_span"][0] <= deck[0] < deck[1] <= cue["path_span"][1]:
            deck = None
        base = _maneuvers(cue, window, style, deck, early_count=early_count)
        if group in ("PAST_LANDMARK", "STRAIGHT_RUN"):
            counted = next((e["metadata"] for e in window if e["metadata"].get("building_ordinal")
                            and e["metadata"].get("landmark", {}).get("status") == "selected"), None)
            if counted and not early_count:
                base = tuple(count_context(text, style, counted) for text in base)
        crossing = deck and group != "STRAIGHT_RUN" and not items
        grade = None
        if variant.get("wording_version", 1) == 1 and base and not deck:
            grade = _grade(route["path_world"], cue, window)
        choices = []
        preview = (group not in ("TURN_BY", "PAST_LANDMARK", "SPUR_TURN")
                   or _preview_allowed(cue, window, deck))
        for i, maneuver in enumerate(base):
            if not preview and any(p in maneuver.casefold() for p in ("look for ", "watch for ")):
                continue
            original_lead = ""
            if crossing and not slots.get("approach_ref"):
                if group in ("TURN_BY", "NEAREST_ROAD"):
                    original_lead = maneuver.split()[0]
                maneuver = bridge_command(style) + maneuver
            elif grade:
                maneuver = _with_grade(group, maneuver, grade, style)
            if (items and group in {"DIAGONAL_ENTER", "DIAGONAL_EXIT", "BEND"}
                    and not slots.get("approach_ref") and not any("interaction_hint" in item for item in items)
                    and maneuver.startswith(("When ", "As ", "At ", "Just "))):
                # Keep a long conditional locator next to its own maneuver.
                text = "".join(_cap(_action(item)) + ". " for item in items) + maneuver
            elif items:
                original = dict(cue, text=maneuver, slots=dict(slots, maneuver=maneuver))
                text = _ordered_actions(original, items, events)
            elif slots.get("approach_ref"):
                text = approach(maneuver, slots["approach_ref"], style)
                if crossing:
                    at = next(e["route_index"] for e in window if e["event_id"] == slots["approach_event_id"])
                    original_lead = text.split()[0]
                    text = bridge_approach(maneuver, slots["approach_ref"], style, at, deck)
            else:
                text = maneuver
            tag = f"{_PREFIX}{STYLES[style]}.{group.lower()}.{i + 1:02d}"
            choices.append(_Choice(tag, text, maneuver, original_lead))
        if base and not choices:
            raise ValueError("no eligible wording after checking landmark visibility")
        if items:
            short = [x for x in choices if not x.maneuver.startswith(("When ", "As ", "At ", "Just "))]
            choices = short or choices
        banks.append(choices)
        linkable.append(group in _LINKABLE and bool(choices) and not items and not grade and not deck
                        and not slots.get("approach_ref") and not slots.get("landmark_ref")
                        and not any(e["type"] not in ("JUNCTION", "FOLLOW", "PASS_BUILDING")
                                    or e["metadata"].get("fork") for e in window))
    # Connect adjacent simple turns without merging their subtitle or action windows.
    if style == 1:
        for i in range(1, len(cues)):
            if not linkable[i-1] or not linkable[i] or cues[i]["path_span"][0] in count_starts:
                continue
            first = [x for x in banks[i-1] if "," not in x.text]
            second = [x for x in banks[i] if "," not in x.text]
            if first and second and cues[i-1]["path_span"][1] == cues[i]["path_span"][0]:
                banks[i-1] = [x._replace(text=x.text[:-1] + ",") for x in first]
                banks[i] = [x._replace(text="then " + _lower(x.text)) for x in second]
                linkable[i] = False
    return banks


def _draw(cues, banks, rng):
    chosen, counts, last = [], Counter(), ""
    for cue, choices in zip(cues, banks):
        if cue["template_id"].startswith(_PREFIX):
            # A partial revision can carry forward already rendered cues. Only
            # keep them if they are still legal for this event and this style.
            choice = next((x for x in choices if x.template_id == cue["template_id"]
                           and x.text == cue["text"]), None)
            if choice is None:
                raise ValueError("retained wording conflicts with the current navigation facts")
        elif choices:
            fresh = [x for x in choices if x.lead != last] or choices
            n = min(counts[x.template_id] for x in fresh)
            choice = rng.choice([x for x in fresh if counts[x.template_id] == n])
        else:
            choice = _Choice(cue["template_id"], cue["text"], cue["slots"].get("maneuver"))
        chosen.append(choice)
        counts[choice.template_id] += 1
        last = choice.lead
    return chosen


def expand_wording(route, record, seed, scene, *, bridge=None, wording_version=2):
    """Vary only wording. Return the verified outbound span for turn validation."""
    events = record["events"]
    deck = bridge_crossing(route["path_world"], events, bridge)
    if deck:
        event, span = deck
        event["metadata"]["bridge_span"] = span
    for event in events:
        if event["type"] == "JUNCTION" and not event["metadata"].get("road_relation"):
            fork = fork_hint(scene, event)
            if fork:
                event["metadata"]["fork"] = fork
    seen = {}
    for variant in record["instructions"]:
        vid = variant["variant_id"]
        rng = _make_rng(seed, record["world_id"], "expanded_v1/" + record["route_id"], vid)
        cues = variant["sentences"]
        if deck:
            # Four or more equal junctions have a single canonical count.
            # Preserve their template ID and don't consume a random draw.
            for cue in cues:
                if (cue["group_id"] == "STRAIGHT_RUN"
                        and cue["path_span"][0] <= span[0] < span[1] <= cue["path_span"][1]):
                    counted = counted_run(route, events, *cue["path_span"])
                    if counted:
                        cue["text"] = counted
        if wording_version != 1:
            variant["wording_version"] = wording_version
        banks = _alternatives(route, events, variant)
        for attempt in range(MAX_WORDING_RETRIES + 1):
            chosen = _draw(cues, banks, rng)
            text = " ".join(x.text for x in chosen)
            key = _words(text)
            if key not in seen:
                if attempt:
                    variant["wording_attempt"] = attempt
                break
        else:
            variant["duplicate_of"] = seen[key]
        seen.setdefault(key, vid)
        offset = 0
        for cue, choice in zip(cues, chosen):
            end = offset + len(choice.text)
            cue.update(text=choice.text, char_span=[offset, end], template_id=choice.template_id)
            if "maneuver" in cue["slots"]:
                cue["slots"]["maneuver"] = choice.maneuver
            offset = end + 1
        variant.update(text=text, template_ids=[x.template_id for x in chosen],
                       wording_set="expanded", wording_style=STYLES[vid % len(STYLES)])
    return deck[1] if deck else None


def check_expanded(route, events, variant, returning):
    vid = variant["variant_id"]
    version = variant.get("wording_version", 1)
    if (type(version) is not int or version not in (1, 2)
            or type(vid) is not int or vid < 0 or variant.get("wording_set") != "expanded"
            or variant.get("wording_style") != STYLES[vid % len(STYLES)]):
        raise ValueError("wrong expanded wording set or style")
    cues = variant["sentences"]
    returns = [i for i, cue in enumerate(cues) if cue["group_id"] == "RETURN_TO_START"]
    if returns != ([len(cues)-1] if returning else []):
        raise ValueError("unexpected or missing final return cue")
    for cue, bank in zip(cues, _alternatives(route, events, variant)):
        if not bank and not cue["template_id"].startswith(_PREFIX):
            continue
        if not any(x.template_id == cue["template_id"] and x.text == cue["text"]
                   and x.maneuver == cue["slots"].get("maneuver", x.maneuver) for x in bank):
            raise ValueError(f"{cue['sentence_id']}: wording does not match selected navigation facts")
