"""Plan obstacle and door cues together in travel order without adding intervals."""

import hashlib
import json
import re

from common.obstacle_labels import ObstacleIndex, mirror_obstacles, validate_obstacles
from world_generation.obstacles import gap_offsets

from .count_prompts import navigation_only


def route_hint(record, config):
    """Draw once per route independently of batch order and language variants."""
    if config.obstacle_hint != "mixed":
        return config.obstacle_hint == "on"
    key = json.dumps([config.seed, record["world_id"], record["route_id"]]).encode()
    draw = int.from_bytes(hashlib.sha256(key).digest()[:8], "big")
    return draw < config.hint_probability * (1 << 64)


_LEVELS = ("explicit", "partial", "off")
_DYNAMIC_ACTIONS = {
    "rising_pillar": "wait for the stone pillars to lower and walk over them",
    "rising_gate": "wait for the barrier gate to rise and walk under it",
    "pendulum": "wait for the pendulum to swing aside and walk through",
    "minecart": "wait for the minecart to pass and cross the tracks",
}
_REMOTE_ACTIONS = {
    "pressure_plate": "find and step on the pressure plate to open the iron door, then walk through it",
    "lever": "find and flip the lever to open the iron door, then walk through it",
}


def interaction_hint(record, config):
    """Select one reproducible hint level per route, independently of obstacle cues."""
    if config.interaction_hint != "mixed":
        return config.interaction_hint
    key = json.dumps(["door", config.seed, record["world_id"], record["route_id"]]).encode()
    return _LEVELS[int.from_bytes(hashlib.sha256(key).digest()[:8], "big") % len(_LEVELS)]


_NAMES = {
    "oak_post": "wooden post",
    "scarecrow": "pumpkin on a hay bale",
    "flower_bookshelf": "bookshelf with a flower pot",
    "anvil_stand": "anvil on a smithing table",
    "target_post": "target on a post",
    "ice_pillar": "snow-capped ice pillar",
    "oak_barrier": "low wooden barrier",
    "road_barrier": "red and white road barrier",
    "hay_bales": "row of hay bales",
    "mossy_wall": "low mossy stone wall",
    "log_row": "row of logs",
    "brick_kiln": "furnace between the brick blocks",
    "road_pit": "deep pit",
    "lava_trench": "lava trench",
}


def _action(item):
    if item["kind"] in _DYNAMIC_ACTIONS:
        return _DYNAMIC_ACTIONS[item["kind"]]
    if "interaction_hint" in item:
        if item["interaction_hint"] == "partial":
            return "go through the door"
        if item["kind"] == "wooden_door":
            return "when you reach the wooden door, right-click it and walk through"
        if item["kind"] in _REMOTE_ACTIONS:
            return _REMOTE_ACTIONS[item["kind"]]
        if item["kind"] == "button" and item["side"] in ("left", "right"):
            return f"at the iron door, press the button on your {item['side']} and walk through immediately"
        raise ValueError("Invalid door action")
    legacy = "oak_barrier" if item["kind"] == "jump" else "oak_post"
    template = item.get("template_id", legacy)
    name = _NAMES[template]
    if template == "road_pit":
        return f"jump across the {name} from the near edge"
    if template == "lava_trench":
        if gap_offsets(item) == (0,):
            return f"jump across the {name}"
        return f"sprint and jump across the {name}"
    if item["kind"] == "jump":
        return f"jump over the {name}"
    if item["side"] == "either":
        return f"go around the {name}"
    return f"pass to the {item['side']} of the {name}"


def _outbound(route, key="obstacles"):
    mid = route.get("turnaround_index", len(route["path_world"]) - 1)
    return [item for item in route.get(key, ()) if item["path_index"] < mid]


def _maneuver_link(prefix, maneuver=""):
    """Avoid repeating 'then' when a remote action already ends in a crossing."""
    return " and " if ", then " in maneuver or prefix.endswith(tuple(_REMOTE_ACTIONS.values())) else ", then "


def _spoken(route, enabled, level):
    items = _outbound(route) + _outbound(route, "dynamic_obstacles") if enabled else []
    if level != "off":
        # Only a door-mounted button can contribute a location to the prompt.
        for gate in _outbound(route, "interactions"):
            item = dict(path_index=gate["path_index"], kind=gate["kind"], interaction_hint=level)
            if item["kind"] == "button":
                item["side"] = gate["side"]
            items.append(item)
    return sorted(items, key=lambda item: item["path_index"])


