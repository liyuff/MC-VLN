"""Optional 45-degree links between perpendicular main streets of an existing grid."""
from collections import defaultdict
from itertools import product
from random import Random

from .geometry import road_box
from .spec import MAX_DIAGONAL_ROADS


def diagonal_cells(a, b):
    """Digitize a 3-block strip by cell centers, with flat end caps."""
    dx, dz = b[0]-a[0], b[1]-a[1]
    if abs(dx) != abs(dz) or not dx:
        raise ValueError("diagonal links must be nonzero 45 degree lines")
    n = abs(dx)
    sx, sz = dx//n, dz//n
    # Perpendicular distance is abs(i-j)/sqrt(2). Use a 1.5 block radius.
    return [[a[0]+sx*i, a[1]+sz*j]
            for i in range(-1, n+2) for j in range(i-2, i+3)
            if 0 <= i+j <= 2*n]


def bounds(cells):
    return {"min": list(map(min, zip(*cells))), "max": list(map(max, zip(*cells)))}


def _rectangle(box):
    (x, z), (end_x, end_z) = box["min"], box["max"]
    return product(range(x, end_x+1), range(z, end_z+1))


def _candidates(roads, buildings, rng):
    """Cut a corner only where the entire new strip fits between existing lots."""
    streets = defaultdict(dict)
    branches = defaultdict(set)
    occupied, verge = set(), set()
    for building in buildings:
        box = building["footprint_xz"]
        occupied.update(_rectangle(box))
        if building["worldgen_tier"] != "prop":
            verge.update(_rectangle({"min": [i-1 for i in box["min"]],
                                      "max": [i+1 for i in box["max"]]}))
    for s in roads["segments"]:
        if s["axis"] == "diag":
            # Do not cut a fork approach, touch a fork arm or create a fourth exit.
            occupied.update((x+i, z+j) for x, z in s["cells_xz"] for i in range(-6, 7) for j in range(-6, 7))
            continue
        if s["kind"] != "main":
            occupied.update(_rectangle(s["bbox_xz"]))
            continue
        a, b = [(x, z) for x, _, z in s["centerline"]]
        dx, dz = b[0]-a[0], b[1]-a[1]
        n = abs(dx)+abs(dz)
        if not n:
            continue
        u, v = dx//n, dz//n
        branches[a].add((u, v))
        branches[b].add((-u, -v))
        for i in range(1, n):
            streets[s["axis"]][a[0]+i*u, a[1]+i*v] = (s, min(i, n-i))
    # Check the centerline all the way to the corner, even across spur cuts.
    centers = {k: set(streets[k]) for k in ("x", "z")}
    for p, directions in branches.items():
        for u, v in directions:
            centers["x" if u else "z"].add(p)
    for (x, z), directions in branches.items():
        for u, v in product((-1, 1), repeat=2):
            if (u, 0) not in directions or (0, v) not in directions:
                continue
            for d in range(1, 21):
                a, b = (x+d*u, z), (x, z+d*v)
                if a not in centers["x"] or b not in centers["z"]:
                    break
                if d < 10 or a not in streets["x"] or b not in streets["z"]:
                    continue
                (east, ex), (south, ez) = streets["x"][a], streets["z"][b]
                if min(ex, ez) < 4:
                    continue
                cells = diagonal_cells(a, b)
                if any(tuple(p) in occupied for p in cells):
                    continue
                # Only the two end caps may intersect existing main streets.
                if any(((i, j+t) in centers["x"] and j+t != z) or
                       ((i+t, j) in centers["z"] and i+t != x)
                       for i, j in cells for t in (-1, 0, 1)):
                    continue
                score = min(ex, ez, 8) + d/2 + rng.random()*3
                if not any(tuple(p) in verge for p in cells):
                    score += 12  # Leave grass between slanted roads and walls when possible.
                yield score, (x, z), (a, east), (b, south), cells


def add_diagonals(roads, buildings, seed, limit=MAX_DIAGONAL_ROADS):
    """Insert true graph vertices on each approach. Return False if no link fits."""
    candidates = sorted(_candidates(roads, buildings, Random(f"diag:{seed}")),
                        key=lambda item: -item[0])
    if not candidates:
        return False
    segments, nodes = roads["segments"], roads["nodes"]
    cuts = defaultdict(list)
    taken, buffer = set(), set()
    y = roads["surface_y"] + 1
    new = []
    for _, corner, start, end, cells in candidates:
        if corner in taken or any(tuple(p) in buffer for p in cells):
            continue
        taken.add(corner)
        endpoints = []
        for (x, z), seg in (start, end):
            node = dict(node_id=f"node_{len(nodes):03d}", kind="intersection", world_pos=[x, y, z])
            nodes.append(node)
            cuts[seg["segment_id"]].append(node)
            endpoints.append(node)
        a, b = endpoints
        new.append(dict(segment_id=f"road_diag_{len(new)+1:03d}", kind="main", axis="diag",
                        from_node=a["node_id"], to_node=b["node_id"], width=3,
                        centerline=[a["world_pos"], b["world_pos"]], bbox_xz=bounds(cells),
                        cells_xz=cells, target_building_id=None))
        buffer.update((x+i, z+j) for x, z in cells for i in range(-7, 8) for j in range(-7, 8))
        if len(new) >= limit:
            break

    updated = []
    by_id = {n["node_id"]: n for n in nodes}
    for seg in segments:
        sid = seg["segment_id"]
        if sid not in cuts:
            updated.append(seg)
            continue
        a, b = by_id[seg["from_node"]], by_id[seg["to_node"]]
        chain = [a, *sorted(cuts[sid], key=lambda n: n["world_pos"],
                            reverse=a["world_pos"] > b["world_pos"]), b]
        for i, (start, end) in enumerate(zip(chain, chain[1:])):
            u, v = start["world_pos"], end["world_pos"]
            updated.append(dict(seg, segment_id=f"{sid}_{i}" if i else sid,
                                from_node=start["node_id"], to_node=end["node_id"],
                                centerline=[u, v], bbox_xz=road_box(u[::2], v[::2], seg["axis"], 3)))
    roads.update(geometry="diagonal", segments=updated + new)
    for node in nodes:
        if node.get("junction_type") == "y_fork":
            i = node["node_id"]
            stem, = (s for s in updated if s["axis"] != "diag" and i in (s["from_node"], s["to_node"]))
            node["stem_node"] = stem["from_node"] if stem["to_node"] == i else stem["to_node"]
    return True

