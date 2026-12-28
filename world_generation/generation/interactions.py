"""World-fixed gates with local controls or a one-sided, latching remote trigger."""

import math
import random

from trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE

from .geometry import overlaps
from .rotator import format_block_state

KINDS = ("wooden_door", "pressure_plate", "button", "lever")
REMOTE = ("pressure_plate", "lever")
CARDINAL = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}
SIDES = ("random", "left", "right")
NODE_GAP = 8
SPACING = 18
TRIGGER_OFFSET = 2
LATCH_CLEARANCE = 5
REPEATER_SPACING = 12


def parse_types(value):
    if isinstance(value, str):
        value = [k.strip() for k in value.split(",")]
    if (not isinstance(value, (list, tuple)) or any(k not in KINDS for k in value)
            or len(set(value)) != len(value)):
        raise ValueError("interaction_types must contain distinct wooden_door, pressure_plate, button or lever")
    return tuple(value)


def _sites(roads, buildings):
    """Avoid entrances, intersections, diagonal streets, obstacles and occupied lots."""
    occupied = [item["footprint_xz"] for item in buildings]
    blocked = {o["road_segment_id"] for o in roads.get("obstacles", ())}
    if "bridge" in roads:
        blocked.add(roads["bridge"]["road_segment_id"])
        occupied.append(roads["bridge"]["bbox_xz"])
    nodes = [n["world_pos"] for n in roads["nodes"]]
    for s in roads["segments"]:
        if (s["kind"] != "main" or s["axis"] not in ("x", "z") or s["width"] != 3
                or s["segment_id"] in blocked):
            continue
        a, b = s["centerline"]
        dx, dz = (1, 0) if s["axis"] == "x" else (0, 1)
        length = abs(b[0]-a[0]) + abs(b[2]-a[2])
        # Prefer the midpoint. If occupied, slide towards either end.
        distances = sorted(range(NODE_GAP, length-NODE_GAP+1), key=lambda i: abs(i*2-length))
        for i in distances:
            x, y, z = min(a[0],b[0])+i*dx, a[1], min(a[2],b[2])+i*dz
            center = [x,y,z]
            if any(math.dist(center, node) < NODE_GAP for node in nodes):
                continue
            # Keep the original safety envelope so the smaller gate keeps its site.
            rx, rz = 3 - dx, 3 - dz
            box = dict(min=[x-rx,z-rz], max=[x+rx,z+rz])
            if any(overlaps(box, lot) for lot in occupied):
                continue
            if any(t is not s and overlaps(box,t["bbox_xz"]) for t in roads["segments"]):
                continue
            yield s, center
            break


def _remote_site(rng, segment, center, buildings, roads, reserved, max_trigger_distance, minimum):
    """Sample the same safe roadside positions for both controls."""
    x, _, z = center
    axis = 0 if segment["axis"] == "x" else 2
    lo, hi = sorted(p[axis] for p in segment["centerline"])
    # Bound the candidate list by the actual segment before expanding the range.
    # Leave at least three blocks between the turn-off and either junction.
    options = []
    for sign, length in ((1, center[axis]-lo), (-1, hi-center[axis])):
        reach = min(max_trigger_distance, length-3)
        options.extend((d, sign, side) for d in range(minimum, reach+1) for side in (-1, 1))
    rng.shuffle(options)
    for d, sign, side in options:
        dx, dz = (sign, 0) if axis == 0 else (0, sign)
        ux, uz = side*dz, -side*dx
        turn = (x-d*dx, center[1], z-d*dz)
        if any(math.dist(turn, node["world_pos"]) < 3 for node in roads["nodes"]):
            continue
        # Both circuits need u=3 for the feedback loop, even without a lever post.
        points = [(x-s*dx+u*ux, z-s*dz+u*uz) for s in (max(d, LATCH_CLEARANCE)+1, 0) for u in (0, 3)]
        box = dict(min=list(map(min, zip(*points))), max=list(map(max, zip(*points))))
        if any(overlaps(box, b["footprint_xz"]) for b in buildings):
            continue
        if any(s is not segment and overlaps(box, s["bbox_xz"]) for s in roads["segments"]):
            continue
        # Separate neighboring circuits by at least one solid block to prevent cross-talk.
        if any(overlaps(box, other, gap=1) for other in reserved):
            continue
        reserved.append(box)
        return d, TRIGGER_OFFSET, (dx, dz), (ux, uz)
    return None


