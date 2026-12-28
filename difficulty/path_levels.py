"""Outbound route geometry and memory demands, independent of wording."""

from math import isclose

from instruction.route_context import RouteContext


# Step bounds, diagonal segments, and turns (including diagonal entry and exit).
_ROUTE = {
    "easy": ((60, 100), (0, 0), (1, 3)),
    "medium": ((110, 180), (0, 1), (2, 5)),
    "hard": ((200, 300), (1, 2), (4, None)),
}
# Minimum number of real choices in one window, and whether to retrace.
_MEMORY = {"easy": (0, False), "medium": (2, False), "hard": (3, True)}
_WINDOW = 64


def _get(table, level):
    if level not in table:
        raise ValueError(f"Unknown difficulty {level!r}, expected easy, medium or hard")
    return table[level]


def route_options(level):
    """Only parameters supported by RouteConfig; apply path_stats before accepting."""
    (low, high), (lo_diag, hi_diag), _ = _get(_ROUTE, level)
    return dict(min_steps=low, max_steps=high, min_diagonal_segments=lo_diag,
                max_diagonal_segments=hi_diag)


def memory_options(level):
    """InstructionConfig creates one return cue, leaving the source route intact."""
    return dict(return_to_start=_get(_MEMORY, level)[1])


def path_limits(route_level, memory_level):
    """Additional acceptance rules, separate from the generator options."""
    low, high = _get(_ROUTE, route_level)[2]
    return dict(min_turns=low, max_turns=high, window_blocks=_WINDOW,
                min_peak_decisions=_get(_MEMORY, memory_level)[0])


def _peak(distances, choices):
    # One sliding window at each choice. Count both ends when exactly 64 blocks apart.
    left = peak = 0
    for right, index in enumerate(choices):
        while distances[index] - distances[choices[left]] > _WINDOW + 1e-8:
            left += 1
        peak = max(peak, right-left+1)
    return peak


def path_stats(scene, route, route_level, memory_level, *, route_context=None):
    """Measure the one-way route. Return a JSON report and its first rejection reason.

    A straight continuation past a branch is a choice. A forced bend is a turn
    but not a choice. Counting the route twice would artificially increase the
    memory score, so the return cue only affects the reported full task length.
    """
    if "turnaround_index" in route:
        raise ValueError("path_stats expects the outbound route before return expansion")
    opts = route_options(route_level)
    limits = path_limits(route_level, memory_level)
    returning = memory_options(memory_level)["return_to_start"]
    if route_context is None:
        route_context = RouteContext.build(scene, route)
    else:
        route_context.check(scene, route)
    distances = route_context.cumulative_distances
    # Use the same signed road headings as the instruction generator. A lateral
    # lane correction or an obstacle bypass is not an extra navigation turn.
    turns, angles, choices, transitions = [], [], [], []
    for junction in route_context.junction_specs:
        if len(scene.exits.get(junction.node_id, ())) >= 3:
            choices.append(junction.route_index)
        if junction.slots["direction"] != "straight":
            turns.append(junction.route_index)
            angles.append(junction.turn_angle_degrees)
        if "diagonal_transition" in junction.slots:
            transitions.append(junction.slots["diagonal_transition"])
    n = len(route_context.trajectory) - 1
    diag = sum(scene.segments[sid].get("axis") == "diag" for sid in route["road_segment_ids"])
    turns_45 = sum(isclose(abs(angle), 45) for angle in angles)
    peak = _peak(distances, choices)
    result = dict(num_steps=n, length_blocks=distances[-1], diagonal_segments=diag,
                  turns=len(turns), turns_45=turns_45, turn_indices=turns, turn_angles=angles,
                  decisions=len(choices), decision_indices=choices, peak_decisions=peak,
                  window_blocks=_WINDOW, return_to_start=returning, total_steps=n * (2 if returning else 1))
    reason = None
    if n < opts["min_steps"] or n > opts["max_steps"] or distances[-1] > opts["max_steps"] + 1e-8:
        reason = "route_length_out_of_range"
    elif not opts["min_diagonal_segments"] <= diag <= opts["max_diagonal_segments"]:
        reason = "diagonal_count_out_of_range"
    elif transitions != ["enter", "exit"] * diag or turns_45 != 2*diag:
        reason = "invalid_diagonal_turns"
    elif len(turns) < limits["min_turns"] or (
            limits["max_turns"] is not None and len(turns) > limits["max_turns"]):
        reason = "turn_count_out_of_range"
    elif peak < limits["min_peak_decisions"]:
        reason = "too_few_consecutive_decisions"
    return result, reason
