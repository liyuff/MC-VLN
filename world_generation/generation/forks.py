"""Replace selected T junctions with real symmetric forks.

Each stem ends before the cross street. Both 45 degree arms reconnect to
that street, with no hidden straight exit or disconnected decorative branch.
"""
from random import Random

from .diagonal import bounds, diagonal_cells
from .geometry import overlaps


def reserve_forks(streets, radius, spec):
    candidates = []
    rng = Random(f"forks:{spec.seed}")
    for stem in streets:
        d = 0 if stem.axis == "x" else 1
        cross = "z" if d == 0 else "x"
        for sign in (-1, 1):
            edge = sign*radius
            if (stem.lo if sign < 0 else stem.hi) != edge or stem.hi - stem.lo < 22:
                continue
            length = min(14, (stem.hi-stem.lo)//2)
            if abs(stem.fixed) + length + 6 >= radius:
                continue
            center = stem.point(edge-sign*length)
            arms = [(edge, stem.fixed+t*length) if d == 0 else (stem.fixed+t*length, edge)
                    for t in (-1, 1)]
            perimeter = [s for s in streets if s.axis == cross and s.fixed == edge]
            if not all(any(s.lo <= i <= s.hi for s in perimeter)
                       for i in range(stem.fixed-length-4, stem.fixed+length+5)):
                continue
            # Reserve enough room for three-wide paving and visible lead-ins.
            box = bounds([center, *arms])
            box = {key: [v+i*6 for v in box[key]] for key, i in (("min", -1), ("max", 1))}
            if any(overlaps(box, s.reserved(0)) for s in streets if s is not stem and s not in perimeter):
                continue
            candidates.append((rng.random(), stem, sign, center, arms, box))
    chosen, sides = [], set()
    for _, stem, sign, center, arms, box in sorted(candidates, key=lambda item: -item[0]):
        if (stem.axis, sign) in sides or any(overlaps(box, other, 2) for _, _, other in chosen):
            continue
        if sign < 0:
            stem.lo = center[0 if stem.axis == "x" else 1]
        else:
            stem.hi = center[0 if stem.axis == "x" else 1]
        chosen.append((center, arms, box))
        sides.add((stem.axis, sign))
        if len(chosen) >= min(3, spec.max_diagonal_roads//2):
            break
    return chosen


def connect_forks(roads, forks):
    nodes = {tuple(n["world_pos"][::2]): n for n in roads["nodes"]}
    for i, (center, arms, _) in enumerate(forks, 1):
        hub = nodes[center]
        adjacent = [s for s in roads["segments"] if hub["node_id"] in (s["from_node"], s["to_node"])]
        if len(adjacent) != 1 or adjacent[0]["kind"] != "main":
            return False
        stem = adjacent[0]
        hub.update(junction_type="y_fork", stem_node=stem["to_node"] if stem["from_node"] == hub["node_id"]
                   else stem["from_node"])
        for j, end in enumerate(arms, 1):
            endpoint = nodes[end]
            cells = diagonal_cells(center, end)
            roads["segments"].append(dict(segment_id=f"road_fork_{i:02d}_{j}", axis="diag", kind="main",
                                          width=3, from_node=hub["node_id"], to_node=endpoint["node_id"],
                                          centerline=[hub["world_pos"], endpoint["world_pos"]],
                                          bbox_xz=bounds(cells), cells_xz=cells, target_building_id=None))
    roads["geometry"] = "diagonal"
    return True


def verify_forks(roads, enabled):
    nodes = {n["node_id"]: n for n in roads["nodes"]}
    forks = [n for n in nodes.values() if "junction_type" in n or "stem_node" in n]
    if bool(forks) != enabled:
        raise ValueError("inconsistent Y junction option")
    for hub in forks:
        i, (x, _, z) = hub["node_id"], hub["world_pos"]
        if hub.get("junction_type") != "y_fork" or hub.get("stem_node") not in nodes:
            raise ValueError("invalid Y fork metadata")
        a, _, b = nodes[hub["stem_node"]]["world_pos"]
        dx, dz = x-a, z-b
        if bool(dx) == bool(dz):
            raise ValueError("fork stem must be an orthogonal street")
        stem, turns = 0, []
        for s in roads["segments"]:
            p, q = s["from_node"], s["to_node"]
            if i not in (p, q):
                continue
            if s["kind"] != "main":
                raise ValueError("unexpected spur at fork")
            j = p if i == q else q
            if j == hub["stem_node"]:
                stem += 1
                continue
            u, _, v = nodes[j]["world_pos"]
            dot, cross = dx*(u-x)+dz*(v-z), dx*(v-z)-dz*(u-x)
            if s["axis"] != "diag" or dot <= 0 or dot != abs(cross):
                raise ValueError("invalid Y fork angle")
            turns.append(cross)
        if stem != 1 or len(turns) != 2 or sum(turns) != 0:
            raise ValueError("a Y junction requires one stem and two symmetric exits")
