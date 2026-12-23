"""Audited entrance paving in template-local coordinates.

Only the owning spur may enter the lot. This module is also used by navigation
on archived manifests, without importing the generator or the NBT library.
"""

from typing import NamedTuple


class Frontage(NamedTuple):
    size: tuple[int, int, int]  # unrotated size, not the world bounding box
    depth: int                 # rows of original three-wide paving
    ground: int = 1            # local feet height
    door: bool = False         # real door immediately behind the last paved block
    anchor_x: int | None = None
    side_paths: tuple[int, ...] = ()  # centres of short, unconnected townhouse paths

    @property
    def x(self):
        return self.size[0] // 2 if self.anchor_x is None else self.anchor_x


GRANARY = "mcvln:agriculture/granary/savanna_triple_granary"
STONE_MILL = "mcvln:agriculture/mill/plains_stone_mill"
CHIMNEY = "mcvln:industrial/chimney/plains_brick_chimney"

# Local +Z is the street side. Keep this list explicit: other templates use
# the same blocks for floors, courtyards, bridges and decorative footpaths.
FRONTAGES = {
    "mcvln:agriculture/granary/plains_twin_granary": Frontage((21, 15, 15), 6),
    GRANARY: Frontage((21, 17, 21), 6),
    STONE_MILL: Frontage((15, 14, 15), 2, door=True),
    "mcvln:agriculture/mill/taiga_tower_mill": Frontage((19, 16, 17), 2, door=True),
    "mcvln:agriculture/watermill/plains_timber_watermill": Frontage((19, 15, 15), 2, ground=2, door=True),
    "mcvln:agriculture/watermill/taiga_tower_watermill": Frontage((19, 17, 19), 2, ground=2, door=True),
    "mcvln:chinese/gate_tower/plains_single_gate_tower": Frontage((17, 19, 15), 3),
    "mcvln:chinese/gate_tower/savanna_double_gate_tower": Frontage((23, 19, 17), 4),
    "mcvln:commercial/bakery/plains_brick_oven_bakery": Frontage((15, 11, 15), 5),
    "mcvln:commercial/bakery/taiga_twin_chimney_bakery": Frontage((19, 15, 17), 5),
    "mcvln:commercial/cafe/plains_rooftop_cafe": Frontage((15, 9, 15), 5),
    "mcvln:commercial/cafe/taiga_green_roofed_cafe": Frontage((17, 12, 17), 5),
    "mcvln:education/dormitory/desert_stepped_dormitory": Frontage((25, 21, 19), 5),
    "mcvln:education/dormitory/plains_gabled_dormitory": Frontage((21, 16, 15), 5),
    "mcvln:education/kindergarten/plains_battlement_kindergarten": Frontage((17, 10, 15), 5),
    "mcvln:education/kindergarten/savanna_twin_turret_kindergarten": Frontage((19, 11, 17), 5),
    "mcvln:entertainment/amusement_park/plains_striped_carousel_amusement_park": Frontage((17, 14, 19), 2),
    "mcvln:entertainment/amusement_park/savanna_golden_carousel_amusement_park": Frontage((21, 16, 21), 2),
    CHIMNEY: Frontage((13, 23, 15), 3),
    "mcvln:industrial/chimney/snowy_striped_double_chimney": Frontage((17, 27, 15), 6),
    "mcvln:industrial/power_plant/plains_single_tower_power_plant": Frontage((23, 18, 23), 6),
    "mcvln:industrial/power_plant/taiga_twin_tower_power_plant": Frontage((25, 15, 21), 6),
    "mcvln:industrial/warehouse/desert_gabled_warehouse": Frontage((21, 14, 19), 4),
    "mcvln:industrial/warehouse/plains_arched_warehouse": Frontage((19, 14, 17), 4),
    "mcvln:landmark/ferris_wheel/plains_eight_cabin_ferris_wheel": Frontage((13, 21, 21), 6),
    "mcvln:landmark/ferris_wheel/savanna_twelve_cabin_ferris_wheel": Frontage((15, 25, 25), 6),
    "mcvln:public/police_station/plains_blue_roofed_police_station": Frontage((19, 12, 17), 6),
    "mcvln:public/police_station/snowy_radio_tower_police_station": Frontage((21, 16, 19), 6),
    "mcvln:residential/apartment/plains_brick_apartment": Frontage((17, 15, 15), 3),
    "mcvln:residential/apartment/snowy_stepped_apartment": Frontage((19, 20, 17), 3),
    "mcvln:residential/courtyard_house/plains_single_storey_courtyard_house": Frontage((21, 9, 23), 2),
    "mcvln:residential/courtyard_house/taiga_double_storey_courtyard_house": Frontage((25, 13, 25), 2),
    "mcvln:residential/high_rise/plains_glass_fronted_high_rise": Frontage((13, 31, 13), 3),
    "mcvln:residential/high_rise/snowy_stepped_high_rise": Frontage((15, 36, 15), 3),
    "mcvln:residential/townhouse/desert_triple_townhouse": Frontage((21, 12, 15), 4, side_paths=(3, 17)),
    "mcvln:residential/townhouse/plains_twin_townhouse": Frontage((18, 13, 13), 3, anchor_x=4, side_paths=(13,)),
    "mcvln:residential/villa/plains_terraced_villa": Frontage((17, 9, 15), 4),
    "mcvln:residential/villa/taiga_double_gabled_villa": Frontage((19, 13, 17), 4),
}


