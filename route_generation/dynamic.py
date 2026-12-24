"""Match timed crossings to the reference path, independent of their live phase."""

from bisect import bisect_left
from copy import deepcopy
from itertools import accumulate

from world_generation.dynamic_types import KINDS


def mirror_dynamic(items, turn):
    outbound = deepcopy(items)
    return outbound + [dict(deepcopy(item), path_index=2*turn-item["path_index"],
                            direction=[-d for d in item["direction"]])
                       for item in reversed(items)]


def dynamic_encounters(route, sites):
    if not sites:
        return []
    centers = {tuple(site["center"]): site for site in sites}
    if len(centers) != len(sites) or len({site["id"] for site in sites}) != len(sites):
        raise ValueError("Duplicate dynamic obstacle site or ID")
    if any(site["kind"] not in KINDS or site["axis"] not in ("x", "z") for site in sites):
        raise ValueError("Unsupported dynamic obstacle")
    # A lateral lane is still inside the mechanism. Never silently treat it as clear.
    sides = {(x + side*(site["axis"] == "z"), y, z + side*(site["axis"] == "x"))
             for (x, y, z), site in centers.items() for side in (-1, 1)}
    path = route["path_world"]
    turn = route.get("turnaround_index")
    if turn is not None:
        if path[turn+1:] != path[:turn][::-1]:
            raise ValueError("Return path does not retrace dynamic crossings")
        path = path[:turn+1]
    ends = list(accumulate(route.get("edge_distances", ())))
    segments = route.get("road_segment_ids", ())
    found = []
    for i, point in enumerate(path):
        if tuple(point) in sides:
            raise ValueError("Dynamic crossing requires the center lane")
        site = centers.get(tuple(point))
        if site is None:
            continue
        if i < 8 or i+8 >= len(path):
            raise ValueError("Insufficient approach or runout for dynamic obstacle")
        x, y, z = point
        dx, dz = x-path[i-1][0], z-path[i-1][2]
        if (abs(dx)+abs(dz) != 1 or site["axis"] != ("x" if dx else "z")
                or any(tuple(path[i+j]) != (x+j*dx, y, z+j*dz) for j in range(-8, 9))):
            raise ValueError("Dynamic obstacle requires a straight crossing")
        edge = bisect_left(ends, i)
        if (edge >= min(len(ends), len(segments)) or segments[edge] != site["road_segment_id"]
                or i == ends[edge]):
            raise ValueError("Dynamic obstacle on wrong road or anchor")
        if any(o["id"] == site["id"] for o in found):
            raise ValueError("Repeated dynamic obstacle on outbound route")
        found.append(dict(deepcopy(site), path_index=i, direction=[dx, dz]))
    return found if turn is None else mirror_dynamic(found, turn)


def validate_dynamic(route, manifest):
    expected = dynamic_encounters(route, manifest.get("dynamic_obstacles", ()))
    if route.get("dynamic_obstacles", []) != expected:
        raise ValueError("Dynamic obstacle labels do not match world and path")