def _check_markers(route, events):
    """The alignment may be for a round trip, but only the outbound leg has point events."""
    if route.get("interactions"):
        private = {"trigger", "branch_index", "visit", "reference_path_world"}
        for event in events:
            if any(private.intersection(part) for part in (event, event.get("source_ids", {}),
                                                            event.get("metadata", {}), event.get("slots", {}))):
                raise ValueError("Interaction events must not contain a control location")
    expected = [(o["path_index"], o["kind"].upper(), o["obstacle_id"], o["road_segment_id"], o["side"])
                for o in _outbound(route)]
    actual = [(e["route_index"], e["type"], e["source_ids"].get("obstacle_id"),
               e["source_ids"].get("road_segment_id"), e["slots"].get("side"))
              for e in events if e["type"] in ("BYPASS", "JUMP")]
    if actual != expected:
        raise ValueError("Obstacle events disagree with outbound route labels")
    expected = [(o["path_index"], {"kind": o["kind"]},
                 {"dynamic_id": o["id"], "road_segment_id": o["road_segment_id"]})
                for o in _outbound(route, "dynamic_obstacles")]
    actual = [(e["route_index"], e["slots"], e["source_ids"])
              for e in events if e["type"] == "WAIT_AND_PASS"]
    if actual != expected:
        raise ValueError("Dynamic obstacle events disagree with outbound route labels")
    expected = _outbound(route, "interactions")
    actual = [e for e in events if e["type"] == "INTERACT"]
    if len(actual) != len(expected):
        raise ValueError("Interaction events disagree with outbound route labels")
    for gate, point in zip(expected, actual):
        index = gate["path_index"]
        slots = {"kind": gate["kind"]}
        if gate["kind"] == "button":
            slots["side"] = gate["side"]
        # Dataset alignment can add frame timing, but no control coordinates
        # or hints about the detour may be published on this point event.
        if (point.get("slots") != slots or point.get("source_ids") != {"interaction_id": gate["interaction_id"]}
                or point.get("route_index") != index or point.get("path_span") != [index, index]
                or point.get("world_pos") != list(route["path_world"][index])
                or set(point.get("metadata", {})) - {"edge_index"}
                or set(point) - {"event_id", "type", "route_index", "path_span", "world_pos", "slots",
                                 "source_ids", "metadata", "frame_span", "action_span", "observed_frame_span",
                                 "complete"}):
            raise ValueError("Interaction event must describe only the door on the main route")


def _crossings(crossings, sentences):
    """Assign only outbound crossings. The single return cue covers the full return leg."""
    cursor = 0
    for sentence in sentences:
        start, end = sentence["path_span"]
        first = cursor
        while cursor < len(crossings) and crossings[cursor]["path_index"] < end:
            item = crossings[cursor]
            if item["path_index"] < start:
                raise ValueError("Crossing outside the instruction intervals")
            cursor += 1
        yield sentence, crossings[first:cursor]
    if cursor != len(crossings):
        raise ValueError("Missing instruction interval for a crossing")


def _with_actions(sentence, items, events):
    """Keep the road landmark on the correct side of the crossing in travel order."""
    text = sentence["text"]
    action = ", then ".join(_action(item) for item in items)
    slots = sentence["slots"]
    if "approach_event_id" in slots:
        # Compare source events, independent of the English wording. A
        # waypoint has already replaced its one-way stop instruction.
        landmark = next(e for e in events if e["event_id"] == slots["approach_event_id"])
        approach = "go past " + slots["approach_ref"]
        if landmark["route_index"] < items[0]["path_index"]:
            first, second = approach, action
        else:
            first, second = action, approach
        end = slots["maneuver"]
        return first[:1].upper() + first[1:] + ", " + second + ", then " + end[:1].lower() + end[1:]
    # Older template libraries combine road and landmark in a single slot.
    road = sentence["slots"].get("road_ref", "")
    if " past " in road and road in text:
        window = events[slice(*sentence["event_span"])]
        landmark = next((e for e in reversed(window) if e["type"] == "PASS_BUILDING"
                         and road.endswith(" past " + e["slots"]["building_ref"])), None)
        if landmark and landmark["route_index"] < items[0]["path_index"]:
            lead, _, tail = text.partition(road)
            if tail == ".":
                return lead + road + " and " + action + "."
            link = ", and continue" if tail.startswith(" until ") else ", then head"
            return lead + road + ", " + action + link + tail
    # Do not repeat "then" if the destination template already uses it.
    link = _maneuver_link(action, text)
    return action.capitalize() + link + text[:1].lower() + text[1:]


def _ordered_actions(sentence, items, events):
    """Speak selected approach facts in event order, then the anchor maneuver."""
    slots = sentence["slots"]
    if "road_ref" in slots and "approach_ref" not in slots:
        # Custom legacy templates can embed several maneuvers directly in the road name.
        return _with_actions(sentence, items, events)
    actions = []
    crossings = {item["path_index"]: item for item in items}
    for event in events[slice(*sentence["event_span"])]:
        index = event["route_index"]
        if event["type"] in ("BYPASS", "JUMP", "INTERACT", "WAIT_AND_PASS") and index in crossings:
            actions.append(_action(crossings[index]))
        elif event["event_id"] == slots.get("approach_event_id"):
            if index in crossings and crossings[index]["kind"] not in _REMOTE_ACTIONS:
                # At the same point, neither action is completed before the other.
                actions[-1] += " as you go by " + slots["approach_ref"]
            else:
                actions.append("go past " + slots["approach_ref"])
    maneuver = slots.get("maneuver", sentence["text"])
    prefix = ", ".join(actions)
    link = _maneuver_link(prefix, maneuver)
    return prefix[:1].upper() + prefix[1:] + link + maneuver[:1].lower() + maneuver[1:]


