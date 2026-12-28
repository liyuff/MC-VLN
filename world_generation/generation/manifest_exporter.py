import json

from catalog import EXPANSION_ID
from trigger_limits import MIN_TRIGGER_DISTANCE


def landmark_body_xz(building, grid, origin):
    """Bounds of the raised model in the placed, rotated and graded world.

    The street connector is air and paving is below the entrance's feet.
    Keeping the forecourt in footprint_xz is essential for doors and spacing.
    """
    x, y, z = building["bbox"]["min"]
    sx, sy, sz = building["size"]
    ox, oy, oz = origin
    floor = building["placement_ground_y"]
    region = grid[x-ox:x-ox+sx, y-oy+floor:y-oy+sy, z-oz:z-oz+sz]
    if floor < 0 or region.shape != (sx, sy-floor, sz):
        raise ValueError("landmark body out of bounds")
    a, b = region.any(axis=1).nonzero()  # Palette entry zero is air.
    if not len(a):
        raise ValueError("landmark has no body above its forecourt")
    return {"min": [x + int(a.min()), z + int(b.min())],
            "max": [x + int(a.max()), z + int(b.max())]}


def write_manifest(path, spec, digest, topology, theme, buildings, roads, spawn, canvas,
                   interactions=(), dynamic=()):
    lo = canvas.origin
    size = list(canvas.grid.shape)
    hi = [a + b - 1 for a, b in zip(lo, size)]
    chunks = {key: [p[0] // 16, p[2] // 16] for key, p in (("min_chunk", lo), ("max_chunk", hi))}
    y = spec.surface_y
    world = dict(surface_y=y, feet_y=y + 1, spawn_pos=spawn,
                 bounds=dict(min=lo, max=hi, size=size), chunk_bounds=chunks, road_block=spec.road_block,
                 superflat_layers=[dict(block="minecraft:bedrock", y_range=[0, 0]),
                                   dict(block="minecraft:dirt", y_range=[1, y-1]),
                                   dict(block=canvas.ground, y_range=[y, y])])
    if canvas.natural_decor is not None:
        world["natural_decor"] = canvas.natural_decor
    for building in buildings:
        if building["template_id"].startswith(EXPANSION_ID):
            building["landmark_body_xz"] = landmark_body_xz(building, canvas.grid, lo)
    if {b["district"] for b in buildings} == {"rural", "urban"}:
        world["district_layout"] = spec.district_layout
    fields = ("building_count", "building_gap", "quota", "style", "surface_y", "road_block", "border_margin", "safe_lava")
    manifest = dict(schema_version=1, minecraft_version="1.16.5", data_version=2586, seed=spec.seed,
                    library_jar_sha256=digest, topology=topology, theme=theme,
                    spec={k: getattr(spec, k) for k in fields}, world=world,
                    files=dict(world_dir="world", voxels_path="voxels.npz"),
                    buildings=buildings, road_network=roads)
    styles = {b["style"] for b in buildings if b["style"] is not None}
    if len(styles) > 1 or (spec.style and styles and spec.style not in styles):
        raise ValueError("all buildings and props must match the selected architectural style")
    manifest["spec"]["style"] = next(iter(styles), spec.style)
    manifest["spec"]["ordinal_mode"] = spec.ordinal_mode
    for name, default in (("block_layout", "regular"), ("landmark_set", "classic"),
                          ("terrain", "flat"), ("junction_mode", "standard"), ("bridge_mode", "off")):
        if getattr(spec, name) != default:
            manifest["spec"][name] = getattr(spec, name)
    if spec.ordinal_mode == "on":
        target = next(b for b in buildings if b.get("ordinal_member"))
        manifest["spec"]["ordinal_template"] = target["template_id"]
        if spec.ordinal_count is not None:
            manifest["spec"]["ordinal_count"] = spec.ordinal_count
    if spec.template_reuse is not None:
        manifest["spec"]["template_reuse"] = spec.template_reuse
    if dynamic:
        manifest["spec"]["dynamic_types"] = list(spec.dynamic_types)
        manifest["dynamic_obstacles"] = dynamic
    if interactions:
        manifest["spec"].update(interaction_mode="on", interaction_types=list(spec.interaction_types),
                                button_side=spec.button_side)
        if any("trigger" in gate for gate in interactions):
            manifest["spec"]["min_trigger_distance"] = MIN_TRIGGER_DISTANCE
            manifest["spec"]["max_trigger_distance"] = spec.max_trigger_distance
        manifest["interactions"] = interactions
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest
