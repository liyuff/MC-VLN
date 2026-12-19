"""Plan spoken obstacle cues from route events without adding anchor intervals."""

import hashlib
import json

if __package__ == "instruction":
    from obstacle_labels import ObstacleIndex, mirror_obstacles, validate_obstacles
else:
    from ..obstacle_labels import ObstacleIndex, mirror_obstacles, validate_obstacles


def route_hint(record, config):
    """Draw once per route independently of batch order and language variants."""
    if config.obstacle_hint != "mixed":
        return config.obstacle_hint == "on"
    key = json.dumps([config.seed, record["world_id"], record["route_id"]]).encode()
    draw = int.from_bytes(hashlib.sha256(key).digest()[:8], "big")
    return draw < config.hint_probability * (1 << 64)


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
}


def _action(item):
    legacy = "oak_barrier" if item["kind"] == "jump" else "oak_post"
    name = _NAMES[item.get("template_id", legacy)]
    if item["kind"] == "jump":
        return f"jump over the {name}"
    if item["side"] == "either":
        return f"go around the {name}"
    return f"pass to the {item['side']} of the {name}"


def _outbound(route):
    mid = route.get("turnaround_index", len(route["path_world"]) - 1)
    return [item for item in route.get("obstacles", ()) if item["path_index"] < mid]


def _check_markers(route, events):
    """The alignment may be for a round trip, but only the outbound leg has point events."""
    expected = [(o["path_index"], o["kind"].upper(), o["obstacle_id"], o["road_segment_id"], o["side"])
                for o in _outbound(route)]
    actual = [(e["route_index"], e["type"], e["source_ids"].get("obstacle_id"),
               e["source_ids"].get("road_segment_id"), e["slots"].get("side"))
              for e in events if e["type"] in ("BYPASS", "JUMP")]
    if actual != expected:
        raise ValueError("Obstacle events disagree with outbound route labels")


def _crossings(route, sentences):
    """Assign only outbound crossings. The single return cue covers the full return leg."""
    crossings = _outbound(route)
    cursor = 0
    for sentence in sentences:
        start, end = sentence["path_span"]
        first = cursor
        while cursor < len(crossings) and crossings[cursor]["path_index"] < end:
            item = crossings[cursor]
            if item["path_index"] < start:
                raise ValueError("Obstacle outside the instruction intervals")
            cursor += 1
        yield sentence, crossings[first:cursor]
    if cursor != len(crossings):
        raise ValueError("Missing instruction interval for an obstacle")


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
    link = " and " if ", then " in text else ", then "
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
        if event["type"] in ("BYPASS", "JUMP"):
            actions.append(_action(crossings[index]))
        elif event["event_id"] == slots.get("approach_event_id"):
            if index in crossings:
                # At the same point, neither action is completed before the other.
                actions[-1] += " as you go by " + slots["approach_ref"]
            else:
                actions.append("go past " + slots["approach_ref"])
    maneuver = slots.get("maneuver", sentence["text"])
    prefix = ", ".join(actions)
    link = " and " if ", then " in maneuver else ", then "
    return prefix[:1].upper() + prefix[1:] + link + maneuver[:1].lower() + maneuver[1:]


def add_obstacle_hints(route, record, config, *, planned=False):
    """Run after the return task has rewritten its last outbound sentence."""
    if planned:
        _check_markers(route, record["events"])
    if not route.get("obstacles"):
        return
    enabled = record["obstacle_hint"] = route_hint(record, config)
    for variant in record["instructions"]:
        variant["obstacle_hint"] = enabled
        if not enabled:
            continue
        sentences = variant["sentences"]
        char = 0
        for sentence, items in _crossings(route, sentences):
            render = _ordered_actions if planned else _with_actions
            text = render(sentence, items, record["events"]) if items else sentence["text"]
            sentence.update(text=text, char_span=[char, char + len(text)])
            char += len(text) + 1
        variant["text"] = " ".join(s["text"] for s in sentences)


def check_obstacle_hints(route, variant, *, events=None):
    """Check a generated or captured variant against outbound or expanded route labels."""
    planned = events is not None and variant.get("landmark_planning")
    if planned:
        _check_markers(route, events)
    if not route.get("obstacles"):
        if variant.get("obstacle_hint", False) is not False:
            raise ValueError("Unexpected obstacle hint on a clear route")
        return
    enabled = variant.get("obstacle_hint")
    if type(enabled) is not bool:
        raise ValueError("Missing or invalid obstacle_hint flag")
    sentences = variant["sentences"]
    for sentence, items in _crossings(route, sentences):
        text = sentence["text"].lower()
        count = sum(text.count(name) for name in _NAMES.values())
        if count != (len(items) if enabled else 0):
            raise ValueError(f"Wrong obstacle hint in {sentence['sentence_id']}")
        if enabled and items:
            cursor = 0
            for item in items:
                action = _action(item)
                at = text.find(action, cursor)
                if at < 0:
                    raise ValueError(f"Wrong obstacle hint in {sentence['sentence_id']}")
                cursor = at + len(action)
            slots = sentence["slots"]
            if planned and "approach_event_id" in slots:
                if sentence["text"] != _ordered_actions(sentence, items, events):
                    raise ValueError(f"Wrong landmark and obstacle order in {sentence['sentence_id']}")
    if variant["text"] != " ".join(s["text"] for s in sentences):
        raise ValueError("Obstacle instructions disagree with sentence text")
