"""Orthogonal streets and frontage placement. All boxes use inclusive coordinates."""

from collections import Counter
from dataclasses import dataclass, replace
from math import ceil, inf, sqrt
from random import Random

from frontage import (CENTERED_DOORS, DOOR_PATHS, FRONTAGES, NORTH_TUNNELS, door_spur_cells,
                      frontage_approach, inset, orient_spur)
from .geometry import (DIRECTIONS, approach, overlaps, road_box, rotate_direction, rotate_pos,
                       rotated_size, rotation_to)
from .sampler import district
from .diagonal import add_diagonals

# Leave the dividing street and its verges free of building footprints.
DISTRICT_SETBACK = 4
ORDINAL_LEAD = 16  # Give a full default visibility window before the first frontage.
BUILDING_SETBACK = 5  # From the street centerline to the nearest row of the footprint.

INSTANCE_FIELDS = ("template_id", "worldgen_tier", "structure_kind", "category", "subcategory",
                   "style", "abandoned", "keywords", "placement_ground_y", "placement_ground_source")


def district_order(mode):
    """Return the split axis (None for square rings) and the low/inner district."""
    if mode.endswith("_center"):
        return None, mode.split("_")[0]
    axis = 0 if mode in ("rural_west", "rural_east") else 1
    return axis, "rural" if mode in ("rural_west", "rural_north") else "urban"


def district_span(box, axis):
    """Project the whole footprint onto X, Z or square radius from the origin."""
    lo, hi = box["min"], box["max"]
    if axis is not None:
        return lo[axis], hi[axis]
    return max(0, max(lo), -min(hi)), max(max(hi), -min(lo))


