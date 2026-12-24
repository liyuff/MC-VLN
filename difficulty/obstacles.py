"""Obstacle difficulty across a fixed world, an outbound route and its hints."""

from collections import Counter

from route_generation.config import BYPASS_SIDES
from world_generation.obstacles import GAP_MODES


def obstacle_options(level, side=None, mode=None):
    """Return separate WorldSpec, RouteConfig and InstructionConfig parameters.

    A hidden bypass side controls the expert's demonstration. As in
    capture.obstacles.check_crossings, an unprompted navigator may use either
    feasible lane and must retrace its own lane on a return task.
    """
    if side is not None and side not in BYPASS_SIDES:
        raise ValueError("bypass side must be left, right, random or either")
    if mode is not None:
        if mode not in GAP_MODES:
            raise ValueError("Unknown gap mode")
        if side not in (None, "either"):
            raise ValueError("A gap is jumped across and has no bypass side")
        # Explicit gap selection overrides the default mix, not the other axes.
        world, route, prompt = obstacle_options(level)
        world["obstacle_mode"] = mode
        n = len(GAP_MODES[mode])
        route.update(min_obstacles=max(n, route["min_obstacles"]),
                     max_obstacles=max(n, route["max_obstacles"]),
                     required_obstacles=("jump",), bypass_side="either")
        return world, route, prompt
    if level == "easy":
        return (dict(obstacle_mode="none"),
                dict(min_obstacles=0, max_obstacles=0, required_obstacles=(), bypass_side="either"),
                dict(obstacle_hint="off"))
    if level == "medium":
        side = side or "either"
        # An explicit side should not be satisfied by a jump-only route.
        return (dict(obstacle_mode="mixed", obstacle_density=0.65, obstacle_min_spacing=20,
                     obstacle_min_anchor_distance=9),
                dict(min_obstacles=1, max_obstacles=2, bypass_side=side,
                     required_obstacles=("bypass",) if side != "either" else ()),
                dict(obstacle_hint="on"))
    if level == "hard":
        return (dict(obstacle_mode="mixed", obstacle_density=1.0, obstacle_min_spacing=16,
                     obstacle_min_anchor_distance=9),
                dict(min_obstacles=2, max_obstacles=4, required_obstacles=("jump", "bypass"),
                     bypass_side=side or "random"),
                dict(obstacle_hint="off"))
    raise ValueError("obstacle difficulty must be easy, medium or hard")


def obstacle_stats(route, record):
    """Count distinct outward encounters, including when passed an expanded route."""
    obstacles = route.get("obstacles", ())
    turn = route.get("turnaround_index")
    outgoing = [o for o in obstacles if turn is None or o["path_index"] < turn]
    returning = turn is not None or record.get("task") == "return_to_start"
    bypasses = [o for o in outgoing if o["kind"] == "bypass"]
    return dict(
        count=len(outgoing),
        jump=sum(o["kind"] == "jump" for o in outgoing),
        bypass=len(bypasses),
        by_side=dict(Counter(o["side"] for o in bypasses)),
        reference_sides=dict(Counter(o["reference_side"] for o in bypasses)),
        hinted=record.get("obstacle_hint", False),
        return_count=len(outgoing) if returning else 0,
    )
