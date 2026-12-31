"""Announce a count at its verified origin, without moving any action boundary."""

from .house_ordinals import _runs


class MissingCountStart(ValueError):
    """No unambiguous spoken boundary exists at the physical count origin."""


def selected_counts(events):
    return [e["metadata"] for e in events
            if e["metadata"].get("building_ordinal")
            and e["metadata"].get("landmark", {}).get("status") == "selected"]


def _prefixes(route, events, variant):
    selected = selected_counts(events)
    if not selected:
        raise ValueError("count prompt without a selected ordinal")
    # Reuse the planner's continuous straight stretches, even across side roads.
    points = [tuple(p[::2]) for p in route["path_world"]]
    runs = {indices[0]: indices[-1] for _, indices in _runs(points)}
    turns = {e["route_index"]: e["slots"] for e in events
             if e["type"] in ("JUNCTION", "CONNECTOR_TURN")
             and e["slots"].get("direction") in ("left", "right")}
    starts = {s["path_span"][0] for s in variant["sentences"]
              if s["group_id"] != "RETURN_TO_START"}
    targets = {}
    for meta in selected:
        origin = meta["count_from_index"]
        side = meta["ordinal_side"]
        steps = meta["counted_building_indices"]
        if (type(origin) is not int or origin not in runs or not steps
                or not origin < steps[0] <= steps[-1] <= runs[origin]
                or side not in ("left", "right")):
            raise ValueError("ordinal count origin disagrees with the straight approach")
        if origin not in starts or (origin and origin not in turns):
            raise MissingCountStart("ordinal has no matching departure or turn cue")
        by_side = targets.setdefault(origin, {})
        if side in by_side:
            raise ValueError("duplicate count on the same side and approach")
        # "each" also handles compound nouns such as "row of houses".
        by_side[side] = f"each {meta['ordinal_name']} on your {side}"
    result = {}
    for origin, sides in targets.items():
        where = "From the starting point"
        if origin:
            turn = turns[origin]
            where = f"After the {turn['direction']} turn"
            if turn.get("junction_kind") == "t_junction":
                where += " at the T-junction"
        result[origin] = f"{where}, count " + " and ".join(sides.values()) + ". "
    return result


def _rewrite(route, events, variant, *, remove):
    prefixes = _prefixes(route, events, variant)
    rebuilt = []
    cursor = old = 0
    for cue in variant["sentences"]:
        text = cue["text"]
        prefix = prefixes.pop(cue["path_span"][0], "")
        if remove:
            if cue["char_span"] != [old, old + len(text)] or not text.startswith(prefix):
                raise ValueError("incorrect count prompt, placement or character span")
            old += len(text) + 1
            text = text[len(prefix):]
            if ", count each " in text.casefold():
                raise ValueError("unexpected extra count prompt")
        else:
            text = prefix + text
        rebuilt.append(dict(cue, text=text, char_span=[cursor, cursor + len(text)]))
        cursor += len(text) + 1
    if prefixes:
        raise MissingCountStart("missing count prompt boundary")
    return dict(variant, sentences=rebuilt, text=" ".join(c["text"] for c in rebuilt))


def add_count_prompts(route, events, variant):
    variant.update(_rewrite(route, events, variant, remove=False))


def navigation_only(route, events, variant):
    """Validate the full cue, then run all existing maneuver checks unchanged."""
    version = variant.get("count_prompt_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("unsupported count prompt version")
    if version == 1:
        return variant
    if events is None or variant["text"] != " ".join(c["text"] for c in variant["sentences"]):
        raise ValueError("missing count evidence or inconsistent full text")
    return _rewrite(route, events, variant, remove=True)
