"""Offline verification from the three published artifacts; no template library needed."""

import json
import re
from collections import Counter
from itertools import combinations
from pathlib import Path

import numpy as np

from catalog import EXPANSION_ID, validate_attributes
from grades import uses_legacy_grades
from utils.nbt import read_root
from frontage import DOOR_PATHS, checked_frontage, door_spur_cells, orient_spur
from obstacles import CLEARANCE, gap_offsets, obstacle_blocks, verify_obstacles
from trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE
from .anvil_exporter import DATA_VERSION, decode_region_blocks
from .ground import GRASS, SOIL, plan
from .diagonal import bounds as diagonal_bounds, diagonal_cells
from .geometry import approach, layout_chunk_bounds, overlaps, road_box
from .dynamic_sites import plan_installations
from dynamic_types import parse_dynamic
from .interactions import REMOTE, parse_types
from .layout import DISTRICT_SETBACK, INSTANCE_FIELDS, district_order, district_span
from .manifest_exporter import landmark_body_xz
from .sampler import district
from .rotator import FORBIDDEN
from .spec import DISTRICT_LAYOUTS, MIN_BORDER_MARGIN, THEMES, TOPOLOGIES, canonical_style


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _manifest(path):
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    keys = {"schema_version", "minecraft_version", "data_version", "seed", "library_jar_sha256",
            "topology", "theme", "spec", "world", "files", "buildings", "road_network"}
    if "interactions" in manifest:
        keys.add("interactions")
    if "dynamic_obstacles" in manifest:
        keys.add("dynamic_obstacles")
    require(manifest.keys() == keys and manifest["schema_version"] == 1 and
            manifest["minecraft_version"] == "1.16.5" and manifest["data_version"] == DATA_VERSION,
            "invalid manifest schema/version")
    require(re.fullmatch("[0-9a-f]{64}", manifest["library_jar_sha256"]), "invalid library JAR digest")
    require(manifest["files"] in ({"world_dir": name, "voxels_path": "voxels.npz"}
                                  for name in ("world", "save")), "invalid files")
    # Retired layouts and mixed-style worlds remain readable in existing datasets.
    require(manifest["topology"] in (*TOPOLOGIES, "plaza_hub", "crossroads")
            and manifest["theme"] in (*THEMES, "mixed_style"),
            "invalid theme/topology")
    spec, world = manifest["spec"], manifest["world"]
    if "interactions" in manifest:
        require(spec.get("interaction_mode", "on") == "on", "unexpected interaction gates")
        kinds = parse_types(spec["interaction_types"])
        require(kinds and list(kinds) == spec["interaction_types"], "invalid interaction types")
        require("button" in kinds or spec["button_side"] == "random", "unexpected button_side")
        # Older manifests sampled from five and must replay the same seeded plan.
        minimum = spec.get("min_trigger_distance", 5)
        maximum = spec.get("max_trigger_distance", DEFAULT_MAX_TRIGGER_DISTANCE)
        if "min_trigger_distance" in spec:
            require("max_trigger_distance" in spec and type(minimum) is int and minimum == MIN_TRIGGER_DISTANCE,
                    "invalid min_trigger_distance")
        require(("max_trigger_distance" in spec) == (not set(REMOTE).isdisjoint(kinds))
                and type(maximum) is int and maximum >= minimum, "invalid max_trigger_distance")
    else:
        require(not {"interaction_types", "button_side", "interaction_mode", "min_trigger_distance", "max_trigger_distance"}.intersection(spec),
                "missing interaction gates")
    if "ordinal_mode" in spec:
        require(spec["ordinal_mode"] in ("off", "on"), "invalid ordinal_mode")
    optional = {"ordinal_mode", "building_gap", "template_reuse", "interaction_mode", "interaction_types", "button_side",
                "min_trigger_distance", "max_trigger_distance"}
    if "block_layout" in spec:
        optional.add("block_layout")
        require(spec["block_layout"] in ("irregular", "ring") and manifest["topology"] == "plaza_grid"
                and spec["building_count"] >= 26, "invalid block_layout")
    for key, options in (("terrain", ("gentle", "rolling")), ("landmark_set", ("expanded",)),
                         ("bridge_mode", ("stream",)), ("junction_mode", ("y",))):
        if key in spec:
            optional.add(key)
            require(spec[key] in options, "invalid " + key)
    network = manifest["road_network"]
    require(("bridge" in network) == ("bridge_mode" in spec), "inconsistent bridge option")
    graded = uses_legacy_grades(spec, network)
    require(all(("grade_half_units" in s) == graded for s in network["segments"]), "missing or unexpected grades")
    if "landmark_set" not in spec:
        require(not any(b["template_id"].startswith("mcvln:local_landmarks/") for b in manifest["buildings"]),
                "expanded landmark in a classic map")
    if spec.get("ordinal_mode") == "on":
        optional.update(("ordinal_template", "ordinal_count"))
        require(isinstance(spec.get("ordinal_template"), str), "missing ordinal_template")
        n = spec.get("ordinal_count", 2)
        require(type(n) is int and 2 <= n <= spec["building_count"], "invalid ordinal_count")
    if "dynamic_obstacles" in manifest:
        optional.add("dynamic_types")
        types = parse_dynamic(spec["dynamic_types"])
        require(types and list(types) == spec["dynamic_types"], "invalid dynamic types")
    require(spec.keys() - optional == {"building_count", "quota", "style", "surface_y", "road_block",
                                       "border_margin", "safe_lava"}, "missing or unexpected spec fields")
    if "template_reuse" in spec:
        target = spec["template_reuse"]
        require(manifest["theme"] == "single_style" and type(target) in (int, float)
                and 0 <= target <= 1, "invalid template_reuse")
    bounds = world["bounds"]
    lo, hi, size = bounds["min"], bounds["max"], bounds["size"]
    require(len(size) == 3 and all(n > 0 and n % 16 == 0 for n in size)
            and len(lo) == 3 and lo[1] == 0 and size[1] <= 256 and all(n % 16 == 0 for n in lo)
            and hi == [a+b-1 for a, b in zip(lo, size)], "invalid world bounds")
    chunk_min = [lo[0] // 16, lo[2] // 16]
    chunk_max = [hi[0] // 16, hi[2] // 16]
    require(world["chunk_bounds"] == dict(min_chunk=chunk_min, max_chunk=chunk_max), "invalid chunk bounds")
    margin = spec["border_margin"]
    require(type(margin) is int and margin >= MIN_BORDER_MARGIN, "invalid border_margin")
    first, last = layout_chunk_bounds(manifest["buildings"], manifest["road_network"], margin)
    # Older saves may contain extra whole chunks. They must still cover the requested margin.
    require(all(a <= b <= c <= d for a, b, c, d in zip(chunk_min, first, last, chunk_max)),
            "world bounds do not cover the layout and border_margin")
    y = world["surface_y"]
    require(4 <= y <= 200 and world["feet_y"] == y+1 and spec["surface_y"] == y, "invalid surface_y")
    return manifest


def _installations(manifest):
    """Replay installation plans before their supporting terrain was raised."""
    world, spec = manifest["world"], manifest["spec"]
    if "interactions" in manifest or "dynamic_obstacles" in manifest:
        gates, dynamic = plan_installations(
            manifest["seed"], manifest["buildings"], manifest["road_network"], world["spawn_pos"],
            world["bounds"], parse_types(spec.get("interaction_types", ())), spec.get("button_side", "random"),
            parse_dynamic(spec.get("dynamic_types", ())), spec.get("max_trigger_distance", DEFAULT_MAX_TRIGGER_DISTANCE),
            minimum=spec.get("min_trigger_distance", 5))
        require(manifest.get("interactions", []) == gates, "invalid interaction gate plan")
        require(manifest.get("dynamic_obstacles", []) == dynamic, "invalid dynamic obstacle plan")


def _voxels(path, world, spec):
    lo, size = world["bounds"]["min"], world["bounds"]["size"]
    y = world["surface_y"]
    with np.load(path / "voxels.npz", allow_pickle=False) as vox:
        grid, palette, names = vox["grid"], vox["palette"], vox["block_names"]
        origin, surface = vox["origin"], vox["surface_y"]
        require(origin.dtype == np.int32 and origin.tolist() == lo and surface.dtype == np.int32
                and surface.shape == () and surface == y, "invalid NPZ origin/surface_y")
    require(grid.dtype == np.uint16 and grid.shape == tuple(size), "invalid NPZ grid")
    require(palette.dtype.kind == names.dtype.kind == "U" and palette.ndim == 1
            and 0 < len(palette) <= 65536 and palette[0] == "minecraft:air" and grid.max() < len(palette),
            "invalid NPZ palette/indices")
    ids = {s: i for i, s in enumerate(palette.tolist())}
    require(len(ids) == len(palette) and names.tolist() == [s.split("[", 1)[0] for s in palette],
            "invalid NPZ block_names or duplicate states")
    banned = FORBIDDEN | ({"minecraft:lava"} if spec["safe_lava"] else set())
    require(not banned.intersection(names.tolist()), "forbidden block in NPZ palette")
    return grid, ids


def _surface(world):
    if "natural_decor" not in world:
        return GRASS
    return SOIL[world["natural_decor"]["environment"]]


def _level(path, manifest, grid, road):
    world = manifest["world"]
    lo, hi = world["bounds"]["min"], world["bounds"]["max"]
    y = world["surface_y"]
    spawn = world["spawn_pos"]
    with (path / manifest["files"]["world_dir"] / "level.dat").open("rb") as stream:
        data = read_root(stream)["Data"]
    if any(gap_offsets(ob) for ob in manifest["road_network"].get("obstacles", ())):
        require(all(data["GameRules"].get(rule) == "false" for rule in ("fallDamage", "fireDamage", "doFireTick")),
                "invalid gap damage or fire rules")
    settings = data["WorldGenSettings"]
    generator = settings["dimensions"]["minecraft:overworld"]["generator"]
    layers = [(str(layer["block"]), int(layer["height"])) for layer in generator["settings"]["layers"]]
    require(data["DataVersion"] == DATA_VERSION and settings["seed"] == manifest["seed"]
            and generator["type"] == "minecraft:flat" and layers == [
                ("minecraft:bedrock", 1), ("minecraft:dirt", y-1), (_surface(world).split("[", 1)[0], 1)],
            "level.dat version/seed/superflat layers mismatch")
    ranges = [[0, 0], [1, y-1], [y, y]]
    require(world["superflat_layers"] == [dict(block=name if i < 2 else _surface(world), y_range=ranges[i])
                                          for i, (name, _) in enumerate(layers)], "manifest superflat layers mismatch")
    require(spawn == [data["Spawn"+d] for d in "XYZ"] and spawn[1] == y+1
            and all(a <= p <= b for a, p, b in zip(lo, spawn, hi)) and y+2 <= hi[1], "invalid spawn")
    sx, _, sz = spawn
    require(grid[sx-lo[0], y, sz-lo[2]] == road and not grid[sx-lo[0], y+1:y+3, sz-lo[2]].any(),
            "spawn needs a road and two air blocks")


def _roads(manifest, by_id, grid, road):
    spec, world = manifest["spec"], manifest["world"]
    y, spawn = world["surface_y"], world["spawn_pos"]
    lo, hi = world["bounds"]["min"], world["bounds"]["max"]
    roads = manifest["road_network"]
    from .forks import verify_forks
    verify_forks(roads, spec.get("junction_mode") == "y")
    require(spec["road_block"] == world["road_block"] == roads["road_block"] and roads["surface_y"] == y,
            "road material/elevation mismatch")
    nodes = {n["node_id"]: n["world_pos"] for n in roads["nodes"]}
    segments = {s["segment_id"]: s for s in roads["segments"]}
    require(len(nodes) == len(roads["nodes"]) and len(segments) == len(roads["segments"]), "duplicate road ID")
    require(spawn in nodes.values() and roads["main_width"] == 3 and roads["spur_width"] == 2,
            "invalid spawn node or road widths")
    obstacles = verify_obstacles(roads)
    expected = {tuple(p) for ob in obstacles for p in ob["blocks"]}
    gaps = {ob["road_segment_id"]: gap_offsets(ob) for ob in obstacles if gap_offsets(ob)}
    expected.update(tuple(p) for gate in manifest.get("interactions", ()) for p in gate["blocks"])
    diagonal = roads.get("geometry", "orthogonal") == "diagonal"
    require(diagonal == any(s["axis"] == "diag" for s in segments.values()), "inconsistent road geometry")
    for sid, segment in segments.items():
        a, b = segment["centerline"]
        require(a == nodes[segment["from_node"]] and b == nodes[segment["to_node"]] and a[1] == b[1] == y+1,
                f"{sid}: invalid road nodes")
        if segment["axis"] == "diag":
            require(segment["kind"] == "main" and segment["width"] == 3 and not segment["target_building_id"]
                    and all(type(i) is int for i in a+b)
                    and all(lo[0] <= x <= hi[0] and lo[2] <= z <= hi[2] for x, _, z in (a, b)),
                    f"{sid}: invalid diagonal endpoints")
            cells = diagonal_cells(a[::2], b[::2])
            require(segment.get("cells_xz") == cells and segment["bbox_xz"] == diagonal_bounds(cells),
                    f"{sid}: invalid diagonal strip")
            for x, z in cells:
                require(lo[0] <= x <= hi[0] and lo[2] <= z <= hi[2]
                        and grid[x-lo[0], y, z-lo[2]] == road
                        and not grid[x-lo[0], y+1:y+3, z-lo[2]].any(),
                        f"{sid}: invalid diagonal paving or obstacle")
            continue
        require(segment["axis"] in ("x", "z") and segment["width"] in (1, 2, 3), f"{sid}: invalid road geometry")
        owner = segment["target_building_id"]
        if segment["kind"] == "main":
            require(segment["width"] == 3 and owner is None, f"{sid}: invalid main road")
        else:
            require(segment["kind"] == "spur" and owner in by_id and
                    segment["width"] == (1 if by_id[owner]["worldgen_tier"] == "prop" else 2),
                    f"{sid}: invalid spur")
        box = road_box((a[0], a[2]), (b[0], b[2]), segment["axis"], segment["width"])
        if owner and "approach_inset" in by_id[owner]:
            building = by_id[owner]
            box = orient_spur(box, segment["axis"], building["template_id"], building["rotation"])
        (x, z), (xx, zz) = box["min"], box["max"]
        require(box == segment["bbox_xz"] and lo[0] <= x <= xx <= hi[0] and lo[2] <= z <= zz <= hi[2],
                f"{sid}: invalid road bounds")
        if owner and "approach_inset" in by_id[owner] and by_id[owner]["template_id"] in DOOR_PATHS:
            cells = door_spur_cells(segment, by_id[owner]["footprint_xz"])
            require(segment.get("cells_xz") == cells, f"{sid}: invalid entrance strip")
            for px, pz in cells:
                require(grid[px-lo[0], y, pz-lo[2]] == road
                        and not grid[px-lo[0], y+1:y+3, pz-lo[2]].any(),
                        f"{sid}: invalid entrance paving or headroom")
            continue
        require("cells_xz" not in segment, f"{sid}: unexpected road cells")
        # Only the rows of a declared opening may be missing. _obstacle_voxels checks
        # their exact positions and block states, including the excavated air.
        paving = grid[x-lo[0]:xx-lo[0]+1, y, z-lo[2]:zz-lo[2]+1]
        require(np.count_nonzero(paving != road) == 3 * len(gaps.get(sid, ())), f"{sid}: road voxel mismatch")
        for dx, dy, dz in np.argwhere(grid[x-lo[0]:xx-lo[0]+1, y+1:y+3, z-lo[2]:zz-lo[2]+1]):
            require((x + dx, y + 1 + dy, z + dz) in expected, f"{sid}: unlisted obstacle on road")
    return segments


def _obstacle_voxels(manifest, grid, ids):
    ox, _, oz = manifest["world"]["bounds"]["min"]
    for gate in manifest.get("interactions", ()):
        for (x, y, z), state in zip(gate["blocks"], gate["block_states"], strict=True):
            require(grid[x-ox, y, z-oz] == ids.get(state),
                    f"{gate['interaction_id']}: gate voxel mismatch")
            if y == manifest["world"]["surface_y"] - 1:
                require(grid[x-ox, y-1, z-oz] == ids["minecraft:dirt"],
                        f"{gate['interaction_id']}: missing support under remote circuit")
        if "trigger" in gate:
            tx, _, tz = gate["trigger"]
            cx, feet, cz = gate["center"]
            dx, dz = gate["trigger_direction"]
            offset = (tx-cx)*dz - (tz-cz)*dx
            gap = (cx-tx)*dx + (cz-tz)*dz
            require(abs(offset) == 2 and manifest["spec"].get("min_trigger_distance", 5) <= gap
                    <= manifest["spec"]["max_trigger_distance"],
                    f"{gate['interaction_id']}: invalid roadside trigger position")
            side = 1 if offset > 0 else -1
            require(grid[tx-ox, feet-1, tz-oz] == ids[_surface(manifest["world"])],
                    f"{gate['interaction_id']}: missing trigger support")
            for i in range(1, abs(offset)+1):
                x, z = tx-i*side*dz, tz+i*side*dx
                require(not grid[x-ox, feet:feet+2, z-oz].any(),
                        f"{gate['interaction_id']}: blocked trigger approach")
    for ob in manifest["road_network"].get("obstacles", []):
        x, y, z = ob["center"]
        x, z = x - ox, z - oz
        dx, dz = (CLEARANCE, 1) if ob["axis"] == "x" else (1, CLEARANCE)
        region = grid[x-dx:x+dx+1, y:y+5, z-dz:z+dz+1]
        offsets = gap_offsets(ob)
        if offsets == (0,):
            sx, sz = (0, 2) if ob["axis"] == "x" else (2, 0)
            require(all(0 <= x + s*sx < grid.shape[0] and 0 <= z + s*sz < grid.shape[2]
                        and grid[x + s*sx, y-1, z + s*sz] == ids[_surface(manifest["world"])] for s in (-1, 1)),
                    f"{ob['obstacle_id']}: expected ground beside the gap")
        overhead = 0 if offsets else len(ob["blocks"])
        require(region.shape == (2 * dx + 1, 5, 2 * dz + 1)
                and np.count_nonzero(region) == overhead,
                f"{ob['obstacle_id']}: obstacle clearance mismatch")
        for (x, y, z), state in obstacle_blocks(ob):
            require(grid[x-ox, y, z-oz] == ids.get(state),
                    f"{ob['obstacle_id']}: obstacle voxel mismatch")
            if y == 1 and state == "minecraft:air":
                require(grid[x-ox, 0, z-oz] == ids.get("minecraft:bedrock"),
                        f"{ob['obstacle_id']}: missing pit floor")


def _buildings(manifest, by_id, segments):
    spec, world, buildings = manifest["spec"], manifest["world"], manifest["buildings"]
    lo, hi = world["bounds"]["min"], world["bounds"]["max"]
    y = world["surface_y"]
    require(len(by_id) == len(buildings) and
            sum(b["worldgen_tier"] != "prop" for b in buildings) == spec["building_count"], "building count/IDs")
    for key, count in spec["quota"].items():
        require(sum(key in b["keywords"] for b in buildings) >= count, f"unsatisfied quota: {key}")
    for bid, b in by_id.items():
        require(all(k in b for k in INSTANCE_FIELDS) and b["rotation"] in (0, 90, 180, 270)
                and type(b["palette_index"]) is int and b["palette_index"] >= 0, f"{bid}: invalid template fields")
        # Older maps did not record source styles or navigation overrides.
        if "source_style" in b:
            require(b["style"] == canonical_style(b["source_style"]), f"{bid}: inconsistent style")
            if manifest["theme"] == "single_style" and b["style"] is not None:
                require(b["style"] == spec["style"], f"{bid}: unexpected style in single_style map")
        if "navigation" in b or "visual" in b:
            validate_attributes(b, b.get("navigation"), b.get("visual"))
            ref = b["building_ref"]
            require(ref.startswith("the ") and ref[4:] == b["name_en"]
                    and b["ordinal_house"] is b["navigation"]["ordinary_house"],
                    f"{bid}: inconsistent reviewed navigation attributes")
        elif "ordinal_house" in b or "source_building_ref" in b:
            ref = b["building_ref"]
            require(isinstance(ref, str) and ref.startswith("the ") and ref[4:] == b["name_en"]
                    and b["ordinal_house"] is (ref.casefold() == "the house" and b["worldgen_tier"] != "prop"),
                    f"{bid}: inconsistent navigation name or house flag")
        low, high = b["bbox"]["min"], b["bbox"]["max"]
        box = b["footprint_xz"]
        require(low == b["origin"] and high == [a+s-1 for a, s in zip(low, b["size"])]
                and all(a <= c <= d <= e for a, c, d, e in zip(lo, low, high, hi))
                and box == dict(min=[low[0], low[2]], max=[high[0], high[2]])
                and low[1] == y+1-b["placement_ground_y"], f"{bid}: invalid building bounds")
        frontage = checked_frontage(b, segments)
        for s in segments.values():
            if s is frontage:
                continue  # _roads also verified the paving and two blocks of headroom.
            if overlaps(box, s["bbox_xz"]):
                require(s["axis"] == "diag" and not any(
                    low[0] <= x <= high[0] and low[2] <= z <= high[2] for x, z in s["cells_xz"]
                ), f"{bid}: road crosses footprint")
        # Older maps have a real segment record for each prop. Check those as before.
        if b["worldgen_tier"] == "prop" and b["entrances"] == []:
            require(b["primary_entrance_id"] is None
                    and not any(s["target_building_id"] == bid for s in segments.values()),
                    f"{bid}: prop has a dangling entrance or road")
            continue
        entries = [e for e in b["entrances"] if e["is_primary"]]
        require(len(entries) == 1 and entries[0]["entrance_id"] == b["primary_entrance_id"], f"{bid}: primary ID")
        e = entries[0]
        for entry in b["entrances"]:
            points = [entry["world_pos"], *entry["door_world_positions"], *entry["connector_world_positions"]]
            require(all(len(p) == 3 and all(a <= v <= z for a, v, z in zip(low, p, high)) for p in points),
                    f"{bid}: entrance anchor outside building")
        ref = (e["connector_world_positions"] or [e["world_pos"]])[0]
        pos = frontage["centerline"][1] if frontage else approach(box, ref, e["outdoor_facing"], y+1)
        require(pos is not None and pos == e["approach_world_pos"], f"{bid}: invalid entrance approach")
        s = segments[e["connected_road_segment_id"]]
        require(s["kind"] == "spur" and s["target_building_id"] == bid and s["centerline"][1] == pos,
                f"{bid}: disconnected entrance")
        jx, _, jz = s["centerline"][0]
        dx, dz = jx-pos[0], jz-pos[2]
        direction = {"north": dz < 0 and dx == 0, "east": dx > 0 and dz == 0,
                     "south": dz > 0 and dx == 0, "west": dx < 0 and dz == 0}
        require(direction.get(e["outdoor_facing"]), f"{bid}: spur faces away from entrance")
    row = [b for b in buildings if b.get("ordinal_member")]
    if spec.get("ordinal_mode") == "on":
        target = spec["ordinal_template"]
        require(len(row) >= 2 and len(row) == spec.get("ordinal_count", len(row)),
                "wrong ordinal row size")
        name = row[0]["building_ref"].casefold()
        require(all(b.get("navigation") and not b["navigation"]["ordinary_house"]
                    and b["building_ref"].casefold() != "the house"
                    and (b["building_ref"].casefold() != name or b["template_id"] == target)
                    for b in buildings), "ordinary house or conflicting ordinal name")
        require(all(b["template_id"] == target and b["navigation"]["can_be_ordinal"]
                    and b["building_ref"].casefold() == name for b in row), "invalid ordinal target")
        require(len({(b["palette_index"], b["rotation"]) for b in row}) == 1,
                "inconsistent ordinal appearance")
        spurs = [segments[next(e["connected_road_segment_id"] for e in b["entrances"] if e["is_primary"])]
                 for b in row]
        require(len({(s["axis"], s["centerline"][0][0 if s["axis"] == "x" else 2])
                     for s in spurs}) == 1, "ordinal row is not on one street")
    else:
        require(not row, "ordinal row without ordinal_mode")
    # Early maps lack labels. The first labeled maps always put rural lots in the west.
    if "district_layout" in world or any("district" in b for b in buildings):
        mode = world.get("district_layout", "rural_west")
        require(mode in DISTRICT_LAYOUTS, "invalid district layout")
        axis, first = district_order(mode)
        low, high = [], []
        for b in buildings:
            require(b.get("district") == district(b), f"{b['instance_id']}: incorrect district")
            start, end = district_span(b["footprint_xz"], axis)
            if b["district"] == first:
                low.append(end)
            else:
                high.append(start)
        if low and high:
            require(max(low) + 2 * DISTRICT_SETBACK <= min(high), "district layout or clearance mismatch")
        else:
            require("district_layout" not in world, "unexpected layout on a single-district map")
    building_gap = spec.get("building_gap", 4)  # Original manifests predate the field.
    require(type(building_gap) is int and building_gap >= 4, "invalid building_gap")
    for a, b in combinations(buildings, 2):
        gap = 2 if "prop" in (a["worldgen_tier"], b["worldgen_tier"]) else building_gap
        require(not overlaps(a["footprint_xz"], b["footprint_xz"], gap),
                f"footprint spacing: {a['instance_id']} and {b['instance_id']}")


def _outdoor_space(manifest, grid, ids):
    """Side entrances may connect across open ground outside the road rectangles."""
    world = manifest["world"]
    ox, _, oz = world["bounds"]["min"]
    y = world["surface_y"]
    ground, road = ids[_surface(world)], ids[world["road_block"]]

    def exceptions(volume):
        surface = volume[:, y, :]
        return (np.count_nonzero((surface != ground) & (surface != road))
                + np.count_nonzero(volume[:, y+1:y+3, :]))

    # The only permitted road inside a footprint is an unobstructed entrance.
    # _roads and _obstacle_voxels have already matched every declared block.
    unexplained = exceptions(grid)
    if "natural_decor" in world:
        decor = world["natural_decor"]
        cells, expected = plan(manifest["seed"], world["bounds"]["min"], manifest["buildings"],
                               manifest["road_network"], decor["environment"])
        require(decor == expected, "invalid natural decoration statistics")
        require(all(grid[x, y, z] == ground and grid[x, y+1, z] == ids.get(state)
                    for (x, z), state in cells.items()), "outdoor ground or natural decoration mismatch")
        unexplained -= len(cells)
    for building in manifest["buildings"]:
        box = building["footprint_xz"]
        (x, z), (xx, zz) = box["min"], box["max"]
        unexplained -= exceptions(grid[x-ox:xx-ox+1, :, z-oz:zz-oz+1])
    # Subtract only validated exceptions on the same three layers counted above.
    unexplained -= sum((by == y and ids[state] not in (ground, road)) or y < by <= y + 2
                       for ob in manifest["road_network"].get("obstacles", [])
                       for (_, by, _), state in obstacle_blocks(ob))
    unexplained -= sum(y < by <= y + 2 for gate in manifest.get("interactions", [])
                       for _, by, _ in gate["blocks"])
    require(unexplained == 0, "unexpected outdoor ground or unlisted obstacle outside roads")


def _regions(save, world, grid, ids):
    lo, size = world["bounds"]["min"], world["bounds"]["size"]
    chunk_min, chunk_max = world["chunk_bounds"]["min_chunk"], world["chunk_bounds"]["max_chunk"]
    expected = {(x, z) for x in range(chunk_min[0], chunk_max[0]+1)
                for z in range(chunk_min[1], chunk_max[1]+1)}
    for file in sorted((save / "region").glob("*.mca")):
        for (cx, cz), decoded in decode_region_blocks(file, ids, size[1]):
            require((cx, cz) in expected, f"unexpected chunk {(cx, cz)}")
            expected.remove((cx, cz))
            x, z = cx*16-lo[0], cz*16-lo[2]
            source = grid[x:x+16, :, z:z+16]
            if not np.array_equal(source, decoded):
                dx, dy, dz = np.argwhere(source != decoded)[0]
                raise ValueError(f"MCA/NPZ voxel mismatch at {(cx*16+dx, dy, cz*16+dz)}")
    if expected:
        raise ValueError(f"missing chunk {min(expected)}")


def verify_generated_map(map_dir):
    path = Path(map_dir)
    try:
        manifest = _manifest(path)
        spec, world = manifest["spec"], manifest["world"]
        grid, ids = _voxels(path, world, spec)
        road = ids[world["road_block"]]
        _level(path, manifest, grid, road)
        published = grid
        for building in manifest["buildings"]:
            if "landmark_body_xz" in building:
                require(building["template_id"].startswith(EXPANSION_ID) and
                        building["landmark_body_xz"] == landmark_body_xz(building, grid, world["bounds"]["min"]),
                        f"{building['instance_id']}: landmark body does not match placed blocks")
        if "terrain" in spec or "bridge_mode" in spec:
            from .terrain import verified_base
            manifest, grid = verified_base(manifest, grid, ids, _surface(world))
        _installations(manifest)
        from .dynamic_pack import verify_pack
        verify_pack(path / manifest["files"]["world_dir"], manifest.get("dynamic_obstacles", ()))
        by_id = {b["instance_id"]: b for b in manifest["buildings"]}
        segments = _roads(manifest, by_id, grid, road)
        _obstacle_voxels(manifest, grid, ids)
        _buildings(manifest, by_id, segments)
        _outdoor_space(manifest, grid, ids)
        _regions(path / manifest["files"]["world_dir"], world, published, ids)
    except (AttributeError, KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"invalid map field: {exc}") from exc
    result = dict(status="ok", seed=manifest["seed"], topology=manifest["topology"], theme=manifest["theme"],
                  building_count=spec["building_count"], prop_count=len(by_id)-spec["building_count"],
                  world_bounds=world["bounds"])
    result["building_styles"] = dict(Counter(b["style"] or "unclassified" for b in by_id.values()
                                            if b["worldgen_tier"] != "prop"))
    if manifest["road_network"].get("obstacles"):
        result.update(obstacle_mode=manifest["road_network"]["obstacle_mode"],
                      obstacle_count=len(manifest["road_network"]["obstacles"]))
    if "interactions" in manifest:
        result["interaction_counts"] = dict(Counter(g["kind"] for g in manifest["interactions"]))
    if "dynamic_obstacles" in manifest:
        result["dynamic_counts"] = dict(Counter(o["kind"] for o in manifest["dynamic_obstacles"]))
    if "natural_decor" in world:
        result["natural_decor"] = world["natural_decor"]
    return result
