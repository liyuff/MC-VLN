"""Seeded obstacle templates on straight, three-block main roads."""

import math
import random

MODES = ("none", "bypass", "jump", "mixed")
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


def template_fields(center, axis, kind, template_id):
    """Resolve facing and log/bale axes once for both travel directions."""
    if (not isinstance(kind, str) or not isinstance(template_id, str)
            or template_id not in TEMPLATES.get(kind, {})):
        raise ValueError(f"invalid {kind!r} obstacle template: {template_id!r}")
    across, front = ("z", "east") if axis == "x" else ("x", "south")
    states = [s.format(axis=axis, across=across, front=front) for s in TEMPLATES[kind][template_id]]
    return dict(template_id=template_id, material=states[0].split("[", 1)[0],
                blocks=_shape(center, axis, kind, len(states)), block_states=states)


def obstacle_blocks(ob):
    """Iterate positions and states, including single-material legacy maps."""
    states = ob["block_states"] if "block_states" in ob else [ob["material"]] * len(ob["blocks"])
    return zip(ob["blocks"], states, strict=True)


def _template_order(seed, kind):
    """Shuffle each full cycle independently of the site selection RNG."""
    rng = random.Random(f"obstacle-templates:{seed}:{kind}")
    choices = list(TEMPLATES[kind])
    while True:
        rng.shuffle(choices)
        yield from choices


def _sites(roads, spacing, node_gap):
    nodes = [node["world_pos"] for node in roads["nodes"]]
    mains = [s for s in roads["segments"] if s["kind"] == "main" and s["width"] == 3
             and s.get("axis") != "diag"]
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


def plan_obstacles(spec, roads):
    """Use a separate RNG so placement never changes building or road geometry."""
    mode = spec.obstacle_mode
    if mode == "none":
        return
    sites = _sites(roads, spec.obstacle_min_spacing, spec.obstacle_min_anchor_distance)
    minimum = 2 if mode == "mixed" else 1
    if len(sites) < minimum:
        raise ValueError(f"{mode} needs {minimum} suitable main road(s), found {len(sites)}; "
                         "try a larger world or reduce obstacle spacing")
    count = max(minimum, math.ceil(len(sites) * spec.obstacle_density))
    rng = random.Random(f"obstacles:{spec.seed}")
    selected = sorted(rng.sample(range(len(sites)), count))
    orders = {kind: _template_order(spec.seed, kind) for kind in TEMPLATES}
    obstacles = []
    for i, index in enumerate(selected):
        segment, center = sites[index]
        axis = segment["axis"]
        kind = ("bypass", "jump")[i % 2] if mode == "mixed" else mode
        obstacles.append(dict(obstacle_id=f"obs_{i + 1:03d}", road_segment_id=segment["segment_id"],
                              axis=axis, center=center, kind=kind,
                              **template_fields(center, axis, kind, next(orders[kind]))))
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
    if kinds != ({"bypass", "jump"} if mode == "mixed" else {mode}):
        raise ValueError("obstacle types do not match the selected mode")
    return records