def add_obstacle_hints(route, record, config, *, planned=False):
    """Run after the return task has rewritten its last outbound sentence."""
    if planned:
        _check_markers(route, record["events"])
    flags = {}
    if route.get("obstacles") or route.get("dynamic_obstacles"):
        flags["obstacle_hint"] = route_hint(record, config)
    if route.get("interactions"):
        flags["interaction_hint"] = interaction_hint(record, config)
    record.update(flags)
    crossings = _spoken(route, flags.get("obstacle_hint"), flags.get("interaction_hint", "off"))
    for variant in record["instructions"]:
        variant.update(flags)
        if not crossings:
            continue
        sentences = variant["sentences"]
        char = 0
        for sentence, items in _crossings(crossings, sentences):
            render = _ordered_actions if planned else _with_actions
            # Keep the original maneuver for exact replay even when there is
            # no approach landmark. Never keep the path to the control here.
            if any(item["kind"] in _REMOTE_ACTIONS for item in items):
                sentence["slots"].setdefault("maneuver", sentence["text"])
            text = render(sentence, items, record["events"]) if items else sentence["text"]
            sentence.update(text=text, char_span=[char, char + len(text)])
            char += len(text) + 1
        variant["text"] = " ".join(s["text"] for s in sentences)


def check_obstacle_hints(route, variant, *, events=None):
    """Check a generated or captured variant against outbound or expanded route labels."""
    variant = navigation_only(route, events, variant)
    planned = events is not None and variant.get("landmark_planning")
    if planned or (events and any(e["type"] in ("INTERACT", "WAIT_AND_PASS") for e in events)):
        _check_markers(route, events)
    has_obstacles = route.get("obstacles") or route.get("dynamic_obstacles")
    enabled = variant.get("obstacle_hint", None if has_obstacles else False)
    if type(enabled) is not bool:
        raise ValueError("Missing or invalid obstacle_hint flag")
    if enabled and not has_obstacles:
        raise ValueError("Unexpected obstacle hint on a clear route")
    level = variant.get("interaction_hint", None if route.get("interactions") else "off")
    if level not in _LEVELS or (level != "off" and not route.get("interactions")):
        raise ValueError("Missing or invalid interaction_hint level")
    if not has_obstacles and not route.get("interactions"):
        return
    sentences = variant["sentences"]
    crossings = _spoken(route, enabled, level)
    for sentence, items in _crossings(crossings, sentences):
        text = sentence["text"].lower()
        count = sum(text.count(name) for name in _NAMES.values())
        if route.get("dynamic_obstacles"):
            count += len(re.findall(r"\b(?:stone pillars?|barrier gates?|pendulums?|minecarts?)\b", text))
        doors = [item for item in items if "interaction_hint" in item]
        if count != len(items) - len(doors):
            raise ValueError(f"Wrong obstacle hint in {sentence['sentence_id']}")
        if route.get("interactions") and (
                len(re.findall(r"\bdoors?\b", text)) != len(doors) or
                len(re.findall(r"\b(?:buttons?|pressure[ -]plates?|levers?|triggers?|right[- ]click)\b", text)) !=
                (len(doors) if level == "explicit" else 0)):
            raise ValueError(f"Wrong interaction hint in {sentence['sentence_id']}")
        if items:
            cursor = 0
            for item in items:
                action = _action(item)
                at = text.find(action, cursor)
                # The short cue is also a suffix of the legacy sprint cue.
                if at < 0 or text[:at].endswith("sprint and "):
                    if "interaction_hint" in item:
                        raise ValueError(f"Wrong interaction hint in {sentence['sentence_id']}")
                    raise ValueError(f"Wrong obstacle hint in {sentence['sentence_id']}")
                cursor = at + len(action)
            slots = sentence["slots"]
            if any(item["kind"] in _REMOTE_ACTIONS for item in doors):
                # A correct action substring is insufficient: a prepended or
                # appended locator would give away the remote control.
                if not slots.get("maneuver"):
                    raise ValueError("Missing original navigation maneuver")
                if events is not None:
                    render = _ordered_actions if planned else _with_actions
                    original = dict(sentence, text=slots["maneuver"])
                    if sentence["text"] != render(original, items, events):
                        raise ValueError(f"Wrong interaction hint in {sentence['sentence_id']}")
                elif len(items) == 1 and "approach_event_id" not in slots and "road_ref" not in slots:
                    original = dict(sentence, text=slots["maneuver"])
                    if sentence["text"] != _with_actions(original, items, ()):
                        raise ValueError(f"Wrong interaction hint in {sentence['sentence_id']}")
            if planned and "approach_event_id" in slots:
                if sentence["text"] != _ordered_actions(sentence, items, events):
                    raise ValueError(f"Wrong landmark and obstacle order in {sentence['sentence_id']}")
    if variant["text"] != " ".join(s["text"] for s in sentences):
        raise ValueError("Obstacle instructions disagree with sentence text")
