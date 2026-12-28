"""Reproducible natural cover on the open ground between streets and lots."""

from collections import Counter
from random import Random

import numpy as np

from .geometry import layout_chunk_bounds

GRASS = "minecraft:grass_block[snowy=false]"
SOIL = {
    "plains": GRASS,
    "desert": "minecraft:sand",
    "savanna": "minecraft:coarse_dirt",
    "snowy": "minecraft:snow_block",
    "taiga": "minecraft:podzol[snowy=false]",
}
# Percent of eligible cells. Each entry covers one cell regardless of snow depth.
RATES = {"plains": 16, "desert": 5, "savanna": 9, "snowy": 20, "taiga": 16}
COVER = {
    "plains": (("grass", "dandelion", "poppy", "azure_bluet", "cornflower", "oxeye_daisy"),
               (76, 5, 5, 4, 5, 5)),
    "snowy": (("snow[layers=1]", "snow[layers=2]", "snow[layers=3]"), (57, 29, 14)),
    "savanna": (("grass",), (1,)),
    "taiga": (("fern", "red_mushroom", "brown_mushroom"), (72, 14, 14)),
    "desert": (("dead_bush", "cactus[age=0]"), (79, 21)),
}


def environment_for(spec, buildings):
    if spec.environment != "auto":
        return spec.environment
    # All ordinary buildings and props on a new map share one canonical style.
    return next((b["style"] for b in buildings if b["style"] in SOIL), spec.style or "plains")


def available(origin, shape, buildings, roads):
    ox, oz = origin
    free = np.ones(shape, dtype=bool)

    def clear(x, z, u, v, margin):
        free[max(0, x-ox-margin):u-ox+margin+1, max(0, z-oz-margin):v-oz+margin+1] = False

    for building in buildings:
        box = building["footprint_xz"]
        clear(*box["min"], *box["max"], 2)
    if "bridge" in roads:
        box = roads["bridge"]["bbox_xz"]
        clear(*box["min"], *box["max"], 1)
    degree = Counter()
    for segment in roads["segments"]:
        if segment["kind"] == "main":
            degree.update((segment["from_node"], segment["to_node"]))
        if "cells_xz" in segment:
            for x, z in segment["cells_xz"]:
                clear(x, z, x, z, 3)
        else:
            box = segment["bbox_xz"]
            clear(*box["min"], *box["max"], 3)
    for node in roads["nodes"]:
        if degree[node["node_id"]] >= 3:
            x, _, z = node["world_pos"]
            clear(x, z, x, z, 8)
    return free


def _ordered_sites(free, seed, environment):
    # Interpolate coarse noise to form patches. Separate draws break up their edges.
    rng = Random(f"ground:1:{seed}:{environment}")
    width, depth = free.shape
    scale = 4 if environment == "snowy" else 5
    noise = [[rng.random() for _ in range(depth//scale+2)] for _ in range(width//scale+2)]

    def priority(pos):
        x, z = pos
        i, dx = divmod(x, scale)
        j, dz = divmod(z, scale)
        a, b = dx/scale, dz/scale
        value = ((1-a)*((1-b)*noise[i][j]+b*noise[i][j+1])
                 + a*((1-b)*noise[i+1][j]+b*noise[i+1][j+1]))
        return value + rng.random() * (0.43 if environment == "snowy" else 0.9)

    return sorted(np.argwhere(free).tolist(), key=priority)


def plan(seed, origin, buildings, roads, environment):
    """Return array-relative sites and the metadata needed for an offline replay."""
    if environment not in SOIL:
        raise ValueError("unknown ground environment")
    # Use the minimum layout bounds even when the caller requests extra empty
    # border chunks. This keeps every existing block fixed in world coordinates.
    first, last = layout_chunk_bounds(buildings, roads, 4)
    base = [n*16 for n in first]
    shape = [(hi-lo+1)*16 for lo, hi in zip(first, last)]
    free = available(base, shape, buildings, roads)
    width, depth = free.shape
    eligible = int(free.sum())
    percent = RATES[environment]
    target = round(eligible * percent / 100)
    materials = Random(f"material:1:{seed}:{environment}")
    cells = {}
    blocked = set()
    for x, z in _ordered_sites(free, seed, environment):
        if len(cells) == target:
            break
        if (x, z) in blocked:
            continue
        name = materials.choices(*COVER[environment])[0]
        if name.startswith("cactus"):
            ring = {(x+i, z+j) for i in (-1, 0, 1) for j in (-1, 0, 1) if i or j}
            if (not 0 < x < width-1 or not 0 < z < depth-1 or
                    ring.intersection(cells) or not free[x-1:x+2, z-1:z+2].all()):
                name = "dead_bush"
            else:
                blocked.update(ring)
        cells[x, z] = "minecraft:" + name
    if len(cells) != target:
        raise ValueError("insufficient space for natural decoration")
    dx, dz = base[0]-origin[0], base[1]-origin[2]
    summary = dict(version=1, environment=environment, percent=percent, eligible=eligible,
                   total=len(cells), counts=dict(Counter(cells.values())))
    return {(x+dx, z+dz): state for (x, z), state in cells.items()}, summary


def decorate(canvas, spec, buildings, roads):
    cells, canvas.natural_decor = plan(spec.seed, canvas.origin, buildings, roads, canvas.environment)
    y = canvas.surface_y
    for (x, z), state in cells.items():
        if canvas.grid[x, y+1, z] or canvas.palette[canvas.grid[x, y, z]] != canvas.ground:
            raise ValueError("occupied natural decoration site")
        canvas.grid[x, y+1, z] = canvas.index(state)
