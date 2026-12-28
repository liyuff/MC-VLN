"""Check real integer player positions at doors without changing archived maps.

The player stands at a grid *corner* in captures, not at the centre of a
block. At an integer x,z the body extends into four columns. Only reject
known full cubes in generated building palettes. Stairs, plants, panes and
doors have state-specific shapes and are not full-cube evidence.
"""

from itertools import product


_FULL = {
    "stone", "stone_bricks", "bricks", "sandstone", "cut_sandstone", "smooth_sandstone",
    "cobblestone", "mossy_cobblestone", "mossy_stone_bricks", "grass_block", "dirt",
    "snow_block", "glass", "ice", "packed_ice", "blue_ice", "pumpkin", "hay_block",
    "terracotta", "sand", "granite", "andesite", "diorite", "polished_andesite",
}
_SUFFIXES = ("_planks", "_log", "_wood", "_concrete", "_terracotta", "_stained_glass",
             "_wool", "_bricks", "_ore")


def blocked_approaches(manifest, grid, origin, names):
    """Return only the doorway poses intersecting a known full cube at feet or head."""
    buildings = manifest.get("buildings", ())
    if isinstance(buildings, dict):
        buildings = buildings.values()
    poses = {tuple(entry["approach_world_pos"]) for building in buildings
             for entry in building.get("entrances", ()) if entry.get("approach_world_pos")}
    if not poses:
        return frozenset()
    full = set()
    for i, name in enumerate(names):
        block = name.removeprefix("minecraft:").split("[", 1)[0]
        if block in _FULL or block.endswith(_SUFFIXES):
            full.add(i)
    blocked = set()
    for pos in poses:
        if len(pos) != 3 or not all(type(v) is int for v in pos):
            continue
        x, y, z = (v - int(o) for v, o in zip(pos, origin))
        for cell in product((x-1, x), (y, y+1), (z-1, z)):
            if (all(0 <= v < n for v, n in zip(cell, grid.shape)) and grid[cell] in full):
                blocked.add(pos)
                break
    return frozenset(blocked)


def endpoint_issue(route, blocked):
    """A building entrance and its road endpoint can share one physical position."""
    if blocked:
        path = route["path_world"]
        if tuple(path[0]) in blocked:
            return "blocked_entrance_start"
        if tuple(path[route.get("turnaround_index", -1)]) in blocked:
            return "blocked_entrance_goal"
    return None


def load_blocked_approaches(folder):
    """Capture preflight for existing batches, including the route-only CLI."""
    import json
    import numpy as np

    voxels, metadata = folder / "voxels.npz", folder / "manifest.json"
    if not voxels.is_file() or not metadata.is_file():
        return frozenset()
    manifest = json.loads(metadata.read_bytes())
    if not manifest.get("buildings"):
        return frozenset()
    with np.load(voxels, allow_pickle=False) as data:
        return blocked_approaches(manifest, data["grid"], data["origin"], data["block_names"].tolist())
