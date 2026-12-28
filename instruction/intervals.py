"""Rules shared by decision-level planning and validation of recorded routes."""

from itertools import accumulate

from .house_ordinals import ordinal


def bridge_in_count(tail, positions, deck):
    """Keep the single total, including junctions on both banks."""
    before = sum(at <= deck[0] for at in positions)
    if not before:
        return "across the bridge, then " + tail
    return f"{tail}, crossing the bridge after the {ordinal(before)} one"


def can_merge(route, events, start, end):
    """Can [start, end] combine two or three complete, straight outbound edges?"""
    path = route.get("path_world", ())
    turn = route.get("turnaround_index", len(path) - 1)
    if not 0 <= start < end < turn < len(path):
        return False
    boundaries = list(accumulate(route.get("edge_distances", ()), initial=0))
    if start not in boundaries or end not in boundaries:
        return False
    if not 2 <= boundaries.index(end) - boundaries.index(start) <= 3:
        return False
    if any(start <= o["path_index"] <= end
           for key in ("obstacles", "dynamic_obstacles", "interactions") for o in route.get(key, ())):
        return False
    # Events at start belong to the preceding sentence. A turn at end, on
    # the other hand, must have its own unmerged approach.
    for event in events:
        if not start < event["route_index"] <= end:
            continue
        if event["type"] == "JUNCTION":
            if event.get("metadata", {}).get("road_relation"):
                return False
            slots = event["slots"]
            if slots["direction"] != "straight" or slots.get("junction_kind") == "bend":
                return False
        elif event["type"] not in ("FOLLOW", "PASS_BUILDING"):
            return False
    # Check the outgoing heading at end too. A sparse or incomplete event
    # table must never turn a hidden corner into a straight instruction.
    dx = path[start+1][0] - path[start][0]
    dz = path[start+1][2] - path[start][2]
    return (dx, dz) in ((1, 0), (-1, 0), (0, 1), (0, -1)) and all(
        path[i+1][0] - path[i][0] == dx and path[i+1][2] - path[i][2] == dz
        for i in range(start+1, end+1)
    )


def counted_run(route, events, start, end):
    """Longer runs need a single verifiable count, never a list of missing cues."""
    bounds = [i for i in accumulate(route["edge_distances"], initial=0) if start <= i <= end]
    n = len(bounds) - 1
    if n <= 3 or bounds[0] != start or bounds[-1] != end:
        return None
    points = [e for e in events if start < e["route_index"] <= end and e["type"] != "FOLLOW"]
    if ([e["route_index"] for e in points] != bounds[1:]
            or any(e["type"] != "JUNCTION" for e in points)):
        return None
    # Overlapping pairs certify the entire run, including obstacles, heading
    # and the onward step at its final boundary.
    if not all(can_merge(route, events, a, b) for a, b in zip(bounds, bounds[2:])):
        return None
    kinds = {(e["slots"].get("junction_kind"), e["slots"].get("side_road")) for e in points}
    if len(kinds) != 1:
        return None
    shape, side = kinds.pop()
    count = {4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}.get(n, str(n))
    if shape == "t_junction" and side in ("left", "right"):
        tail = f"past the next {count} side roads on your {side}"
    elif shape == "crossroads" and side is None:
        tail = f"through the next {count} crossroads"
    else:
        return None
    # Only the expanded renderer tags a complete crossing. This same exact
    # reconstruction is required when checking a saved long run.
    for event in events:
        deck = event.get("metadata", {}).get("bridge_span")
        if event["type"] == "FOLLOW" and deck and start <= deck[0] < deck[1] <= end:
            tail = bridge_in_count(tail, bounds[1:], deck)
            break
    return f"Go straight {tail}."
