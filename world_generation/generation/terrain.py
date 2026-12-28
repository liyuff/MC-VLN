"""Lift each lot, street and its actual Minecraft blocks together.

Feet Y and surface Y retain the flat base reference. The manifest stores real
3-D endpoints and a reproducible half-block profile on each road. Grading is
reversible so that offline verification can also apply all original layout,
paving, obstacle, gate and outdoor clearance checks to the underlying map.
"""
from copy import deepcopy

import nbtlib
import numpy as np

from grades import footprint, grade_plan, xz
from .bridge import changes, bridge_sites
from .dynamic_sites import RADIUS
from .geometry import approach

SLAB = "minecraft:smooth_stone_slab[type=bottom,waterlogged=false]"


def _elevations(buildings, roads, spawn, mode, gates, dynamic, origin, size):
    nodes, profiles, pavement = grade_plan(roads, spawn, mode, gates, dynamic)
    pads = {}
    ox, oz = xz(origin)
    fixed = np.full((size[0], size[2]), -1, dtype=np.int16)

    def pin(x, z, value):
        i, k = x-ox, z-oz
        if (not (0 <= i < size[0] and 0 <= k < size[2]) or fixed[i, k] not in (-1, value)):
            raise ValueError(f"incompatible terrain constraints at {(x, z)}")
        fixed[i, k] = value

    for (x, z), value in pavement.items():
        pin(x, z, value)
    for b in buildings:
        box = b["footprint_xz"]
        if b["entrances"]:
            entry, = (e for e in b["entrances"] if e["is_primary"])
            level = nodes[xz(entry["approach_world_pos"])]
        else:
            i, j = [a+b for a, b in zip(box["min"], box["max"])]
            near = min(pavement, key=lambda p: (2*p[0]-i)**2 + (2*p[1]-j)**2)
            level = (pavement[near]+1)//2
        pads[b["instance_id"]] = level
        for x, z in footprint(box):
            pin(x, z, 2*level)
    for item in (*roads.get("obstacles", ()), *gates):
        for x, _, z in item["blocks"]:
            pin(x, z, 0)
    for item in dynamic:
        x, _, z = item["center"]
        dx, dz = (1, 0) if item["axis"] == "x" else (0, 1)
        r = RADIUS[item["kind"]]
        for u in range(-2, 3):
            for v in range(-r, r+1):
                pin(x+u*dx+v*dz, z+u*dz+v*dx, 0)
    if "bridge" in roads:
        for p in footprint(roads["bridge"]["bbox_xz"]):
            if p not in pavement:
                pin(*p, 0)
    # Smooth only unused land. Round to whole blocks there, leaving the full
    # width of all roads, frontage pads and the flat outer border untouched.
    free = fixed < 0
    level = np.where(free, 0, fixed).astype(np.float32)
    core = level[1:-1, 1:-1]
    mask = free[1:-1, 1:-1]
    if mode != "flat":
        for _ in range(256):
            mean = .25 * (level[2:, 1:-1]+level[:-2, 1:-1]+level[1:-1, 2:]+level[1:-1, :-2])
            np.copyto(core, mean, where=mask)
    heights = np.where(free, np.rint(level * .5) * 2, fixed).astype(np.int16)
    return heights, nodes, profiles, pads


def _positions(buildings, roads, nodes, profiles, pads, direction):
    # The generator shares list objects for many coincident endpoints. Always
    # replace a coordinate instead of mutating an aliased list in place.
    def shifted(p, rise):
        return [p[0], p[1] + direction*rise, p[2]]

    for b in buildings:
        rise = pads[b["instance_id"]]
        b["origin"] = shifted(b["origin"], rise)
        b["bbox"] = {name: shifted(p, rise) for name, p in b["bbox"].items()}
        for e in b["entrances"]:
            for key in ("world_pos", "approach_world_pos"):
                if e[key] is not None:
                    e[key] = shifted(e[key], rise)
            for key in ("door_world_positions", "connector_world_positions"):
                e[key] = [shifted(p, rise) for p in e[key]]
    for node in roads["nodes"]:
        p = node["world_pos"]
        node["world_pos"] = shifted(p, nodes[xz(p)])
    for s in roads["segments"]:
        s["centerline"] = [shifted(p, nodes[xz(p)]) for p in s["centerline"]]
        expected = profiles[s["segment_id"]]
        if direction == 1:
            s["grade_half_units"] = expected
        else:
            stored = s.pop("grade_half_units", None)
            if stored != expected or any(type(v) is not int for v in stored):
                raise ValueError("incorrect grade profile")