_NORMAL = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
_PATH = "minecraft:grass_path"
_SANDSTONE = "minecraft:smooth_sandstone"


class DoorPath(NamedTuple):
    """An audited one-block walk, in the original NBT's coordinate system."""
    size: tuple[int, int, int]
    pos: tuple[int, int, int]  # lower half of the selected ground-floor door
    facing: str               # outward, independent of the hinge orientation
    material: str = _PATH
    extra: tuple[tuple[int, int], ...] = ()  # disconnected paths at ground level

    @property
    def depth(self):
        x, _, z = self.pos
        sx, _, sz = self.size
        return {"north": z, "east": sx-1-x, "south": sz-1-z, "west": x}[self.facing]

    @property
    def edge(self):
        x, y, z = self.pos
        dx, dz = _NORMAL[self.facing]
        return [x + dx*self.depth, y, z + dz*self.depth]


# These doors are narrower than the street spur. Project the door itself to
# the lot boundary: several vanilla connectors point at a fence or a gap.
_TANNERY = "minecraft:village/savanna/houses/savanna_tannery_1"
DOOR_PATHS = {
    "minecraft:village/plains/houses/plains_cartographer_1":
        DoorPath((10, 8, 7), (2, 1, 3), "west"),
    "minecraft:village/taiga/houses/taiga_cartographer_house_1":
        DoorPath((7, 10, 8), (3, 1, 2), "north"),
    "minecraft:village/plains/houses/plains_fletcher_house_1":
        DoorPath((9, 7, 11), (2, 1, 5), "west"),
    "minecraft:village/savanna/houses/savanna_fletcher_house_1":
        DoorPath((11, 7, 9), (3, 1, 5), "south", extra=((7, 6), (7, 7), (7, 8))),
    _TANNERY:
        DoorPath((8, 6, 9), (4, 1, 4), "east", extra=tuple((7, z) for z in (0, 1, 2, 5, 6, 7, 8))),
    "minecraft:village/plains/houses/plains_library_2":
        DoorPath((8, 10, 9), (2, 1, 3), "west", extra=((0, 5), (1, 5))),
    "minecraft:village/taiga/houses/taiga_library_1":
        DoorPath((11, 10, 8), (5, 1, 2), "north"),
    "minecraft:village/desert/houses/desert_tool_smith_1":
        DoorPath((9, 9, 9), (3, 3, 6), "west", _SANDSTONE),
    "minecraft:village/savanna/houses/savanna_weaponsmith_1":
        DoorPath((8, 6, 9), (4, 1, 4), "east"),
    "minecraft:village/taiga/houses/taiga_weaponsmith_1":
        DoorPath((7, 9, 7), (3, 1, 2), "north", extra=((1, 0), (1, 1), (2, 0), (4, 0), (5, 0), (5, 1))),
    "minecraft:village/desert/houses/desert_fisher_1":
        DoorPath((8, 6, 11), (3, 1, 7), "west", _SANDSTONE),
    "minecraft:village/taiga/houses/taiga_fisher_cottage_1":
        DoorPath((10, 8, 12), (4, 2, 9), "south"),
    "minecraft:village/plains/houses/plains_shepherds_house_1":
        DoorPath((9, 6, 13), (2, 1, 6), "west"),
    "minecraft:village/plains/houses/plains_stable_1":
        DoorPath((9, 7, 16), (2, 1, 7), "west"),
}
# Only these six abandoned variants have the same reviewed path and door.
for _house in ("taiga_cartographer_house_1", "plains_fletcher_house_1", "taiga_library_1",
               "taiga_fisher_cottage_1", "plains_shepherds_house_1", "plains_stable_1"):
    _village = _house.split("_")[0]
    DOOR_PATHS[f"minecraft:village/{_village}/zombie/houses/{_house}"] = (
        DOOR_PATHS[f"minecraft:village/{_village}/houses/{_house}"])


