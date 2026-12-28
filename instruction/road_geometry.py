"""Compare finite outgoing streets in XZ. Visibility and wording are separate."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise, product
from math import hypot, isfinite

from .events import _box, _position, _xz
from .relations import _axis, _delta


def _point_gap(x, z, box):
    x0, z0, x1, z1 = box
    return hypot(max(x0-x, 0., x-x1), max(z0-z, 0., z-z1))


def _strip(a, b, width, trim):
    """Continuous fallback for roads without a raster. Projection clamps at both caps."""
    dx, dz = _delta(a, b)
    length = hypot(dx, dz)
    ux, uz = dx/length, dz/length
    radius = width/2
    local_box = (trim, -radius, length, radius)
    corners = [(a[0]+t*ux-s*uz, a[1]+t*uz+s*ux)
               for t, s in product((trim, length), (-radius, radius))]

    def gap(box):
        # Test the two axes of each rectangle, including edge-only crossings.
        local = [((x-a[0])*ux+(z-a[1])*uz, (z-a[1])*ux-(x-a[0])*uz)
                 for x, z in product(box[::2], box[1::2])]
        for points, bounds in ((local, local_box), (corners, box)):
            if any(max(v) < lo or min(v) > hi
                   for v, lo, hi in zip(zip(*points), bounds[:2], bounds[2:])):
                break
        else:
            return 0.
        # A closest pair on disjoint rectangles includes at least one vertex.
        return min(min(_point_gap(x, z, box) for x, z in corners),
                   min(_point_gap(t, s, local_box) for t, s in local))
    return gap


def _cells(segment, line):
    if segment.get("cells_xz"):
        cells = {tuple(cell) for cell in segment["cells_xz"]}
        if not all(len(p) == 2 and all(map(isfinite, p)) for p in cells):
            raise ValueError("Invalid road cells")
        return cells
    if not segment.get("bbox_xz"):
        return None
    # The bounding boxes of diagonal and bent roads also cover unpaved land.
    if len({x for x, z in line}) > 1 and len({z for x, z in line}) > 1:
        return None
    x, z, u, v = _box(segment["bbox_xz"])
    if not all(q.is_integer() for q in (x, z, u, v)):
        return None
    return set(product(range(int(x), int(u)+1), range(int(z), int(v)+1)))


def _exits(scene, node, preferred):
    """Coalesce node aliases and exclude decorative spurs, as in build_scene_context."""
    here = _position(scene.nodes[node])
    directions = scene.exits[node]
    aliases = scene.nodes_at[here]
    choices = {}
    for sid in scene.roads_at.get(here, ()):
        seg = scene.segments[sid]
        a, b = str(seg["from_node"]), str(seg["to_node"])
        if b not in scene.adjacency.get(a, ()):
            continue
        end = b if a in aliases else a
        there = _position(scene.nodes[end])
        if here == there:
            continue
        line = [_xz(p) for p in seg.get("centerline") or ()] or [here, there]
        if line[-1] == here:
            line.reverse()
        line = [p for i, p in enumerate(line) if not i or p != line[i-1]]
        if len(line) < 2 or line[0] != here or line[-1] != there:
            return {}
        heading = _axis(_delta(*line[:2]))
        if heading in choices:
            old, points, _ = choices[heading]
            if points != line or seg.get("width") != scene.segments[old].get("width"):
                return {}  # Two different roads leave along a single heading.
            if sid not in preferred and (old in preferred or old < sid):
                continue
        choices[heading] = (sid, line, end)
    return {sid: (line, end) for sid, line, end in choices.values()} if choices.keys() == directions else {}


def _street(scene, sid, first):
    """A street can be split at nodes with no actual choice, e.g. old prop frontages."""
    parts, seen = [], set()
    line, end = first
    while sid not in seen:
        seen.add(sid)
        parts.append((scene.segments[sid], line))
        directions = scene.exits[end]
        if len(directions) != 2:
            return parts
        onward = _exits(scene, end, {sid})
        if sid not in onward or len(onward) != 2:
            break
        onward.pop(sid)
        sid, (line, end) = onward.popitem()
    return []


def _straight_main(scene, exits, src):
    """All exit polylines point away from the junction, including the approach."""
    if scene.segments[src].get("kind") != "main":
        return None
    approach = exits[src][0]
    forward = _axis(_delta(approach[1], approach[0]))
    if forward is not None:
        for sid, (line, _) in exits.items():
            if (scene.segments[sid].get("kind") == "main"
                    and _axis(_delta(*line[:2])) == forward):
                return sid
    return None


def _measurements(scene, exits, candidates):
    # All streets still contribute to the junction footprint, even those
    # excluded from the comparison.
    roads = {sid: _street(scene, sid, item) for sid, item in exits.items()}
    if not all(roads.values()) or any(
            not isfinite(seg.get("width", 0)) or seg.get("width", 0) < 0
            for parts in roads.values() for seg, _ in parts):
        return {}

    paved = {sid: [_cells(seg, line) for seg, line in parts] for sid, parts in roads.items()}
    if all(None not in parts for parts in paved.values()):
        # Compare occupied blocks, including the asymmetric extra cell of a 2-wide
        # driveway. A shared junction block belongs to no single choice.
        cells = {sid: set().union(*parts) for sid, parts in paved.items()}
        counts = Counter(p for area in cells.values() for p in area)
        choices = {sid: [p for p in area if counts[p] == 1]
                   for sid, area in cells.items() if sid in candidates}
        if not all(choices.values()):
            return {}

        def distance(area, box):
            # Rectangles are inclusive block indices. Each cell spans [i, i+1].
            x, z, u, v = box
            bounds = x-1, z-1, u+1, v+1
            return min(_point_gap(a, b, bounds) for a, b in area)
        return {sid: (lambda box, pts=pts: distance(pts, box)) for sid, pts in choices.items()}

    # Legacy maps may have only a polyline. Use its finite strips, omitting
    # a common junction radius. Never project onto the infinite supporting line.
    radius = max(parts[0][0].get("width", 0) for parts in roads.values())/2
    result = {}
    for sid, parts in roads.items():
        if sid not in candidates:
            continue
        trim, strips = radius, []
        for seg, line in parts:
            for a, b in pairwise(line):
                length = hypot(*_delta(a, b))
                if length > trim:
                    strips.append(_strip(a, b, seg.get("width", 0), trim))
                trim = max(0., trim-length)
        if not strips:
            return {}
        result[sid] = lambda box, strips=strips: min(gap(box) for gap in strips)
    return result


@dataclass(frozen=True)
class _RoadOptions:
    measures: dict
    excluded_straight: str | None = None
    _cache: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    def __call__(self, box):
        if (not box or len(box) != 4 or not all(isinstance(v, (int, float)) and isfinite(v) for v in box)
                or box[0] > box[2] or box[1] > box[3]):
            return {}
        key = tuple(box)
        if key not in self._cache:
            self._cache[key] = {sid: gap(key) for sid, gap in self.measures.items()}
        # Road evidence is mutable and belongs to just one navigation event.
        return self._cache[key].copy()


def _prepare(scene, ids, exclude_main_straight):
    src, dst = ids["incoming_segment_id"], ids["outgoing_segment_id"]
    exits = _exits(scene, ids["node_id"], {src, dst})
    if len(exits) < 3 or src not in exits or dst not in exits or src == dst:
        return _RoadOptions({})
    straight = _straight_main(scene, exits, src) if exclude_main_straight else None
    candidates = exits.keys() - {src, straight}
    return _RoadOptions(_measurements(scene, exits, candidates), straight)


def road_options(scene, junction, *, exclude_main_straight=True):
    """Reuse the finite exit geometry across routes with the same physical approach."""
    try:
        if junction.type == "JUNCTION":
            ids = junction.source_ids
            key = (ids["node_id"], ids["incoming_segment_id"], ids["outgoing_segment_id"],
                   exclude_main_straight)
            if key not in scene.road_measures:
                scene.road_measures[key] = _prepare(scene, ids, exclude_main_straight)
            return scene.road_measures[key]
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    return _RoadOptions({})


def road_distances(scene, junction, box):
    """Distances to eligible exits, omitting the approach and its main-road continuation."""
    return road_options(scene, junction)(box)