def _add_remote(gate, site):
    """A feedback repeater holds the first pulse. Two inverters power the door's floor."""
    d, r, (dx, dz), (ux, uz) = site
    x, y, z = gate["center"]

    def put(s, u, h, state):
        pos = [x+s*dx+u*ux, y+h, z+s*dz+u*uz]
        gate["blocks"].append(pos)
        gate["block_states"].append("minecraft:" + state)
        return pos

    toward_road = CARDINAL[-ux, -uz]
    gate["trigger_direction"] = [dx, dz]
    if gate["kind"] == "lever":
        put(-d, r+1, 0, "stone_bricks")
        put(-d, r+1, 1, "yellow_terracotta")
        put(-d, r, 0, "observer[facing=up,powered=false]")
        trigger = put(-d, r, 1, f"lever[face=wall,facing={toward_road},powered=false]")
    else:
        trigger = put(-d, r, 0, "stone_pressure_plate[powered=false]")
        gate["plates"].append(trigger)
    gate["trigger"] = trigger

    # At feet_y - 2 the source strongly powers through its solid floor block.
    # In Java a repeater's facing property points to its INPUT.
    # Keep the loop behind the inverter even when the control is very close.
    latch = max(d, LATCH_CLEARANCE)
    wires = {(-latch, u) for u in (1, 2, 3)}
    wires.update({(-latch-1, 1), (-latch-1, 3)})
    wires.update((s, 1) for s in range(-latch+1, -3))
    wires.update((s, r) for s in range(-latch+1, -d+1))
    feedback = (-latch-1, 2)
    # Keep spare signal strength after the two dust cells at the latch output.
    # A repeater in the final position can drive the inverter block directly.
    boosters = {(s, 1) for s in range(-latch+REPEATER_SPACING, -3, REPEATER_SPACING)}
    if d < latch:
        # Isolate the output from the adjacent input wire.
        boosters.add((-4, 1))
    wires.difference_update(boosters)
    for s, u in sorted(wires):
        props = dict.fromkeys(CARDINAL.values(), "none")
        for ds, du in CARDINAL:
            neighbor = s+ds, u+du
            if (neighbor in wires or (neighbor == feedback and not ds)
                    or (neighbor in boosters and not du)):
                props[CARDINAL[ds*dx+du*ux, ds*dz+du*uz]] = "side"
        if list(props.values()).count("side") == 1:
            for (a, b), direction in CARDINAL.items():
                if props[direction] == "side":
                    props[CARDINAL[-a, -b]] = "side"
                    break
        put(s, u, -2, format_block_state("redstone_wire", dict(props, power=0)))
    put(*feedback, -2, f"repeater[delay=1,facing={CARDINAL[ux, uz]},locked=false,powered=false]")
    for pos in sorted(boosters):
        put(*pos, -2, f"repeater[delay=1,facing={CARDINAL[-dx, -dz]},locked=false,powered=false]")
    # The first torch is normally lit. Its repeater holds the last torch off
    # until activation. The last torch strongly powers the solid block above.
    put(-3, 1, -2, "stone_bricks")
    put(-3, 0, -2, f"redstone_wall_torch[facing={toward_road},lit=true]")
    put(-2, 0, -2, f"repeater[delay=1,facing={CARDINAL[-dx, -dz]},locked=false,powered=true]")
    put(-1, 0, -2, "stone_bricks")
    put(0, 0, -2, f"redstone_wall_torch[facing={CARDINAL[dx, dz]},lit=false]")