# These single-door entrances have a street marker one block off the door
# axis. Retain the marker's depth and height, including raised thresholds.
CENTERED_DOORS = {
    "minecraft:village/desert/houses/desert_armorer_1",
    "minecraft:village/desert/houses/desert_butcher_shop_1",
    "minecraft:village/desert/houses/desert_library_1",
    "minecraft:village/desert/houses/desert_shepherd_house_1",
    "minecraft:village/desert/houses/desert_small_house_4",
    "minecraft:village/desert/houses/desert_small_house_8",
    "minecraft:village/desert/zombie/houses/desert_small_house_4",
    "minecraft:village/desert/zombie/houses/desert_small_house_8",
    "minecraft:village/plains/houses/plains_medium_house_1",
    "minecraft:village/plains/houses/plains_stable_2",
    "minecraft:village/plains/zombie/houses/plains_medium_house_1",
    "minecraft:village/savanna/houses/savanna_small_house_2",
    "minecraft:village/savanna/houses/savanna_small_house_4",
    "minecraft:village/savanna/houses/savanna_small_house_7",
    "minecraft:village/savanna/houses/savanna_tool_smith_1",
    "minecraft:village/savanna/zombie/houses/savanna_small_house_2",
    "minecraft:village/savanna/zombie/houses/savanna_small_house_4",
    "minecraft:village/savanna/zombie/houses/savanna_small_house_7",
    "minecraft:village/snowy/houses/snowy_medium_house_3",
    "minecraft:village/snowy/houses/snowy_shepherds_house_1",
    "minecraft:village/snowy/houses/snowy_small_house_5",
    "minecraft:village/snowy/zombie/houses/snowy_medium_house_3",
    "minecraft:village/snowy/zombie/houses/snowy_small_house_5",
    "minecraft:village/taiga/houses/taiga_butcher_shop_1",
    "minecraft:village/taiga/houses/taiga_medium_house_2",
    "minecraft:village/taiga/houses/taiga_medium_house_4",
    "minecraft:village/taiga/houses/taiga_tannery_1",
    "minecraft:village/taiga/zombie/houses/taiga_medium_house_2",
    "minecraft:village/taiga/zombie/houses/taiga_medium_house_4",
}


def inset(template_id):
    if template_id in DOOR_PATHS:
        return DOOR_PATHS[template_id].depth
    if template_id == GRANARY:
        return 4  # the last two rows lie under the granary wall
    if template_id == CHIMNEY:
        return 4  # the fourth row narrows to two cells beside the foundation
    return FRONTAGES[template_id].depth


def local_paving(template_id):
    """Exact block positions and expected states; never filter by material alone."""
    if template_id in DOOR_PATHS:
        path = DOOR_PATHS[template_id]
        x, y, z = path.pos
        dx, dz = _NORMAL[path.facing]
        for i in range(1, path.depth + 1):
            # The last cell in the tannery template is an explicit air block.
            gap = template_id == _TANNERY and i == path.depth
            yield (x+i*dx, y-1, z+i*dz), "minecraft:air" if gap else path.material
        for u, v in path.extra:
            yield (u, y-1, v), _PATH
        return
    spec = FRONTAGES[template_id]
    y, z = spec.ground - 1, spec.size[2] - 1
    strips = [(spec.x, spec.depth)] + [(side, 3) for side in spec.side_paths]
    for x, depth in strips:
        for row in range(depth):
            for u in range(x - 1, x + 2):
                marker = u == spec.x and (row == 0 or spec.door)
                yield (u, y, z - row), "minecraft:stone_bricks" if marker else "minecraft:stone"
    if template_id == CHIMNEY:
        # Stop at the stone-brick foundation; leave everything behind it intact.
        for u in (6, 7):
            yield (u, y, 11), "minecraft:stone"


