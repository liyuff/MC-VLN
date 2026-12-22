"""Public access through the forecourt of the three-part granary.

The template bounds also enclose a haystack and an overhanging roof. Keep
those bounds for placement, opening only the two paved columns to walkers.
This module must work without the generator or an installed NBT library.
"""

GRANARY = "mcvln:agriculture/granary/savanna_triple_granary"
INSET = 4


def granary_approach(building):
    """Street connector, last walkable row and outward normal after rotation."""
    if (building["template_id"] != GRANARY or building["size"] != [21, 17, 21]
            or building["rotation"] not in (0, 90, 180, 270)):
        raise ValueError("unexpected granary frontage")
    # Local centre (10, 10), street marker at z=20, first solid wall at z=16.
    facing, dx, dz = {0: ("south", 0, 1), 90: ("west", -1, 0),
                      180: ("north", 0, -1), 270: ("east", 1, 0)}[building["rotation"]]
    x, y, z = building["origin"]
    edge = [x + 10 + 10*dx, y + 1, z + 10 + 10*dz]
    end = [edge[0] - (INSET-1)*dx, edge[1], edge[2] - (INSET-1)*dz]
    return edge, end, facing, dx, dz


def checked_frontage(building, segments):
    """Validate the sole permitted crossing. Old maps have no inset marker."""
    if "approach_inset" not in building:
        return None
    edge, end, facing, dx, dz = granary_approach(building)
    bx, _, bz = building["origin"]
    if building["footprint_xz"] != {"min": [bx, bz], "max": [bx+20, bz+20]}:
        raise ValueError("invalid granary footprint")
    entry, = building["entrances"]
    spur = segments.get(entry["connected_road_segment_id"])
    if (building["approach_inset"] != INSET or not entry["is_primary"]
            or entry["entrance_id"] != building["primary_entrance_id"]
            or entry["outdoor_facing"] != facing or entry["world_pos"] != edge
            or entry["connector_world_positions"] != [edge] or entry["approach_world_pos"] != end
            or not spur or spur["kind"] != "spur" or spur["width"] != 2
            or spur["target_building_id"] != building["instance_id"]
            or spur["axis"] != ("x" if dx else "z") or spur["centerline"][1] != end):
        raise ValueError("invalid granary entrance or spur")
    x, y, z = spur["centerline"][0]
    if (y != edge[1] or (x-edge[0])*dx + (z-edge[2])*dz <= 0
            or (x-edge[0])*dz != (z-edge[2])*dx):
        raise ValueError("granary spur must start outside the lot and face the entrance")
    if spur["bbox_xz"] != {"min": [min(x, end[0]), min(z, end[2])],
                           "max": [max(x, end[0])+abs(dz), max(z, end[2])+abs(dx)]}:
        raise ValueError("invalid granary spur bounds")
    return spur
