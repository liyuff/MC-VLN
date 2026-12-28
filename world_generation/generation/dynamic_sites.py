"""Seeded crossings. The runtime pack places their blocks on chunk activation."""
from math import dist
from random import Random

from .geometry import overlaps

NODE_GAP = 10
SPACING = 20
# Includes the trestle base and the buffers at the ends of the track.
RADIUS = {"rising_pillar": 1, "rising_gate": 2, "pendulum": 4, "minecart": 6}


def _candidates(kind, buildings, roads, gates, spawn, bounds):
    reserved = [*roads.get("obstacles", ()), *gates]
    excluded = {o["road_segment_id"] for o in reserved}
    if "bridge" in roads:
        excluded.add(roads["bridge"]["road_segment_id"])
    points = [pt for o in reserved for pt in (o["center"], o.get("trigger")) if pt]
    nodes = [spawn, *(node["world_pos"] for node in roads["nodes"])]
    radius = RADIUS[kind]
    for s in roads["segments"]:
        if (s["kind"] != "main" or s["width"] != 3 or s["axis"] not in ("x", "z")
                or s["segment_id"] in excluded):
            continue
        dx, dz = (1, 0) if s["axis"] == "x" else (0, 1)
        a, b = s["centerline"]
        length = abs(b[0]-a[0]) + abs(b[2]-a[2])
        rx, rz = 2*dx + radius*dz, 2*dz + radius*dx
        for i in sorted(range(NODE_GAP, length-NODE_GAP+1), key=lambda k: abs(2*k-length)):
            x, y, z = min(a[0], b[0])+i*dx, a[1], min(a[2], b[2])+i*dz
            pos = [x,y,z]
            if any(dist(pos, p) < NODE_GAP for p in nodes) or any(dist(pos, p) < SPACING for p in points):
                continue
            box = dict(min=[x-rx,z-rz], max=[x+rx,z+rz])
            if "bridge" in roads and overlaps(box, roads["bridge"]["bbox_xz"]):
                continue
            if any(box["min"][n] < bounds["min"][2*n] or box["max"][n] > bounds["max"][2*n] for n in (0,1)):
                continue
            if any(overlaps(box, bld["footprint_xz"]) for bld in buildings):
                continue
            if any(t is not s and overlaps(box, t["bbox_xz"]) for t in roads["segments"]):
                continue
            yield s, pos
            break


def plan_dynamic(seed, types, buildings, roads, gates, spawn, bounds):
    """Place one of each requested type, trying constrained sites first."""
    rng = Random(f"dynamic:{seed}")
    options = {}
    for kind in types:
        options[kind] = list(_candidates(kind, buildings, roads, gates, spawn, bounds))
        rng.shuffle(options[kind])
    selected = {}

    def pick(remaining):
        if not remaining:
            return True
        kind, *rest = remaining
        for s, pos in options[kind]:
            if any(t is s or dist(pos, p) < SPACING for t,p in selected.values()):
                continue
            selected[kind] = s, pos
            if pick(rest):
                return True
            del selected[kind]
        return False

    if not pick(sorted(types, key=lambda k: len(options[k]))):
        raise ValueError("Not enough safe straight roads for dynamic obstacles. Try another world seed or fewer types.")
    result = []
    for i, kind in enumerate(types, 1):
        s, pos = selected[kind]
        period = 100 if kind == "rising_pillar" else 132
        result.append(dict(id=f"dynamic_{i:03d}", kind=kind, center=pos, axis=s["axis"],
                           road_segment_id=s["segment_id"], period_ticks=period,
                           initial_phase=rng.randrange(period)))
    return result


def plan_installations(seed, buildings, roads, spawn, bounds, gate_types, side, dynamic_types,
                       max_trigger_distance, **gate_options):
    """Retain the seeded plan when feasible. Reserve scarce crossing sites on failure."""
    from .interactions import plan_interactions

    def gates_for(crossings=()):
        return plan_interactions(seed, gate_types, side, buildings, roads,
                                 max_trigger_distance, crossings=crossings, **gate_options)

    def crossings_for(gates):
        return plan_dynamic(seed, dynamic_types, buildings, roads, gates, spawn, bounds)

    gates = gates_for()
    try:
        dynamic = crossings_for(gates)
    except ValueError:
        if not gates or not dynamic_types:
            raise
        # A gate can use a short street, but e.g. a minecart needs six
        # clear blocks on either side. Keep every requested type and all
        # clearance checks when replanning the gates around these sites.
        gates = gates_for(crossings_for(()))
        dynamic = crossings_for(gates)
    return gates, dynamic


def fixture_commands(ob):
    """The grid stays the static navigation layer. All moving scenery lives in the pack."""
    x,y,z = ob["center"]
    dx,dz = (1,0) if ob["axis"] == "x" else (0,1)
    commands = []

    def put(side, height, material, forward=0):
        xx,zz = x+side*dz+forward*dx, z+side*dx+forward*dz
        commands.append(f"setblock {xx} {y+height} {zz} minecraft:{material}")

    if ob["kind"] == "rising_gate":
        # No header, outrigger or solid frame in the line of sight.
        for sign in (-1,1):
            for h in range(3):
                put(2*sign,h,"stone_brick_wall[up=true]")
    elif ob["kind"] == "pendulum":
        for i in range(-4,5):
            put(i,5,"gold_block" if not i else "polished_andesite")
        for sign in (-1,1):
            for h in range(5):
                put(4*sign,h,"yellow_concrete" if h in (1,4) else "polished_blackstone_bricks")
            put(4*sign,5,"sea_lantern")
            for f in (-1,1):
                put(4*sign,0,"stone_bricks",f)
    elif ob["kind"] == "minecart":
        shape = "north_south" if dx else "east_west"
        for i in range(-5,6):
            put(i,0,f"rail[shape={shape}]")
        for sign in (-1,1):
            put(6*sign,0,"polished_blackstone_bricks")
            put(6*sign,1,"red_concrete")
    return commands