def orient_spur(box, axis, template_id, rotation):
    """Keep the centreline fixed and put the second lane on the clear side."""
    # The mill has overhanging andesite at local x+1. The chimney's base
    # occupies local x-1. Normally the extra lane is on the positive world axis.
    reverse = ((template_id == STONE_MILL and rotation in (0, 90))
               or (template_id == CHIMNEY and rotation in (180, 270)))
    if reverse:
        across = 1 if axis == "x" else 0
        box = {key: list(point) for key, point in box.items()}
        for end in ("min", "max"):
            box[end][across] -= 1
    return box


def door_spur_cells(spur, footprint):
    """Two lanes outside the lot, only the centerline through the gate."""
    (x0, z0), (x1, z1) = spur["bbox_xz"]["min"], spur["bbox_xz"]["max"]
    (u, v), (s, t) = footprint["min"], footprint["max"]
    ex, _, ez = spur["centerline"][1]
    return [[x, z] for x in range(x0, x1+1) for z in range(z0, z1+1)
            if not (u <= x <= s and v <= z <= t) or
            (x == ex if spur["axis"] == "z" else z == ez)]


def frontage_approach(building):
    """Return the street marker, last walkable row, facing and outward normal."""
    tid, rotation = building["template_id"], building["rotation"]
    path = DOOR_PATHS.get(tid)
    spec = path or FRONTAGES.get(tid)
    if spec is None or rotation not in (0, 90, 180, 270):
        raise ValueError("unexpected template or rotation for paved entrance")
    sx, sy, sz = spec.size
    size = [sx, sy, sz] if rotation in (0, 180) else [sz, sy, sx]
    if path:
        u, ground, v = path.edge
        facing = path.facing
    else:
        u, ground, v = spec.x, spec.ground, sz - 1
        facing = "south"
    if building["size"] != size or building["placement_ground_y"] != ground:
        raise ValueError(f"{tid}: unexpected entrance dimensions")
    directions = tuple(_NORMAL)
    facing = directions[(directions.index(facing) + rotation // 90) % 4]
    dx, dz = _NORMAL[facing]
    for _ in range(rotation // 90):
        u, v = sz - 1 - v, u
        sx, sz = sz, sx
    x, y, z = building["origin"]
    edge = [x + u, y + ground, z + v]
    last = inset(tid) - 1
    end = [edge[0] - last * dx, edge[1], edge[2] - last * dz]
    return edge, end, facing, dx, dz


def checked_frontage(building, segments):
    """Validate the sole permitted crossing. Old maps have no inset marker."""
    if "approach_inset" not in building:
        return None
    edge, end, facing, dx, dz = frontage_approach(building)
    tid = building["template_id"]
    bx, _, bz = building["origin"]
    sx, _, sz = building["size"]
    if building["footprint_xz"] != {"min": [bx, bz], "max": [bx+sx-1, bz+sz-1]}:
        raise ValueError("invalid entrance footprint")
    entry, = building["entrances"]
    door = tid in DOOR_PATHS or FRONTAGES[tid].door
    pos = [end[0]-dx, end[1], end[2]-dz] if door else edge
    spur = segments.get(entry["connected_road_segment_id"])
    if (building["approach_inset"] != inset(tid) or not entry["is_primary"]
            or entry["entrance_id"] != building["primary_entrance_id"]
            or entry["outdoor_facing"] != facing or entry["world_pos"] != pos
            or (door and entry["door_world_positions"] != [pos])
            or entry["connector_world_positions"] != [edge] or entry["approach_world_pos"] != end
            or not spur or spur["kind"] != "spur" or spur["width"] != 2
            or spur["target_building_id"] != building["instance_id"]
            or spur["axis"] != ("x" if dx else "z") or spur["centerline"][1] != end):
        raise ValueError(f"{tid}: invalid entrance or spur")
    x, y, z = spur["centerline"][0]
    if (y != edge[1] or (x-edge[0])*dx + (z-edge[2])*dz <= 0
            or (x-edge[0])*dz != (z-edge[2])*dx):
        raise ValueError("spur must start outside the lot and face the entrance")
    box = {"min": [min(x, end[0]), min(z, end[2])],
           "max": [max(x, end[0])+abs(dz), max(z, end[2])+abs(dx)]}
    if spur["bbox_xz"] != orient_spur(box, spur["axis"], tid, building["rotation"]):
        raise ValueError("invalid entrance spur bounds")
    if tid in DOOR_PATHS and spur.get("cells_xz") != door_spur_cells(spur, building["footprint_xz"]):
        raise ValueError("invalid narrow entrance paving")
    return spur
