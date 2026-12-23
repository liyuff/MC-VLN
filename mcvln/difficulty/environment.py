"""Environment presets and measurements on the actual walkable street graph."""

from collections import Counter

from ..instruction.events import _position, _xz, build_scene_context


# Keep the same minimum separation between building footprints at every level.
_BUILDING_GAP = 4

# Building count and target repeated template fraction.
_PROFILES = {
    "easy": (36, 0.0),
    "medium": (50, 0.15),
    "hard": (60, 0.30),
}


def environment_options(level):
    count, reuse = _PROFILES[level]
    return dict(building_count=count, building_gap=_BUILDING_GAP, template_reuse=reuse)


def environment_limits(level):
    """A four-way junction leaves at least three exits after excluding the approach."""
    return {
        "easy": dict(max_complex_junction_fraction=0.5),
        "medium": dict(min_junctions=1),
        "hard": dict(min_complex_junctions=1),
    }[level]


def _junctions(scene):
    # Aliases can share one point. Decorative connections are already filtered
    # out in build_scene_context, including those belonging to old maps.
    return {_position(scene.nodes[k]): len(directions)
            for k, directions in scene.exits.items() if len(directions) >= 3}


def _counts(degrees):
    degrees = list(degrees)
    total = len(degrees)
    complex_count = sum(d >= 4 for d in degrees)
    return dict(junctions=total, complex_junctions=complex_count,
                complex_junction_fraction=round(complex_count / total, 6) if total else 0.0,
                max_outgoing_choices=max(degrees, default=1) - 1)


def route_environment(scene, route, level):
    """Filter on distinct junctions encountered strictly inside the outbound path."""
    degrees = _junctions(scene)
    path = route["path_world"]
    end = route.get("turnaround_index", len(path) - 1)
    passed = {_xz(p) for p in path[1:end]}
    stats = _counts(degrees[k] for k in passed if k in degrees)
    limits = environment_limits(level)
    reason = None
    if stats["junctions"] < limits.get("min_junctions", 0):
        reason = "too_few_junctions"
    elif stats["complex_junctions"] < limits.get("min_complex_junctions", 0):
        reason = "too_few_complex_junctions"
    elif stats["complex_junction_fraction"] > limits.get("max_complex_junction_fraction", 1):
        reason = "too_many_complex_junctions"
    return stats, reason


def environment_stats(manifest, *, scene=None):
    """Measure density on the chunk-aligned playable world, excluding decorations."""
    if scene is None:
        scene = build_scene_context(manifest)
    buildings = [b for b in scene.buildings.values() if b.get("worldgen_tier") != "prop"]
    total = len(buildings)
    templates = Counter(b["template_id"] for b in buildings)
    names = Counter(" ".join(b["building_ref"].casefold().split()).removeprefix("the ")
                    for b in buildings)
    width, _, depth = manifest["world"]["bounds"]["size"]
    duplicates = total - len(templates)
    return dict(building_count=total, building_gap=manifest["spec"].get("building_gap", 4),
                area_blocks=width * depth,
                buildings_per_10000_blocks=round(10000 * total / (width * depth), 3),
                template_reuse_target=manifest["spec"].get("template_reuse"),
                distinct_templates=len(templates), repeated_templates=duplicates,
                template_reuse_actual=round(duplicates / total, 6) if total else 0.0,
                distinct_names=len(names), repeated_names=total - len(names),
                buildings_with_shared_name=sum(v for v in names.values() if v > 1),
                **_counts(_junctions(scene).values()))
