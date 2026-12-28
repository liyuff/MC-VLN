"""Seeded obstacle templates on straight, three-block main roads."""

import math
import random

GAP_MODES = {
    "pit": ("road_pit",),
    "lava": ("lava_trench",),
    "gaps": ("road_pit", "lava_trench"),
}
MODES = ("none", "bypass", "jump", "mixed", *GAP_MODES)
_LEGACY_GAP_OFFSETS = {"road_pit": (0, 1), "lava_trench": (-1, 0, 1)}
MATERIAL = "minecraft:oak_planks"
DEFAULT_SPACING = 20
DEFAULT_NODE_GAP = 11
CLEARANCE = 7

# Columns are ordered bottom-up. Rows span the road from offset -1 to +1.
TEMPLATES = {
    "bypass": {
        "oak_post": (MATERIAL,) * 2,
        "scarecrow": ("minecraft:hay_block[axis=y]", "minecraft:carved_pumpkin[facing={front}]",
                      "minecraft:spruce_slab[type=bottom]"),
        "flower_bookshelf": ("minecraft:bookshelf", "minecraft:bookshelf", "minecraft:potted_poppy"),
        "anvil_stand": ("minecraft:smithing_table", "minecraft:anvil[facing={front}]"),
        "target_post": ("minecraft:oak_fence", "minecraft:target[power=0]"),
        "ice_pillar": ("minecraft:packed_ice", "minecraft:blue_ice", "minecraft:snow[layers=3]"),
    },
    "jump": {
        "oak_barrier": (MATERIAL,) * 3,
        "road_barrier": ("minecraft:red_concrete", "minecraft:white_concrete", "minecraft:red_concrete"),
        "hay_bales": ("minecraft:hay_block[axis=y]", "minecraft:hay_block[axis={axis}]",
                      "minecraft:hay_block[axis=y]"),
        "mossy_wall": ("minecraft:mossy_stone_bricks", "minecraft:cracked_stone_bricks",
                       "minecraft:mossy_stone_bricks"),
        "log_row": ("minecraft:spruce_log[axis={axis}]", "minecraft:spruce_log[axis={across}]",
                    "minecraft:spruce_log[axis={axis}]"),
        "brick_kiln": ("minecraft:bricks", "minecraft:furnace[facing={front},lit=false]", "minecraft:bricks"),
        # These entries carve the road via _gap_fields instead of placing a row above it.
        **dict.fromkeys(GAP_MODES["gaps"]),
    },
}


def validate_settings(mode, density, spacing, node_gap):
    if mode not in MODES:
        raise ValueError(f"invalid obstacle_mode: {mode!r}")
    if type(density) not in (float, int) or not 0 < density <= 1:
        raise ValueError("obstacle_density must be in (0, 1]; use mode none to disable obstacles")
    if type(spacing) is not int or spacing < 2 * CLEARANCE + 1:
        raise ValueError("obstacle_min_spacing must be an integer >= 15")
    if type(node_gap) is not int or node_gap < CLEARANCE + 2:
        raise ValueError("obstacle_min_anchor_distance must be an integer >= 9")


def _shape(center, axis, kind, height=2):
    x, y, z = center
    if kind == "bypass":
        return [[x, y + i, z] for i in range(height)]
    if kind == "jump":
        return [[x, y, z + i] if axis == "x" else [x + i, y, z] for i in (-1, 0, 1)]
    raise ValueError(f"invalid obstacle kind: {kind!r}")


def gap_offsets(ob):
    """Open road rows measured from the anchor along the positive world axis."""
    legacy = _LEGACY_GAP_OFFSETS.get(ob.get("template_id"), ())
    if not legacy or not ob.get("block_states"):
        return legacy
    # Count open columns, not the buried lining or the depth of the hole.
    # A single row spans exactly the three paved cells of the main road.
    openings = {(x, z) for (x, _, z), state in obstacle_blocks(ob)
                if state in ("minecraft:air", "minecraft:lava[level=0]")}
    return (0,) if len(openings) == 3 else legacy


