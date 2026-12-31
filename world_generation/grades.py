"""Read legacy road grades. All graph distances and profiles use integers.

The saved profile is a half-block displacement from the world's base feet Y,
including both end nodes. New maps have no profiles. The offline checker and
route generator still use the original convention for archived maps. A junction
and every spur attached to it stay level.
"""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import product


def xz(point):
    return point[0], point[2]


def footprint(box):
    (x, z), (u, v) = box["min"], box["max"]
    return product(range(x, u + 1), range(z, v + 1))


def ends(segment):
    a, b = map(xz, segment["centerline"])
    return a, b, max(abs(a[0]-b[0]), abs(a[1]-b[1]))


def _profile(n, a, b, margin=3):
    """Place half slabs at even intervals, with flat landings at both ends."""
    if a == b:
        return [2*a] * (n+1)
    rise = 2 * abs(b-a)
    if n < 2*margin + rise * 2:
        raise ValueError("road is too short for its grade")
    # Integer arithmetic, mirrored when travelling downhill.
    cuts = {margin + ((2*i+1)*(n-2*margin)+rise)//(2*rise) for i in range(rise)}
    level, profile = 2*min(a, b), []
    for i in range(n+1):
        if i in cuts:
            level += 1
        profile.append(level)
    return profile if a < b else profile[::-1]


def _junctions(roads, spawn, mode, reserved):
    graph = defaultdict(list)
    starts = {xz(spawn)}
    for s in roads["segments"]:
        a, b, n = ends(s)
        # A flat pad spans each diagonal, doorway and obstacle installation.
        fixed = s["segment_id"] in reserved
        if fixed:
            starts.update((a, b))
        weight = 0
        if s["kind"] == "main" and s["axis"] in ("x", "z") and not fixed:
            # Four cells per half-step for gentle slopes, three for rolling
            # terrain. Both leave at least four level cells at each junction.
            weight = max(0, (n-4)//8 if mode == "gentle" else (n-6)//6)
        graph[a].append((b, weight))
        graph[b].append((a, weight))
    if mode == "flat":
        return dict.fromkeys(graph, 0)
    heap, height = [], {}
    for p in sorted(starts):
        heappush(heap, (0, p))
    while heap:
        cost, p = heappop(heap)
        if p in height:
            continue
        # Both functions are 1-Lipschitz, retaining each edge's rise limit.
        height[p] = min(4, cost) if mode == "gentle" else 5 - abs(cost % 10 - 5)
        for neighbor, weight in graph[p]:
            if neighbor not in height:
                heappush(heap, (cost + weight, neighbor))
    if set(height) != set(graph):
        raise ValueError("grade graph has unreachable junctions")
    return height


def grade_plan(roads, spawn, mode, interactions=(), dynamic=()):
    """Return integer junction heights, half-unit profiles and pavement cells."""
    if mode not in ("flat", "gentle", "rolling"):
        raise ValueError("invalid grade mode")
    bridge = roads.get("bridge")
    reserved = {item["road_segment_id"] for group in (roads.get("obstacles", ()), interactions, dynamic)
                for item in group}
    if bridge:
        reserved.add(bridge["road_segment_id"])
    nodes = _junctions(roads, spawn, mode, reserved)
    profiles, pavement = {}, {}
    for s in roads["segments"]:
        sid = s["segment_id"]
        a, b, n = ends(s)
        profile = _profile(n, nodes[a], nodes[b], margin=2 if mode == "gentle" else 3)
        axis = 1 if s["axis"] == "z" else 0
        if bridge and sid == bridge["road_segment_id"]:
            middle = abs(bridge["center"][2*axis] - a[axis])
            profile = [2 if abs(i-middle) <= 4 else int(abs(i-middle) <= 6) for i in range(n+1)]
        profiles[sid] = profile
        cells = map(tuple, s["cells_xz"]) if "cells_xz" in s else footprint(s["bbox_xz"])
        for p in cells:
            v = profile[min(n, abs(p[axis] - a[axis]))]
            if pavement.setdefault(p, v) != v:
                raise ValueError(f"{sid}: conflicting pavement heights at {p}")
    if any(pavement.get(p) != 2*v for p, v in nodes.items()):
        raise ValueError("inconsistent junction height")
    if mode != "flat" and not any(nodes.values()):
        raise ValueError("no usable grade between junctions, try a larger map or a different seed")
    return nodes, profiles, pavement


def uses_legacy_grades(spec, roads):
    """A stream used to imply raised approaches, even for the flat preset."""
    mode = spec.get("terrain", "flat")
    if mode not in ("flat", "gentle", "rolling"):
        raise ValueError("invalid terrain")
    bridge = roads.get("bridge", {})
    if "deck_y" in bridge:
        if (mode != "flat" or type(bridge["deck_y"]) is not int
                or bridge["deck_y"] != roads.get("surface_y")):
            raise ValueError("incorrect level bridge height")
        return False
    return mode != "flat" or "bridge" in roads


def read_pavement(manifest):
    """Validate the stored road heights without loading a voxel array."""
    roads, spec = manifest.get("road_network", {}), manifest.get("spec", {})
    mode = spec.get("terrain", "flat")
    bridge = spec.get("bridge_mode", "off")
    if bridge not in ("off", "stream") or ("bridge" in roads) != (bridge == "stream"):
        raise ValueError("inconsistent bridge option")
    if not uses_legacy_grades(spec, roads):
        if any("grade_half_units" in segment for segment in roads.get("segments", ())):
            raise ValueError("unexpected grade profile on flat roads")
        if "bridge" in roads:
            feet = manifest["world"]["feet_y"]
            if any(node["world_pos"][1] != feet for node in roads["nodes"]):
                raise ValueError("incorrect junction height")
            if any(p[1] != feet for seg in roads["segments"] for p in seg["centerline"]):
                raise ValueError("incorrect endpoint height")
        return {}
    world = manifest["world"]
    nodes, profiles, pavement = grade_plan(roads, world["spawn_pos"], mode,
                                            manifest.get("interactions", ()), manifest.get("dynamic_obstacles", ()))
    feet = world["feet_y"]
    for node in roads["nodes"]:
        p = node["world_pos"]
        if p[1] != feet + nodes[xz(p)]:
            raise ValueError("incorrect junction height")
    for segment in roads["segments"]:
        sid = segment["segment_id"]
        stored = segment.get("grade_half_units")
        if stored != profiles[sid] or any(type(v) is not int for v in stored):
            raise ValueError(f"{sid}: incorrect grade profile")
        if any(p[1] != feet + nodes[xz(p)] for p in segment["centerline"]):
            raise ValueError(f"{sid}: incorrect endpoint height")
    return pavement