def local_entrances(pick):
    r = pick.record
    nav = r["palette_variants"][pick.palette_index]["navigation_override"] or r
    entries = list(nav["entrances"])
    path = DOOR_PATHS.get(r["template_id"])
    if path:
        # Project the reviewed door before splitting the street. Keep other
        # physical doors in the NBT, but don't create extra navigation goals.
        door = list(path.pos)
        entry, = (e for e in entries if e["pos"] == door and e["door_positions"] == [door]
                  and e["outdoor_facing"] == path.facing)
        return [dict(entry, role="street_entrance", connector_positions=[path.edge])], 0
    for role in ("street_entrance", "street_connection", "exterior_candidate"):
        for i, entry in enumerate(entries):
            if entry["role"] == role and entry["outdoor_facing"] in DIRECTIONS:
                if role == "street_entrance" and r["template_id"] in CENTERED_DOORS:
                    door, = entry["door_positions"]
                    connector, = entry["connector_positions"]
                    aligned = list(connector)
                    across = 0 if entry["outdoor_facing"] in ("north", "south") else 2
                    aligned[across] = door[across]
                    entries[i] = dict(entry, connector_positions=[aligned])
                return entries, i
    sx, _, sz = r["size"]
    # The vanilla igloo has no door block or street marker. Its open tunnel
    # starts on the north edge, opposite the generic south-facing fallback.
    facing, z = ("north", 0) if r["template_id"] in NORTH_TUNNELS else ("south", sz - 1)
    entries.append(dict(role="virtual_front", pos=[sx // 2, r["placement_ground_y"], z],
                        outdoor_facing=facing, door_facing=None, connector_positions=[], door_positions=[]))
    return entries, len(entries) - 1


def _navigation_fields(record):
    """Use the reviewed name in the scene while keeping the source template intact."""
    fields = {k: record[k] for k in ("name_en", "building_ref", "source_style") if k in record}
    if "navigation_ref" in record:
        ref = record["navigation_ref"]
        fields.update(source_building_ref=record.get("building_ref"),
                      name_en=ref[4:], building_ref=ref,
                      navigation=record["navigation"], visual=record["visual"],
                      ordinal_house=record["navigation"]["ordinary_house"])
    return fields


def instance(pick, entries, primary, facing, x, z, feet, number):
    r = pick.record
    angle = rotation_to(entries[primary]["outdoor_facing"], facing)
    size = rotated_size(r["size"], angle)
    origin = [x, feet - r["placement_ground_y"], z]
    bbox = {"min": origin, "max": [o + s - 1 for o, s in zip(origin, size)]}
    footprint = {k: [v[0], v[2]] for k, v in bbox.items()}
    identifier = f"bldg_{number:03d}"

    def world(pos):
        return [a + b for a, b in zip(origin, rotate_pos(pos, r["size"], angle))]

    # A prop faces the street, but its placement reference is not an entrance.
    entrances = []
    for i, entry in enumerate(() if pick.prop else entries):
        connectors = [world(p) for p in entry["connector_positions"]]
        pos = world(entry["pos"])
        direction = rotate_direction(entry["outdoor_facing"], angle)
        entrances.append(dict(entrance_id=f"{identifier}_ent_{i}", is_primary=i == primary,
                              role=entry["role"], world_pos=pos,
                              door_world_positions=[world(p) for p in entry["door_positions"]],
                              connector_world_positions=connectors,
                              door_facing=rotate_direction(entry["door_facing"], angle),
                              outdoor_facing=direction, connected_road_segment_id=None,
                              approach_world_pos=approach(footprint, (connectors or [pos])[0], direction, feet)))
    return dict(**{k: r[k] for k in INSTANCE_FIELDS},
                **_navigation_fields(r), instance_id=identifier,
                district=district(r), origin=origin, size=list(size), bbox=bbox, footprint_xz=footprint, rotation=angle,
                palette_index=pick.palette_index, entrances=entrances,
                primary_entrance_id=None if pick.prop else entrances[primary]["entrance_id"])


@dataclass
class Street:
    axis: str
    fixed: int
    lo: int
    hi: int
    grow_lo: bool = False
    grow_hi: bool = False
    group: int = 0
    pivot: int = 0
    frontage: bool = True

    def point(self, along):
        return (along, self.fixed) if self.axis == "x" else (self.fixed, along)

    def reserved(self, reach):
        a = self.point(self.lo - reach if self.grow_lo else self.lo)
        b = self.point(self.hi + reach if self.grow_hi else self.hi)
        return road_box(a, b, self.axis, 3)


def _network(streets, spurs, spawn, spec, forks=()):
    # Split streets at crossings and spur junctions so shared positions have one node ID.
    feet = spec.surface_y + 1
    points = {spawn}
    points.update(p for _, arms, _ in forks for p in arms)
    points.update(a for a, _, _, _ in spurs)
    for s in streets:
        points.update((s.point(s.lo), s.point(s.hi)))
        if s.axis == "x":
            for t in streets:
                if t.axis == "z" and s.lo <= t.fixed <= s.hi and t.lo <= s.fixed <= t.hi:
                    points.add((t.fixed, s.fixed))
    nodes, segments = {}, []

    def node(p, kind="intersection", owner=None):
        if p not in nodes:
            nodes[p] = dict(node_id=f"node_{len(nodes):03d}", kind=kind, world_pos=[p[0], feet, p[1]])
        if owner:
            nodes[p].update(kind=kind, building_id=owner)
        elif kind == "spur_junction":
            nodes[p]["kind"] = kind
        return nodes[p]["node_id"]

    def segment(a, b, axis, kind, width, owner=None):
        sid = f"road_{kind}_{len(segments) + 1:03d}"
        start = node(a, "spur_junction" if owner else "intersection")
        end = node(b, "building_approach" if owner else "intersection", owner)
        segments.append(dict(segment_id=sid, kind=kind, axis=axis, from_node=start, to_node=end,
                             width=width, centerline=[nodes[a]["world_pos"], nodes[b]["world_pos"]],
                             bbox_xz=road_box(a, b, axis, width), target_building_id=owner))
        return sid

    for s in streets:
        along = 0 if s.axis == "x" else 1
        cuts = sorted(p for p in points if p[1-along] == s.fixed and s.lo <= p[along] <= s.hi)
        for a, b in zip(cuts, cuts[1:]):
            segment(a, b, s.axis, "main", 3)
    for a, b, axis, building in spurs:
        entry = next(e for e in building["entrances"] if e["is_primary"])
        entry["connected_road_segment_id"] = segment(a, b, axis, "spur", 2, building["instance_id"])
    return dict(road_block=spec.road_block, surface_y=spec.surface_y, main_width=3, spur_width=2,
                nodes=list(nodes.values()), segments=segments)


def connect_frontages(buildings, roads):
    """Finish the public path inside a reserved lot without moving any lot."""
    nodes = {n["node_id"]: n for n in roads["nodes"]}
    segments = {s["segment_id"]: s for s in roads["segments"]}
    for building in buildings:
        tid = building["template_id"]
        if tid not in FRONTAGES and tid not in DOOR_PATHS:
            continue
        entry, = building["entrances"]
        spur = segments[entry["connected_road_segment_id"]]
        _, end, _, _, _ = frontage_approach(building)
        building["approach_inset"] = inset(tid)
        entry["approach_world_pos"] = end
        nodes[spur["to_node"]]["world_pos"] = end
        spur["centerline"][1] = end
        box = road_box(spur["centerline"][0][::2], end[::2], spur["axis"], spur["width"])
        spur["bbox_xz"] = orient_spur(box, spur["axis"], tid, building["rotation"])
        if tid in DOOR_PATHS:
            spur["cells_xz"] = door_spur_cells(spur, building["footprint_xz"])


def _grid_streets(ring, blocks, spacing, rng):
    """Plan a square perimeter, variable block widths and four plaza approaches."""
    radius = blocks * spacing // 2

    def coordinates():
        return [-radius] + [i * spacing - radius + (0 if 2 * i == blocks else rng.randint(-2, 2))
                            for i in range(1, blocks)] + [radius]

    xs, zs = coordinates(), coordinates()
    streets = list(ring)
    # For even grids the central cross stops on the plaza ring. Odd grids have
    # four short links from the enclosing block instead of a road through town hall.
    for axis, along, across, left, right in (
            ("x", xs, zs, ring[2].fixed, ring[3].fixed),
            ("z", zs, xs, ring[0].fixed, ring[1].fixed)):
        for fixed in across:
            if fixed == 0:
                continue
            for lo, hi in zip(along, along[1:]):
                streets.append(Street(axis, fixed, lo, hi))
        # Leave a gap for the plaza, splitting the other sections at every block.
        cuts = ([v for v in along if v != 0] if blocks % 2 == 0
                else along[blocks // 2:blocks // 2 + 2])
        for lo, hi in zip(cuts, cuts[1:]):
            if lo < 0 < hi:
                streets.extend((Street(axis, 0, lo, left), Street(axis, 0, right, hi)))
            else:
                streets.append(Street(axis, 0, lo, hi))
    return streets


def _irregular_streets(ring, blocks, spacing, seed):
    """Keep the perimeter and plaza approaches connected, then vary the cross streets.

    Shift only one link per secondary row. In each strip the other
    links stay aligned, preserving through streets and counting approaches.
    Build streets before placing lots, then let the usual diagonal planner run.
    """
    assert blocks in (3, 4)
    rng = Random(f"blocks:{seed}:{blocks}")
    cross, through = rng.choice((("x", "z"), ("z", "x")))
    radius = blocks * spacing // 2
    edges = {a: sorted(s.fixed for s in ring if s.axis == a) for a in ("x", "z")}
    streets = list(ring)
    interior = [i * spacing - radius for i in range(1, blocks)]
    wobble = spacing // 8
    cols = [-radius, *(x + rng.randint(-wobble, wobble) if x else 0 for x in interior), radius]
    rows = [v for v in interior if v]
    # With an odd grid the two middle links support the plaza itself.
    for row in rows:
        moved = rng.choice([i for i in range(blocks) if not cols[i] < 0 < cols[i+1]])
        sign = rng.choice((-1, 1))
        for i, (lo, hi) in enumerate(zip(cols, cols[1:])):
            offset = sign * rng.randint(max(10, spacing // 5), max(10, spacing // 4)) if i == moved else 0
            streets.append(Street(cross, row + offset, lo, hi))
    for side in (-radius, radius):
        streets.extend(Street(cross, side, lo, hi) for lo, hi in zip(cols, cols[1:]))

    # The inner approaches never cross the reserved plaza. Finish the
    # longitudinal streets at actual connections only, with no phantom nodes.
    def approaches(axis, low, high):
        a, b = edges[through if axis == cross else cross]
        streets.extend((Street(axis, 0, low, a), Street(axis, 0, b, high)))

    if blocks == 3:
        approaches(cross, cols[1], cols[2])
        approaches(through, rows[0], rows[1])
    else:
        streets.extend((Street(cross, 0, cols[0], cols[1]), Street(cross, 0, cols[-2], cols[-1])))
        approaches(cross, cols[1], cols[-2])
    for u in cols:
        cuts = sorted({s.fixed for s in streets[4:] if s.axis == cross and u in (s.lo, s.hi)})
        for lo, hi in zip(cuts, cuts[1:]):
            if u == 0 and lo < 0 < hi:
                approaches(through, lo, hi)
            else:
                streets.append(Street(through, u, lo, hi))
    return streets


def _ring_streets(ring, blocks, spacing, seed):
    """Two concentric circuits joined by staggered spokes around a small plaza."""
    rng = Random(f"rings:{seed}")
    outer = blocks*spacing//2
    inner = outer//2 + rng.randint(-2, 2)
    streets = list(ring)
    for axis, entrances in (("x", ring[2:4]), ("z", ring[:2])):
        left, right = sorted(s.fixed for s in entrances)
        streets.extend((Street(axis, 0, -inner, left), Street(axis, 0, right, inner)))
        # Divide the frontage into individual blocks so a long ring cannot
        # monopolize lane ordering or starve the other side of approaches.
        for side in (-1, 1):
            for radius in (inner, outer):
                for lo, hi in ((-radius, 0), (0, radius)):
                    streets.append(Street(axis, side*radius, lo, hi))
            lo, hi = sorted((side*inner, side*outer))
            for sign in (-1, 1):
                fixed = sign * (inner//2 + rng.randint(-3, 3))
                streets.append(Street(axis, fixed, lo, hi))
    return streets


def _streets(spec, remaining, grid, rng, mixed):
    feet = spec.surface_y + 1
    buildings, spurs = [], []
    spawn = (0, 0)
    ring_count = 0
    groups = 1
    if grid:
        # On mixed maps the village center belongs on a rural lot, not at the shared junction.
        center = None
        if not mixed:
            center = next((p for p in remaining if p.record["subcategory"] == "town_center"), None)
        x0, x1, z0, z1 = -4, 4, -4, 4
        if center:
            remaining.remove(center)
            entries, i = local_entrances(center)
            angle = rotation_to(entries[i]["outdoor_facing"], "south")
            sx, _, sz = rotated_size(center.record["size"], angle)
            b = instance(center, entries, i, "south", -(sx // 2), -(sz // 2), feet, 1)
            buildings.append(b)
            xmin, zmin = b["footprint_xz"]["min"]
            xmax, zmax = b["footprint_xz"]["max"]
            x0, x1, z0, z1 = xmin - 3, xmax + 3, zmin - 3, zmax + 3
            ax, _, az = b["entrances"][i]["approach_world_pos"]
            spurs.append(((ax, z1), (ax, az), "z", b))
            spawn = (0, z1)
        streets = [Street("x", z0, x0, x1), Street("x", z1, x0, x1),
                   Street("z", x0, z0, z1), Street("z", x1, z0, z1)]
        if spec.block_layout == "irregular":
            streets = _irregular_streets(streets, *grid, spec.seed)
        elif spec.block_layout == "ring":
            streets = _ring_streets(streets, *grid, spec.seed)
            spawn = (0, z1)
        else:
            streets = _grid_streets(streets, *grid, rng)
        ring_count = 4
        remaining.sort(key=lambda p: (p.prop, p.record["subcategory"] in ("farm", "animal_pen")
                                      or p.record["worldgen_tier"] == "special_landmark"))
        # Reserve the most restrictive lots first. Props fill small gaps last.
        remaining.sort(key=lambda p: (p.prop, -p.record["size"][0] * p.record["size"][2]))
        if mixed:
            remaining.sort(key=lambda p: p.record["subcategory"] != "town_center")
    else:
        groups = 3 if spec.building_count >= 12 else 2
        middle = groups // 2 if mixed and spec.district_layout.endswith("_center") else 0
        centers = [(i * 52, (i % 2) * 12) for i in range(-middle, groups - middle)]
        streets = [Street("z", x, z - 4, z + 4, True, True, i, pivot=z) for i, (x, z) in enumerate(centers)]
        for i, ((x, z), (nx, _)) in enumerate(zip(centers, centers[1:])):
            streets.append(Street("x", z, x, nx, frontage=False))
            streets[i + 1].lo = min(streets[i + 1].lo, z)
            streets[i + 1].hi = max(streets[i + 1].hi, z)
        streets.extend(Street("x", z, x-8, x, group=i) for i, (x, z) in enumerate(centers))
        remaining.sort(key=lambda p: (p.record["worldgen_tier"] == "special_landmark",
                                      p.record["abandoned"], p.prop))

    # Transpose the streets before computing lot rotations, doorways and spurs.
    # Mixed maps have a shared junction at (0, 0) and no pre-placed buildings.
    if mixed and spec.district_layout in ("rural_north", "rural_south"):
        for street in streets:
            street.axis = "z" if street.axis == "x" else "x"
    return streets, ring_count, groups, buildings, spurs, spawn


def _lanes(streets, group, ring_count, prefer_ring, template_id, loads, directions, rng, radius=None):
    lanes = []
    for j, s in enumerate(streets):
        if not s.frontage or s.group != group:
            continue
        facings = ("south", "north") if s.axis == "x" else ("east", "west")
        if j < ring_count:
            facings = (facings[j % 2],)
        for facing in facings:
            if radius is not None and ((s.fixed == -radius and facing in ("east", "south")) or
                                       (s.fixed == radius and facing in ("west", "north"))):
                continue
            ends = [-1, 1] if s.grow_lo and s.grow_hi else [-1] if s.grow_lo else [1]
            for sign in ends:
                lane = (j, facing, sign)
                outer = bool(ring_count) and ((j < ring_count) != prefer_ring)
                lanes.append(((outer, directions[template_id, facing],
                               loads[lane], rng.random()), lane))
    return [lane for _, lane in sorted(lanes)]


def _find_lot(s, facing, sign, pick, anchor, setback, reach, reserved, buildings, feet, radius, limits,
              *, building_gap, plaza_spurs=None, pack=False, lead=0):
    along = 0 if s.axis == "x" else 1
    angle = rotation_to(anchor["outdoor_facing"], facing)
    sx, _, sz = rotated_size(pick.record["size"], angle)
    local = rotate_pos((anchor["connector_positions"] or [anchor["pos"]])[0], pick.record["size"], angle)
    offset = local[2 * along]
    depth = sz if along == 0 else sx
    near = s.fixed - setback - depth + 1 if facing in ("east", "south") else s.fixed + setback
    axis, lower, upper = limits
    if axis is not None and axis != along and not lower <= near <= upper - depth + 1:
        return None
    movable = s.grow_lo if sign < 0 else s.grow_hi
    if movable:
        # Start at the original street junction, then scan outward past occupied lots.
        candidates = range(s.pivot + sign * lead, s.pivot + sign * reach, sign)
    else:
        candidates = range(s.lo + lead, s.hi + 1)
        if not pack:
            candidates = sorted(candidates, key=lambda q: min(q - s.lo, s.hi - q))
    for q in candidates:
        x, z = (q - offset, near) if along == 0 else (near, q - offset)
        box = {"min": [x, z], "max": [x + sx - 1, z + sz - 1]}
        lo, hi = district_span(box, axis)
        if lo < lower or hi > upper:
            continue
        if radius is not None and (min(box["min"]) <= -radius or max(box["max"]) >= radius):
            continue
        if any(overlaps(box, r) for r in reserved):
            continue
        if any(overlaps(box, b["footprint_xz"], 2 if pick.prop or b["worldgen_tier"] == "prop" else building_gap)
               for b in buildings):
            continue
        a = s.point(q)
        if plaza_spurs is not None:
            # Project the virtual frontage onto the through street.
            a = (q, 0) if along == 0 else (0, q)
        end = approach(box, [a[0], feet, a[1]], facing, feet)
        bpos = (end[0], end[2])
        spur_axis = "z" if along == 0 else "x"
        spur = road_box(a, bpos, spur_axis, 1 if pick.prop else 2)
        spur = orient_spur(spur, spur_axis, pick.record["template_id"], angle)
        if plaza_spurs is not None and any(overlaps(spur, other) for other in plaza_spurs):
            continue  # Two extended driveways must not close a loop at the junction.
        if any(overlaps(spur, b["footprint_xz"]) for b in buildings):
            continue
        if movable:
            edge = box["min" if sign < 0 else "max"][along] + 4 * sign
            s.lo, s.hi = min(s.lo, edge), max(s.hi, edge)
        return x, z, a, bpos, spur_axis, spur
    return None


def _lot_area(pick):
    sx, _, sz = pick.record["size"]
    return (sx + 8) * (sz + 8)


def _grid_split(streets, grid, share, first, second, axis):
    blocks, spacing = grid
    radius = blocks * spacing // 2

    def min_width(side):
        # Leave room for the widest mandatory lot even with a very skewed quota.
        return max(min(p.record["size"][::2]) for p in side) + DISTRICT_SETBACK + 7

    if axis is None:
        # Area grows with the square of the inner radius.
        target = round(sqrt(share) * radius)
        return max(min_width(first), min(target, radius - min_width(second)))
    # Prefer a through road to a cut through the middle of a block.
    target = round((2 * share - 1) * radius)
    parallel = "z" if axis == 0 else "x"
    roads = {s.fixed for s in streets if s.axis == parallel and 4 < abs(s.fixed) < radius}
    nearest = min(roads | {0}, key=lambda x: (abs(x - target), x))
    split = nearest if abs(nearest - target) <= min(radius // 5, spacing // 3) else target
    return max(min_width(first) - radius, min(split, radius - min_width(second)))


def _frontages(remaining, streets, groups, grid, mode, buildings, *, plaza_extent=0):
    """Assign contiguous bands along the split axis or around the origin."""
    if mode is None:
        for i, pick in enumerate(remaining):
            yield pick, i * groups // len(remaining), (0, -inf, inf)
        return

    axis, low = district_order(mode)
    first = [p for p in remaining if district(p.record) == low]
    second = [p for p in remaining if district(p.record) != low]
    if axis is None and not grid:
        # Unbounded streets grow with occupancy. Measure the finished core
        # before starting any peripheral lot, including street furniture.
        for i, pick in enumerate(first):
            group = groups // 2 if len(first) < 12 else i % groups
            yield pick, group, (None, -inf, inf)
        edge = max(district_span(b["footprint_xz"], None)[1] for b in buildings)
        for i, pick in enumerate(second):
            yield pick, i % groups, (None, edge + 2 * DISTRICT_SETBACK, inf)
        return

    share = sum(map(_lot_area, first)) / sum(map(_lot_area, remaining))
    split = _grid_split(streets, grid, share, first, second, axis) if grid else 0
    if axis is None and plaza_extent:
        # An inner district with just one farm must still fit next to the
        # central square. Widening all streets cannot fix a short inner radius.
        depth = max(min(p.record["size"][::2]) for p in first)
        split = max(split, plaza_extent + BUILDING_SETBACK + depth - 1 + DISTRICT_SETBACK)
    left = right = range(groups)
    if groups > 1:
        # The first streets in multi_cluster are the parallel cluster axes.
        cut = max(1, min(groups - 1, round(share * groups)))
        left, right = range(cut), range(cut, groups)
        split = (streets[cut - 1].fixed + streets[cut].fixed) // 2
    sides = [(first, left, (axis, -inf, split - DISTRICT_SETBACK)),
             (second, right, (axis, split + DISTRICT_SETBACK, inf))]
    if low == "urban":
        sides.reverse()  # Keep the village center first on mixed grids.
    for side, clusters, limits in sides:
        for i, pick in enumerate(side):
            yield pick, clusters[i * len(clusters) // len(side)], limits


def _ordinal_row(pick, count, streets, lanes, ring_count, limits, radius, reserved, buildings,
                 feet, reach, gap, *, ring=False):
    """Reserve a complete aligned row atomically, including across straight junctions."""
    entries, primary = local_entrances(pick)
    lines = {}
    for j, facing, sign in lanes:
        if j < ring_count:
            continue
        street = streets[j]
        lines.setdefault((street.axis, street.fixed, facing, sign), []).append(j)
    best = best_score = None
    for ((axis, _, facing, sign), indices) in lines.items():
        trial = []
        boxes = list(reserved)
        occupied = list(buildings)
        for j in sorted(indices, key=lambda i: streets[i].lo):
            street = replace(streets[j])  # Cluster streets may grow during a trial.
            while len(trial) < count:
                lot = _find_lot(street, facing, sign, pick, entries[primary], BUILDING_SETBACK,
                                reach, boxes, occupied, feet, radius, limits, building_gap=gap,
                                pack=True, lead=0 if trial else ORDINAL_LEAD)
                if lot is None:
                    break
                x, z, junction, end, spur_axis, box = lot
                building = instance(pick, entries, primary, facing, x, z, feet, len(occupied) + 1)
                building["ordinal_member"] = True
                trial.append(((j, facing, sign), street, (junction, end, spur_axis, building), box))
                occupied.append(building)
                boxes.append(box)
            if len(trial) == count:
                if radius is None:
                    last = trial[-1][2][0][0 if axis == "x" else 1]
                    street.lo, street.hi = min(street.lo, last - ORDINAL_LEAD), max(street.hi, last + ORDINAL_LEAD)
                    return trial
                # A row can straddle several grid blocks. Prefer the street that
                # gives the shortest complete approaches from both directions,
                # leaving enough road before the first passing point.
                pos = sorted(spur[0][0 if axis == "x" else 1] for _, _, spur, _ in trial)
                cuts = [x for k in indices for x in (streets[k].lo, streets[k].hi)]
                before = min((pos[0] - x for x in cuts if x <= pos[0] - 6), default=inf)
                after = min((x - pos[-1] for x in cuts if x >= pos[-1] + 6), default=inf)
                span = pos[-1] - pos[0]
                # The outside corners of a ring have only one way in or out.
                # Prefer a complete row on the more connected inner circuit
                # when both approaches have enough lead-in for counting.
                score = (min(before, after) < ORDINAL_LEAD, ring and abs(street.fixed) == radius,
                         span + max(before, after), span + min(before, after), span)
                if best_score is None or score < best_score:
                    best, best_score = trial, score
                break
    return best


def _landmark_views(spurs):
    """Keep furniture out of the two street approaches to an expanded landmark.

    Reserve just the opening between the curb and the core of the model. At
    the curb the view starts up to 16 cells either side of the driveway. Near
    the subject leave two cells beside its centre clear for the silhouette.
    """
    for junction, _, axis, building in spurs:
        if not building["template_id"].startswith("mcvln:local_landmarks/"):
            continue
        box = building["footprint_xz"]
        center = [(a + b) // 2 for a, b in zip(box["min"], box["max"])]
        depth = 0 if axis == "x" else 1
        side = 1 - depth
        delta = center[depth] - junction[depth]
        for i in range(1, abs(delta) + 1):
            t = i / abs(delta)
            row = list(junction)
            row[depth] += i if delta > 0 else -i
            row[side] += round((center[side] - junction[side]) * t)
            span = ceil(16 - 14 * t)
            lo, hi = row.copy(), row.copy()
            lo[side] -= span
            hi[side] += span
            yield {"min": lo, "max": hi}


def _place(spec, picks, rng, grid=None):
    feet = spec.surface_y + 1
    remaining = list(picks)
    mixed = len({district(p.record) for p in remaining}) > 1
    streets, ring_count, groups, buildings, spurs, spawn = _streets(spec, remaining, grid, rng, mixed)
    # Keep the four virtual frontages during placement so the same seed gives
    # the same lots and lane order. Only an occupied plaza needs a paved ring.
    open_plaza = bool(ring_count) and not buildings and spec.block_layout != "ring"
    radius = grid[0] * grid[1] // 2 if grid else None
    forks = []
    if spec.junction_mode == "y":
        from .forks import reserve_forks
        forks = reserve_forks(streets, radius, spec)
        if not forks:
            return None
    reach = sum(max(p.record["size"]) + 20 for p in picks) + 80
    spur_boxes = [road_box(a, b, axis, 2) for a, b, axis, _ in spurs]
    reserved = [s.reserved(reach) for s in streets]
    reserved.extend(box for _, _, box in forks)
    if open_plaza:
        edge = streets[0].hi
        reserved.append({"min": [-edge, -edge], "max": [edge, edge]})
    loads, directions = Counter(), Counter()
    mode = spec.district_layout if mixed else None
    remaining.sort(key=lambda p: not p.ordinal)
    row_size = sum(p.ordinal for p in remaining)
    extent = max((abs(s.fixed) for s in streets[:ring_count]), default=0) if spec.block_layout != "regular" else 0
    frontages = _frontages(remaining, streets, groups, grid, mode, buildings, plaza_extent=extent)
    for index, (pick, group, limits) in enumerate(frontages):
        if pick.ordinal:
            if not row_size:
                continue
            tid = pick.record["template_id"]
            lanes = _lanes(streets, group, ring_count, False, tid, loads, directions, rng, radius)
            row_gap = spec.building_gap
            if (spec.block_layout != "regular" and pick.record["worldgen_tier"] == "special_landmark"
                    and pick.record["size"][1] > 24):
                # Leave a full sightline before a tower's centre. The top of
                # these tall landmarks is outside the frame when up close.
                row_gap = max(row_gap, ORDINAL_LEAD - ceil(min(pick.record["size"][::2]) / 2))
            row = _ordinal_row(pick, row_size, streets, lanes, ring_count, limits, radius,
                               reserved + spur_boxes, buildings, feet, reach, row_gap,
                               ring=spec.block_layout == "ring")
            if row is None:
                if grid:
                    return None
                raise ValueError(f"no available street for {row_size} copies of {tid}")
            for lane, street, spur, box in row:
                streets[lane[0]] = street
                buildings.append(spur[-1])
                spurs.append(spur)
                spur_boxes.append(box)
                loads[lane] += 1
                directions[tid, lane[1]] += 1
            row_size = 0
            continue
        entries, primary = local_entrances(pick)
        # Keep one two-way draw per lot so subsequent seeded lane choices stay in sync.
        prop_setback = rng.randint(2, 3)
        setback = prop_setback if pick.prop else BUILDING_SETBACK
        tid = pick.record["template_id"]
        lanes = _lanes(streets, group, ring_count, index < 8, tid, loads, directions, rng, radius)
        exclusions = reserved + spur_boxes
        if pick.prop and spec.landmark_set == "expanded":
            exclusions.extend(_landmark_views(spurs))
        for lane in lanes:
            j, facing, sign = lane
            lot = _find_lot(streets[j], facing, sign, pick, entries[primary], setback, reach,
                            exclusions, buildings, feet, radius, limits,
                            building_gap=spec.building_gap,
                            plaza_spurs=spur_boxes if open_plaza and j < ring_count else None)
            if lot is None:
                continue
            x, z, junction, end, axis, box = lot
            building = instance(pick, entries, primary, facing, x, z, feet, len(buildings) + 1)
            buildings.append(building)
            if not pick.prop:
                spurs.append((junction, end, axis, building))
            # Preserve the frontage clearance without cutting or paving a road to a prop.
            spur_boxes.append(box)
            loads[lane] += 1
            directions[tid, facing] += 1
            break
        else:
            if grid:
                return None
            raise ValueError(f"no available frontage for {pick.record['template_id']}")
    if open_plaza:
        streets = streets[ring_count:]
        for s in streets:
            if s.fixed == 0:
                if s.lo == edge:
                    s.lo = 0
                elif s.hi == -edge:
                    s.hi = 0
    roads = _network(streets, spurs, spawn, spec, forks)
    connect_frontages(buildings, roads)
    if forks:
        from .forks import connect_forks
        if not connect_forks(roads, forks):
            return None
    return buildings, roads, [spawn[0], feet, spawn[1]]


def layout(spec, topology, picks, rng):
    if topology == "multi_cluster":
        return _place(spec, picks, rng)
    if topology != "plaza_grid":
        raise ValueError(f"invalid topology: {topology!r}")
    count = spec.building_count
    blocks = 1 if count <= 10 else 2 if count <= 25 else 3 if count <= 45 else 4
    row = [p for p in picks if p.ordinal]
    if row and blocks == 3:
        # An odd grid splits its middle block twice at the plaza. Equal-size
        # blocks let two copies fit on each side of a single crossing.
        blocks = 4
    # Estimate occupied area including access and spacing. Increase both axes
    # together on failure, rebuilding the street reservation and all lots.
    area = sum(map(_lot_area, picks))
    spacing = max(36, 2 * ceil(sqrt(area) / (2 * blocks)))
    # Large footprints (e.g. ships) need room for their approaches even
    # on single-district grids. Keep the initial spacing and retry order.
    largest = max(max(p.record["size"][::2]) for p in picks)
    growth = max(32, 2 * (largest + 8))
    if spec.district_layout.endswith("_center") and len({district(p.record) for p in picks}) > 1:
        # A one-block grid needs two full depths of lots between plaza and perimeter.
        growth *= 2
    if row:
        # Even a small grid needs enough unbroken frontage for the requested copies.
        width = max(row[0].record["size"][::2]) + spec.building_gap
        compact = (3 <= len(row) <= blocks and spec.block_layout != "ring"
                   and row[0].record["template_id"].startswith("mcvln:local_landmarks/"))
        if compact:
            # Let very wide landmarks use one lot per block before widening
            # every street to fit two of them in each of the first two blocks.
            spacing = max(spacing, width + ORDINAL_LEAD)
        elif len(row) >= 3:
            spacing = max(spacing, width + ceil(width / 2) + ORDINAL_LEAD + 2)
        growth = max(growth, 2 * ceil(width * len(row) / blocks) + 24)
    for extra in range(0, growth + 1, 4):
        result = _place(spec, picks, rng, (blocks, spacing + extra))
        if result is not None:
            if spec.road_geometry == "diagonal":
                used = sum(s["axis"] == "diag" for s in result[1]["segments"])
                if used < spec.max_diagonal_roads:
                    added = add_diagonals(result[1], result[0], spec.seed, spec.max_diagonal_roads-used)
                    if not added and not used:
                        continue
            return result
    raise ValueError(f"plaza_grid: could not place {count} buildings in {blocks}x{blocks} blocks")
