"""Integer geometry in Minecraft's east/south (+X/+Z) coordinate system."""

DIRECTIONS = ("north", "east", "south", "west")


def rotation_to(source, target):
    return (DIRECTIONS.index(target) - DIRECTIONS.index(source)) % 4 * 90


def rotate_direction(direction, angle):
    if direction in DIRECTIONS:
        return DIRECTIONS[(DIRECTIONS.index(direction) + angle // 90) % 4]
    return direction


def rotated_size(size, angle):
    x, y, z = size
    return (z, y, x) if angle in (90, 270) else (x, y, z)


def rotate_pos(pos, size, angle):
    x, y, z = pos
    sx, _, sz = size
    if angle == 0:
        return x, y, z
    if angle == 90:
        return sz - 1 - z, y, x
    if angle == 180:
        return sx - 1 - x, y, sz - 1 - z
    if angle == 270:
        return z, y, sx - 1 - x
    raise ValueError(f"invalid rotation: {angle}")


def layout_chunk_bounds(buildings, roads, margin):
    """Smallest inclusive XZ chunk rectangle containing the layout and its margin."""
    boxes = [b["footprint_xz"] for b in buildings]
    boxes.extend(s["bbox_xz"] for s in roads["segments"])
    if "bridge" in roads:
        boxes.append(roads["bridge"]["bbox_xz"])
    if not boxes:
        raise ValueError("cannot size a world without buildings or roads")
    # Both box endpoints are occupied. Floor division also handles negative positions.
    first = [(min(b["min"][i] for b in boxes) - margin) // 16 for i in (0, 1)]
    last = [(max(b["max"][i] for b in boxes) + margin) // 16 for i in (0, 1)]
    return first, last


def overlaps(a, b, gap=0):
    """Closed XZ boxes; gap counts empty cells between their nearest edges."""
    return all(a["min"][i] <= b["max"][i] + gap and
               b["min"][i] <= a["max"][i] + gap for i in (0, 1))


def approach(box, pos, facing, feet):
    x, _, z = pos
    if facing == "north":
        z = box["min"][1] - 1
    elif facing == "south":
        z = box["max"][1] + 1
    elif facing == "west":
        x = box["min"][0] - 1
    elif facing == "east":
        x = box["max"][0] + 1
    else:
        return None
    return [x, feet, z]


def road_box(a, b, axis, width):
    lo = list(map(min, zip(a, b)))
    hi = list(map(max, zip(a, b)))
    across = 1 if axis == "x" else 0
    if lo[across] != hi[across]:
        raise ValueError("road centerline must follow its axis")
    lo[across] -= (width - 1) // 2
    hi[across] += width // 2
    return {"min": lo, "max": hi}
