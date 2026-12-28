"""Conservative, travel-relative terrain language for expanded instructions."""

from collections.abc import Mapping
from math import isclose, isfinite
from numbers import Real

from .events import _position, _road_heading, _xz
from .relations import _axis, _cross


def slope_hint(path_world, start, end):
    """Read a closed interval in travel order. Flat stretches within a grade are OK."""
    if (type(start) is not int or type(end) is not int or start == end or not path_world
            or min(start, end) < 0 or max(start, end) >= len(path_world)):
        return None
    previous = sign = None
    step = 1 if end > start else -1
    for index in range(start, end + step, step):
        p = path_world[index]
        if isinstance(p, Mapping):
            y = p.get("y")
        elif isinstance(p, (list, tuple)) and len(p) == 3:
            y = p[1]
        else:
            return None
        if not isinstance(y, Real) or isinstance(y, bool) or not isfinite(y):
            return None
        if previous is not None and previous != y:
            delta = y - previous
            if abs(delta) > 1 or (sign and sign * delta < 0):
                return None
            sign = delta
        previous = y
    if sign:
        return "uphill" if sign > 0 else "downhill"
    return None


def fork_hint(scene, junction):
    """Require a tagged stem, both 45° arms and a matching turn. Never label a merge."""
    event = junction if isinstance(junction, Mapping) else junction.to_dict()
    ids = event.get("source_ids", {})
    node_id = str(ids.get("node_id"))
    node = scene.nodes.get(node_id, {})
    if (event.get("type") != "JUNCTION" or node.get("junction_type") != "y_fork"
            or node.get("stem_node") is None):
        return None
    stem = str(node["stem_node"])
    incoming, outgoing = (str(ids.get(k)) for k in ("incoming_segment_id", "outgoing_segment_id"))
    exits = scene.exits.get(node_id, ())
    segment = scene.segments.get(incoming, {})
    if (len(exits) != 3 or stem == node_id or stem not in scene.nodes
            or {str(segment.get("from_node")), str(segment.get("to_node"))} != {node_id, stem}):
        return None
    position = _position(node)
    if position is None or (event.get("world_pos") and _xz(event["world_pos"]) != position):
        return None
    before = _road_heading(scene, incoming, node_id, True, position)
    after = _road_heading(scene, outgoing, node_id, False, position)
    a, b = before and _axis(before), after and _axis(after)
    if not a or not b or b not in exits:
        return None
    x, z = a
    arms = {_axis((x + z, z - x)), _axis((x - z, z + x))}
    if set(exits) != arms | {(-x, -z)} or b not in arms:
        return None
    right = _cross(a, b) > 0
    direction = "right" if right else "left"
    angle = event.get("metadata", {}).get("turn_angle_degrees")
    if (event.get("slots", {}).get("direction") != direction
            or not isinstance(angle, Real) or not isclose(angle, 45 if right else -45, abs_tol=1e-6)):
        return None
    return direction + " fork"


def bridge_crossing(path, events, bridge):
    """First complete, straight traversal of the tagged deck, in either direction."""
    if not isinstance(bridge, Mapping) or bridge.get("axis") not in ("x", "z"):
        return None
    sid, axis = bridge.get("road_segment_id"), bridge["axis"]
    if not sid:
        return None
    try:
        box = bridge["bbox_xz"]
        i = 0 if axis == "x" else 1
        lo, hi = box["min"][i], box["max"][i]
        center = _xz(bridge["center"])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not (type(lo) is int and type(hi) is int and lo < center[i] < hi):
        return None
    # An intersection on a parallel road, a partial visit or starting on the
    # deck does not count as crossing. Require both banks and every center tile.
    width = hi - lo + 2
    for event in events:
        if event["type"] != "FOLLOW" or sid not in event["source_ids"].get("road_segment_ids", ()):
            continue
        start, stop = event["path_span"]
        for a in range(start, min(stop, len(path) - width)):
            p = _xz(path[a])
            if p[i] not in (lo - 1, hi + 1) or p[1-i] != center[1-i]:
                continue
            step = 1 if p[i] == lo-1 else -1
            b = a + width
            if any(e["type"] == "FOLLOW" and e["path_span"][0] < b and e["path_span"][1] > a
                   and sid not in e["source_ids"].get("road_segment_ids", ()) for e in events):
                continue
            if all(q[1-i] == center[1-i] and q[i] == p[i] + step*j
                   for j, q in enumerate(map(_xz, path[a:b+1]))):
                return event, [a, b]
    return None