def _gate(index, segment, center, kind, side, site=None):
    x,y,z = center
    axis = segment["axis"]
    # Forward is +X or +Z. Positive transverse offsets point to the left.
    dx, dz = (1,0) if axis == "x" else (0,1)
    front, back = ("east","west") if dx else ("south","north")
    blocks, states, buttons, plates = [], [], [], []

    def put(left, height, forward, state):
        pos = [x + left*dz + forward*dx, y+height, z - left*dx + forward*dz]
        blocks.append(pos)
        states.append("minecraft:" + state)
        return pos

    # Two 2-block pillars and a slab lintel span just the three paved lanes.
    for sign in (-1, 1):
        put(sign, 0, 0, "stone_bricks")
        put(sign, 1, 0, "yellow_terracotta" if kind == "button" else "stone_bricks")
    for i in (-1, 0, 1):
        put(i, 2, 0, "spruce_slab[type=bottom,waterlogged=false]")

    door = "oak_door" if kind == "wooden_door" else "iron_door"
    for h, half in enumerate(("lower","upper")):
        put(0, h, 0, f"{door}[facing={front},half={half},hinge=left,open=false,powered=false]")
    if kind == "button":
        for direction, facing in ((1, back), (-1, front)):
            # The same relative side from either direction requires opposite supports.
            offset = direction if side == "left" else -direction
            buttons.append(put(offset, 1, -direction,
                               f"stone_button[face=wall,facing={facing},powered=false]"))
    gate = dict(interaction_id=f"gate_{index:03d}", road_segment_id=segment["segment_id"],
                kind=kind, center=center, axis=axis, button_side=side,
                buttons=buttons, plates=plates, blocks=blocks, block_states=states)
    if kind in REMOTE:
        _add_remote(gate, site)
    return gate


def plan_interactions(seed, types, side, buildings, roads,
                      max_trigger_distance=DEFAULT_MAX_TRIGGER_DISTANCE, *, minimum=MIN_TRIGGER_DISTANCE,
                      crossings=()):
    if not types:
        return []
    if side not in SIDES:
        raise ValueError("invalid button_side")
    if type(minimum) is not int or minimum < MIN_TRIGGER_DISTANCE:
        raise ValueError(f"min_trigger_distance must be an integer of at least {MIN_TRIGGER_DISTANCE}")
    if not set(REMOTE).isdisjoint(types) and (type(max_trigger_distance) is not int or max_trigger_distance < minimum):
        raise ValueError(f"max_trigger_distance must be an integer of at least {minimum}")
    rng = random.Random(f"road-gates:{seed}")
    sites = list(_sites(roads, buildings))
    rng.shuffle(sites)
    locations = [o["center"] for o in roads.get("obstacles", ())]
    remote = [k for k in types if k in REMOTE]
    reserved = []
    groups = list(dict.fromkeys("remote" if k in REMOTE else k for k in types))
    count = max(3*len(groups), sum(b["worldgen_tier"] != "prop" for b in buildings)//4)
    result = []
    if crossings:
        from .dynamic_sites import SPACING as crossing_spacing
        blocked = {item["road_segment_id"] for item in crossings}
        def too_close(point):
            return any(math.dist(point, item["center"]) < crossing_spacing for item in crossings)
    for segment, center in sites:
        if crossings and (segment["segment_id"] in blocked or too_close(center)):
            continue
        if any(math.dist(center, pos) < SPACING for pos in locations):
            continue
        kind = groups[len(result) % len(groups)]
        site = None
        if kind == "remote":
            # Keep geometry independent of whether one or both controls are enabled.
            key = f"{seed}:{segment['segment_id']}"
            kind = random.Random(f"remote-trigger:{key}").choice(remote)
            site = _remote_site(random.Random(f"remote-site:{key}"), segment, center,
                                buildings, roads, reserved, max_trigger_distance, minimum)
            if site is None:
                continue
        resolved = (rng.choice(("left","right")) if side=="random" else side) if kind=="button" else None
        gate = _gate(len(result)+1, segment, center, kind, resolved, site)
        if crossings and gate.get("trigger") and too_close(gate["trigger"]):
            if site is not None:
                reserved.pop()
            continue
        result.append(gate)
        locations.append(center)
        if len(result) == count:
            break
    if len(result) < len(groups):
        raise ValueError(f"Found {len(result)} safe gate sites for {len(groups)} groups. Try another seed or a larger map.")
    return result


def place_interactions(canvas, interactions):
    ox, _, oz = canvas.origin
    for gate in interactions:
        for (x,y,z), state in zip(gate["blocks"], gate["block_states"], strict=True):
            expected = "minecraft:dirt" if y == canvas.surface_y - 1 else "minecraft:air"
            if canvas.palette[canvas.grid[x-ox,y,z-oz]] != expected:
                raise ValueError(f"{gate['interaction_id']}: cannot overwrite an existing block")
            canvas.grid[x-ox,y,z-oz] = canvas.index(state)
