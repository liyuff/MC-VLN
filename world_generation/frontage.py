"""Audited entrance paving in template-local coordinates.

Only the owning spur may enter the lot. This module is also used by navigation
on archived manifests, without importing the generator or the NBT library.
"""

import json
from pathlib import Path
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

_NORMAL = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
_PATH = "minecraft:grass_path"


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
def _load_frontages():
    """Geometry belongs to the physical structure even on raw and archived maps."""
    path = Path(__file__).with_name("recognizable.json")
    paved, doors, centered, tunnels = {}, {}, set(), set()
    for tid, review in json.loads(path.read_bytes())["attributes"].items():
        if "frontage" not in review:
            continue
        spec = dict(review["frontage"])
        kind = spec.pop("kind")
        if kind == "paved":
            spec["size"] = tuple(spec["size"])
            spec["side_paths"] = tuple(spec["side_paths"])
            paved[tid] = Frontage(**spec)
        elif kind == "door_path":
            spec["size"] = tuple(spec["size"])
            spec["pos"] = tuple(spec["pos"])
            spec["extra"] = tuple(map(tuple, spec["extra"]))
            doors[tid] = DoorPath(**spec)
        elif kind == "centered_door":
            centered.add(tid)
        elif kind == "north_tunnel":
            tunnels.add(tid)
        else:
            raise ValueError(f"{tid}: invalid frontage kind {kind!r}")
    return paved, doors, centered, tunnels


FRONTAGES, DOOR_PATHS, CENTERED_DOORS, NORTH_TUNNELS = _load_frontages()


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