def _gap_fields(center, axis, template_id, *, legacy=False):
    """Leave both grass verges untouched. Only older saves have stone rims."""
    x, y, z = center
    blocks, states = [], []
    rows = _LEGACY_GAP_OFFSETS[template_id] if legacy else (0,)

    def put(along, across, depth, name):
        dx, dz = (along, across) if axis == "x" else (across, along)
        blocks.append([x + dx, y - 1 - depth, z + dz])
        states.append("minecraft:" + name)

    if template_id == "road_pit":
        for t in rows:
            for side in (-1, 0, 1):
                for depth in range(4):
                    put(t, side, depth, "air")
                if y > 5:  # The default pit ends directly on the bedrock layer.
                    put(t, side, 4, "cobblestone")
            for side in (-2, 2):
                if legacy:
                    put(t, side, 0, "stone_bricks" if t else "cracked_stone_bricks")
                for depth in range(1, 4):
                    put(t, side, depth, "mossy_stone_bricks" if t == 0 and depth == 1 else "stone_bricks")
        for t in (rows[0] - 1, rows[-1] + 1):
            for side in (-1, 0, 1):
                for depth in range(1, 4):
                    put(t, side, depth, "mossy_stone_bricks" if depth == 2 and not side else "stone_bricks")
    else:
        for t in rows:
            for side in (-1, 0, 1):
                put(t, side, 0, "lava[level=0]")
                put(t, side, 1, "polished_blackstone_bricks")
            if legacy:
                for side in (-2, 2):
                    put(t, side, 0, "polished_blackstone_bricks" if t else "polished_blackstone")
    return dict(template_id=template_id, material=states[0].split("[", 1)[0],
                blocks=blocks, block_states=states)


def template_fields(center, axis, kind, template_id):
    """Resolve facing and log/bale axes once for both travel directions."""
    if (not isinstance(kind, str) or not isinstance(template_id, str)
            or template_id not in TEMPLATES.get(kind, {})):
        raise ValueError(f"invalid {kind!r} obstacle template: {template_id!r}")
    pattern = TEMPLATES[kind][template_id]
    if pattern is None:
        return _gap_fields(center, axis, template_id)
    across, front = ("z", "east") if axis == "x" else ("x", "south")
    states = [s.format(axis=axis, across=across, front=front) for s in pattern]
    return dict(template_id=template_id, material=states[0].split("[", 1)[0],
                blocks=_shape(center, axis, kind, len(states)), block_states=states)


def obstacle_blocks(ob):
    """Iterate positions and states, including single-material legacy maps."""
    states = ob["block_states"] if "block_states" in ob else [ob["material"]] * len(ob["blocks"])
    return zip(ob["blocks"], states, strict=True)


def _template_picker(seed, kind, safe_lava=False):
    """Draw the first suitable template from a seeded, shuffled cycle."""
    rng = random.Random(f"obstacle-templates:{seed}:{kind}")
    choices = [t for t in TEMPLATES[kind] if not (safe_lava and t == "lava_trench")]
    remaining = []

    def draw(allow_gaps):
        # Defer a gap at a protected verge instead of discarding it. Start a
        # new cycle only when nothing left can be placed at this site.
        if not remaining or (not allow_gaps and all(t in GAP_MODES["gaps"] for t in remaining)):
            rng.shuffle(choices)
            remaining[:] = choices
        index = 0 if allow_gaps else next(i for i, t in enumerate(remaining) if t not in GAP_MODES["gaps"])
        return remaining.pop(index)

    return draw


def _can_carve(center, reserved):
    x, _, z = center
    return not any(x0 - 2 <= x <= x1 + 2 and z0 - 2 <= z <= z1 + 2
                   for (x0, z0), (x1, z1) in reserved)


