"""A short, traversable stone bridge over an enclosed water channel."""
from random import Random

from grades import ends
from .geometry import overlaps


def bridge_sites(seed, roads, buildings):
    """Choose an unobstructed crossing. The landing starts before each ramp."""
    options = []
    rng = Random(f"bridge:{seed}")
    segments = roads["segments"]
    for s in segments:
        if s["kind"] != "main" or s["axis"] == "diag":
            continue
        a, b, n = ends(s)
        if n < 20:
            continue
        d = 0 if s["axis"] == "x" else 1
        for i in sorted(range(10, n-9), key=lambda k: abs(2*k-n)):
            pos = list(a)
            pos[d] = min(a[d], b[d]) + i
            radius = [6, 6]
            radius[d] = 4
            box = dict(min=[x-r for x, r in zip(pos, radius)], max=[x+r for x, r in zip(pos, radius)])
            if any(overlaps(box, bld["footprint_xz"]) for bld in buildings):
                continue
            if any(overlaps(box, other["bbox_xz"]) for other in segments if other is not s):
                continue
            options.append((rng.random(), dict(road_segment_id=s["segment_id"], axis=s["axis"],
                                               center=[pos[0], roads["surface_y"]+1, pos[1]], bbox_xz=box)))
            break
    if not options:
        raise ValueError("no free bridge crossing with level approaches, choose a larger map or another seed")
    return [site for _, site in sorted(options, key=lambda pair: -pair[0])]


def with_bridge(spec, buildings, roads, spawn):
    """Reserve one bridge, retaining all obstacle, gate and moving-site requirements."""
    from obstacles import plan_obstacles
    from grades import grade_plan
    from .geometry import layout_chunk_bounds
    from .dynamic_sites import plan_installations

    failure = None
    for site in bridge_sites(spec.seed, roads, buildings):
        planned = dict(roads, bridge=site)
        try:
            plan_obstacles(spec, planned, buildings)
            lo, hi = layout_chunk_bounds(buildings, planned, spec.border_margin)
            # Dynamic-site bounds are projected onto XZ by the planner.
            bounds = dict(min=[16*lo[0], 0, 16*lo[1]], max=[16*hi[0]+15, 255, 16*hi[1]+15])
            gates, dynamic = plan_installations(spec.seed, buildings, planned, spawn, bounds,
                                                spec.interaction_types, spec.button_side, spec.dynamic_types,
                                                spec.max_trigger_distance)
            if spec.terrain != "flat":
                grade_plan(planned, spawn, spec.terrain, gates, dynamic)
        except ValueError as exc:
            failure = exc
            continue
        return planned, gates, dynamic
    raise ValueError(f"no bridge site meets all requested constraints: {failure}") from failure


def changes(bridge, surface, road, ground):
    """Yield world position, original state after elevation, and bridge state."""
    x, _, z = bridge["center"]
    dx, dz = (1, 0) if bridge["axis"] == "x" else (0, 1)
    air, stone, water = "minecraft:air", "minecraft:stone_bricks", "minecraft:water[level=0]"
    for u in range(-4, 5):
        for v in range(-6, 7):
            i, k = x+dx*u+dz*v, z+dz*u+dx*v
            deck = abs(v) <= 1
            rail = abs(v) == 2
            if abs(u) <= 2:
                # Fill to the bank so the channel remains visible from the road.
                yield (i, surface-1, k), "minecraft:dirt", water
                yield (i, surface, k), "minecraft:dirt" if deck else ground, water
            elif rail or (abs(u) == 3 and not deck):
                yield (i, surface, k), ground, stone
            if deck:
                yield (i, surface+1, k), road, stone
            elif rail:
                yield (i, surface+1, k), air, stone
                cap = "minecraft:chiseled_stone_bricks" if abs(u) == 4 else "minecraft:stone_brick_slab[type=bottom,waterlogged=false]"
                yield (i, surface+2, k), air, cap
                if abs(u) == 4:
                    yield (i, surface+3, k), air, "minecraft:sea_lantern"