def _landings(buildings, roads, grid, origin, *, restore=False):
    """Keep the last paved row, but stop short of steps overhanging the goal.

    A player stands across four cells at integer coordinates. A farm or a
    raised porch can put the closest half step under one foot. Use the same
    base blocks before lifting and after lowering to validate the setback.
    """
    ox, oz = xz(origin)
    by_id = {b["instance_id"]: b for b in buildings}
    nodes = {n["node_id"]: n for n in roads["nodes"]}
    for s in roads["segments"]:
        if s["kind"] != "spur":
            continue
        building = by_id[s["target_building_id"]]
        if "approach_inset" in building:
            continue  # Audited paving inside the lot has its own endpoint checks.
        entry, = (e for e in building["entrances"] if e["is_primary"])
        ref = (entry["connector_world_positions"] or [entry["world_pos"]])[0]
        edge = approach(building["footprint_xz"], ref, entry["outdoor_facing"], roads["surface_y"]+1)
        x, y, z = edge
        a, _, b = s["centerline"][0]
        stop = edge
        if max(abs(a-x), abs(b-z)) >= 3 and grid[x-ox-1:x-ox+1, y:y+2, z-oz-1:z-oz+1].any():
            stop = [x + (a > x) - (a < x), y, z + (b > z) - (b < z)]
        expected, target = (stop, edge) if restore else (edge, stop)
        node = nodes[s["to_node"]]
        if not (entry["approach_world_pos"] == s["centerline"][1] == node["world_pos"] == expected):
            raise ValueError(f"{s['segment_id']}: incorrect entrance landing")
        entry["approach_world_pos"] = s["centerline"][1] = node["world_pos"] = target


def apply_terrain(canvas, spec, buildings, roads, spawn, gates, dynamic):
    _landings(buildings, roads, canvas.grid, canvas.origin)
    heights, nodes, profiles, pads = _elevations(buildings, roads, spawn, spec.terrain, gates,
                                                dynamic, canvas.origin, canvas.grid.shape)
    ox, oz = xz(canvas.origin)
    old = canvas.grid
    width, height, depth = old.shape
    raised = max(b["bbox"]["max"][1]+pads[b["instance_id"]] for b in buildings)
    top = max(raised, spec.surface_y+int(heights.max()//2)+4)
    new_height = max(height, ((top+16)//16)*16)
    if new_height > 256:
        raise ValueError("terrain exceeds world height")
    # Add dirt just above bedrock, preserving all foundations and excavations.
    grid = np.zeros((width, new_height, depth), dtype=old.dtype)
    grid[:, 0, :] = old[:, 0, :]
    for delta in np.unique(heights//2):
        i, k = np.where(heights//2 == delta)
        end = min(height, new_height-delta)
        if old[i, end:, k].any():
            raise ValueError("raising terrain would truncate a block")
        grid[i, 1:1+delta, k] = canvas.index("minecraft:dirt")
        grid[i, 1+delta:end+delta, k] = old[i, 1:end, k]
    i, k = np.where(heights % 2)
    y = spec.surface_y + 1 + heights[i, k]//2
    if grid[i, y, k].any() or grid[i, y+1, k].any() or grid[i, y+2, k].any():
        raise ValueError("insufficient headroom above a grade transition")
    grid[i, y, k] = canvas.index(SLAB)
    if "bridge" in roads:
        for (x, y, z), before, after in changes(roads["bridge"], spec.surface_y, spec.road_block, canvas.ground):
            if canvas.palette[grid[x-ox, y, z-oz]] != before:
                raise ValueError("occupied bridge crossing")
            grid[x-ox, y, z-oz] = canvas.index(after)
    entities = {}
    for (x, y, z), tag in canvas.entities.items():
        new_y = y + int(heights[x-ox, z-oz]//2)
        tag["y"] = nbtlib.Int(new_y)
        entities[x, new_y, z] = tag
    canvas.entities, canvas.grid = entities, grid
    _positions(buildings, roads, nodes, profiles, pads, 1)


def verified_base(manifest, actual, ids, ground):
    """Replay grades from the topology, then invert only the verified changes."""
    base = deepcopy(manifest)
    world, spec, roads = base["world"], base["spec"], base["road_network"]
    buildings, gates = base["buildings"], base.get("interactions", ())
    origin = world["bounds"]["min"]
    ox, oz = xz(origin)
    if spec.get("bridge_mode") == "stream":
        if roads.get("bridge") not in bridge_sites(base["seed"], roads, buildings):
            raise ValueError("incorrect bridge plan")
        if any(item["road_segment_id"] == roads["bridge"]["road_segment_id"]
               for item in (*roads.get("obstacles", ()), *gates, *base.get("dynamic_obstacles", ()))):
            raise ValueError("occupied bridge segment")
    heights, nodes, profiles, pads = _elevations(buildings, roads, world["spawn_pos"],
                                                spec.get("terrain", "flat"), gates,
                                                base.get("dynamic_obstacles", ()), origin, actual.shape)
    _positions(buildings, roads, nodes, profiles, pads, -1)
    grid = actual.copy()
    if "bridge" in roads:
        for (x, y, z), before, after in changes(roads["bridge"], spec["surface_y"], spec["road_block"], ground):
            if grid[x-ox, y, z-oz] != ids[after]:
                raise ValueError("bridge voxel mismatch")
            grid[x-ox, y, z-oz] = ids[before]
    i, k = np.where(heights % 2)
    y = world["feet_y"] + heights[i, k]//2
    if (np.any(grid[i, y, k] != ids[SLAB]) or grid[i, y+1, k].any() or grid[i, y+2, k].any()):
        raise ValueError("incorrect slab or insufficient slope headroom")
    grid[i, y, k] = 0
    for delta in np.unique(heights//2):
        if not delta:
            continue
        i, k = np.where(heights//2 == delta)
        if np.any(grid[i, 1:1+delta, k] != ids["minecraft:dirt"]):
            raise ValueError("missing terrain foundation")
        grid[i, 1:-delta, k] = grid[i, 1+delta:, k]
        grid[i, -delta:, k] = 0
    _landings(buildings, roads, grid, origin, restore=True)
    return base, grid