def _sites(roads, spacing, node_gap, reserved=()):
    nodes = [node["world_pos"] for node in roads["nodes"]]
    mains = [s for s in roads["segments"] if s["kind"] == "main" and s["width"] == 3
             and s.get("axis") != "diag" and s.get("segment_id") != roads.get("bridge", {}).get("road_segment_id")]
    # Keep the outer ring available as an unobstructed alternative on larger grids.
    extent = max((max(abs(x), abs(z)) for s in mains for x, _, z in s["centerline"]), default=0)
    inner, outer = [], []
    for segment in mains:
        a, b = segment["centerline"]
        center = [(p + q) // 2 for p, q in zip(a, b)]
        # Leave one extra block for each endpoint's three-wide junction.
        if (math.dist(a, b) < 2 * (node_gap + 1)
                or any(math.dist(center, p) < node_gap for p in nodes)):
            continue
        x, _, z = center
        if not _can_carve(center, reserved):
            continue
        options = outer if max(abs(x), abs(z)) >= extent else inner
        options.append((segment, center))
    sites = []
    for group in (inner, outer):
        for segment, center in group:
            if all(math.dist(center, other) >= spacing for _, other in sites):
                sites.append((segment, center))
        if len(sites) >= 2:
            break
    return sites


def plan_obstacles(spec, roads, buildings=()):
    """Use a separate RNG so placement never changes building or road geometry."""
    mode = spec.obstacle_mode
    if mode == "none":
        return
    # Reserve the grass verges as well as the opening. Keep props and diagonals away.
    reserved = []
    if mode != "bypass":
        reserved = [(b["footprint_xz"]["min"], b["footprint_xz"]["max"]) for b in buildings]
        reserved.extend((p, p) for s in roads["segments"] for p in s.get("cells_xz", ()))
    # Keep regular obstacle positions and density independent of the template draw.
    sites = _sites(roads, spec.obstacle_min_spacing, spec.obstacle_min_anchor_distance,
                   reserved if mode in GAP_MODES else ())
    minimum = 2 if mode in ("mixed", "gaps") else 1
    if len(sites) < minimum:
        raise ValueError(f"{mode} needs {minimum} suitable main road(s), found {len(sites)}; "
                         "try a larger world or reduce obstacle spacing")
    count = max(minimum, math.ceil(len(sites) * spec.obstacle_density))
    rng = random.Random(f"obstacles:{spec.seed}")
    selected = sorted(rng.sample(range(len(sites)), count))
    pick = {kind: _template_picker(spec.seed, kind, spec.safe_lava) for kind in TEMPLATES}
    obstacles = []
    for i, index in enumerate(selected):
        segment, center = sites[index]
        axis = segment["axis"]
        if mode in GAP_MODES:
            choices = GAP_MODES[mode]
            kind, template = "jump", choices[i % len(choices)]
        else:
            kind = ("bypass", "jump")[i % 2] if mode == "mixed" else mode
            template = pick[kind](allow_gaps=kind == "jump" and _can_carve(center, reserved))
        obstacles.append(dict(obstacle_id=f"obs_{i + 1:03d}", road_segment_id=segment["segment_id"],
                              axis=axis, center=center, kind=kind,
                              **template_fields(center, axis, kind, template)))
    roads.update(obstacle_mode=mode, obstacles=obstacles,
                 obstacle_density=spec.obstacle_density,
                 obstacle_min_spacing=spec.obstacle_min_spacing,
                 obstacle_min_anchor_distance=spec.obstacle_min_anchor_distance)


def verify_obstacles(roads):
    """Return the validated obstacle records. Legacy road networks have none."""
    mode = roads.get("obstacle_mode", "none")
    records = roads.get("obstacles", [])
    spacing = roads.get("obstacle_min_spacing", DEFAULT_SPACING)
    gap = roads.get("obstacle_min_anchor_distance", DEFAULT_NODE_GAP)
    validate_settings(mode, roads.get("obstacle_density", 1), spacing, gap)
    if not isinstance(records, list) or bool(records) != (mode != "none"):
        raise ValueError("obstacle list and mode disagree")
    if not records:
        return []
    segments = {s["segment_id"]: s for s in roads["segments"]}
    ids, used, kinds, centers = set(), set(), set(), []
    for ob in records:
        if not isinstance(ob, dict):
            raise ValueError("invalid obstacle record")
        oid, sid = ob.get("obstacle_id"), ob.get("road_segment_id")
        if not isinstance(oid, str) or not oid or oid in ids or not isinstance(sid, str) or sid in used:
            raise ValueError("invalid or duplicate obstacle/road ID")
        segment = segments.get(sid)
        if (not segment or segment["kind"] != "main" or segment["width"] != 3
                or ob.get("axis") not in ("x", "z") or ob["axis"] != segment["axis"]):
            raise ValueError(f"{oid}: invalid obstacle road")
        a, b = segment["centerline"]
        across = 2 if ob["axis"] == "x" else 0
        if a[across] != b[across] or a[1] != b[1] or a[1] != roads["surface_y"] + 1:
            raise ValueError(f"{oid}: invalid obstacle road alignment or elevation")
        center = ob.get("center")
        if (center != [(p + q) // 2 for p, q in zip(a, b)] or not all(type(v) is int for v in center)
                or min(math.dist(center, a), math.dist(center, b)) < gap
                or any(math.dist(center, n["world_pos"]) < gap for n in roads["nodes"])
                or any(math.dist(center, p) < spacing for p in centers)):
            raise ValueError(f"{oid}: invalid obstacle center or clearance")
        kind = ob.get("kind")
        if "template_id" in ob or "block_states" in ob:
            expected = template_fields(center, ob["axis"], kind, ob.get("template_id"))
            # Accept the exact original two- or three-row shape on existing maps.
            if ob.get("template_id") in _LEGACY_GAP_OFFSETS and ob.get("blocks") != expected["blocks"]:
                expected = _gap_fields(center, ob["axis"], ob["template_id"], legacy=True)
        else:
            # Older maps have neither field and support only the two oak shapes.
            expected = dict(material=MATERIAL, blocks=_shape(center, ob["axis"], kind))
        if (any(ob.get(k) != v for k, v in expected.items())
                or any(type(v) is not int for pt in ob["blocks"] for v in pt)):
            raise ValueError(f"{oid}: invalid obstacle material or shape")
        ids.add(oid)
        used.add(sid)
        kinds.add(kind)
        centers.append(center)
    if mode in GAP_MODES:
        if kinds != {"jump"} or {o.get("template_id") for o in records} != set(GAP_MODES[mode]):
            raise ValueError("gap templates do not match the selected mode")
    elif kinds != ({"bypass", "jump"} if mode == "mixed" else {mode}):
        raise ValueError("obstacle types do not match the selected mode")
    return records
