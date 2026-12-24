"""Expert timing from observed datapack phases, never from frame counts."""

from collections.abc import Mapping
from math import dist

from .obstacles import relative

# Half-open intervals from the datapack. Pillars are flush and gates fully retracted.
OPEN_WINDOWS = {"rising_pillar": (60, 100), "rising_gate": (64, 108)}


def observed_phase(site, phases):
    phase = phases.get(site["id"]) if isinstance(phases, Mapping) else None
    if type(phase) is not int or not 0 <= phase < site["period_ticks"]:
        raise ValueError(f"Expected a measured Observation.dynamic_phases entry for {site['id']}")
    return phase


def may_depart(site, phases):
    """Leave room for braking, acceleration and the entire player to clear the road row."""
    t = observed_phase(site, phases)
    if site["kind"] in OPEN_WINDOWS:
        start, end = OPEN_WINDOWS[site["kind"]]
        return start <= t < end - 22
    # The moving bodies are furthest from the center at 0 and half a period.
    # Leave at the start of a clear window, never just before the next sweep.
    half = site["period_ticks"] // 2
    return (t + 18) % half <= 18


def _passage(site, positions, phases, start, stop):
    entry = None
    for i in range(start+1, stop):
        prev, pos = positions[i-1], positions[i]
        a, b = relative(site, prev)
        c, d = relative(site, pos)
        if a <= -.8 < c:
            entry = i
        if entry is None:
            continue
        # Half a row plus the player's 0.3 half-width. Reject jumps, side
        # shortcuts, reversals and teleports from a collision handler.
        if (c <= -.8 or dist(prev, pos) > .6 or max(abs(b), abs(d)) > 1.2
                or max(abs(p[1]-site["center"][1]) for p in (prev,pos)) > .25):
            entry = None
            continue
        if c >= .8:
            return dict(entry=entry, exit=i)
        if phases is not None:
            t = observed_phase(site, phases[i])
            if site["kind"] in OPEN_WINDOWS:
                begin, end = OPEN_WINDOWS[site["kind"]]
                clear = begin <= t < end
            else:
                # Expert follows the center lane. Require a conservative
                # margin from the center sweep on both legs.
                half = site["period_ticks"] // 2
                clear = abs((t+half//2) % half - half//2) <= 20 and abs(d) <= .4
            if not clear:
                entry = None
    return None


def check_dynamic_passages(route, positions, phases=None, *, turnaround=None):
    """Check in-road crossings in order. Expert data also checks live timing."""
    results = []
    cursor = 0
    turn = route.get("turnaround_index")
    for site in route.get("dynamic_obstacles", ()):
        back = turn is not None and site["path_index"] > turn
        if back:
            cursor = max(cursor, turnaround if turnaround is not None else len(positions))
        stop = len(positions) if back or turnaround is None else turnaround+1
        hit = _passage(site, positions, phases, cursor, stop)
        if hit:
            cursor = hit["exit"]
        results.append(dict(id=site["id"], kind=site["kind"], path_index=site["path_index"],
                            phase="return" if back else "outbound", passed=bool(hit), **(hit or {})))
    return results
