"""Route adherence (RAR) on ordered road segments, split by actual turnaround."""
from itertools import accumulate, groupby, pairwise
import math


RAR_VERSION = 3

_RADII = {"intersection": 1.5, "junction": 1.5, "spur_junction": 1.5,
          "building_approach": .75, "entrance": .75}


def _xz(p):
    return p[0], p[-1]


def _switches(anchors, positions):
    """Match ordered waypoint visits, allowing skipped and revisited sites."""
    if len(anchors) <= 2:
        return {}
    sites = {}
    for i, anchor in enumerate(anchors):
        sites.setdefault(tuple(anchor["world_pos"]), []).append(i)

    def visits():
        start = tuple(anchors[0]["world_pos"])
        departed = False
        for frame, p in enumerate(positions):
            departed |= math.dist(p, start) > _RADII.get(anchors[0].get("anchor_type"), 1.)
            site = min(sites, key=lambda s: math.dist(p, s))
            if departed or site != start:
                yield site, frame, p

    # Prefer the longest ordered match, then earlier route indices and frames.
    def rank(path):
        return -len(path), path

    best = {0: ()}
    for site, group in groupby(visits(), lambda hit: hit[0]):
        visit = list(group)
        update = {}
        for i in sites[site]:
            if i == 0:
                continue
            radius = _RADII.get(anchors[i].get("anchor_type"), 1.)
            hits = []
            for _, t, p in visit:
                d = math.dist(site, p)
                if i == len(anchors)-1:
                    hit = d <= .75
                else:
                    hit = abs(p[1]-site[1]) <= .75 and math.dist(_xz(p), _xz(site)) <= radius
                if hit:
                    hits.append((d, t))
            if hits:
                prefix = min((path for j, path in best.items() if j < i), key=rank)
                candidate = prefix + ((i, min(hits)[1]),)
                if i not in best or rank(candidate) < rank(best[i]):
                    update[i] = candidate
        best.update(update)
    return {frame: i for i, frame in min(best.values(), key=rank) if i < len(anchors)-1}


def _clip(a, b, low, high):
    """Parameter range of a + t (b-a) inside a rectangle, clipped to [0, 1]."""
    left, right = 0., 1.
    for x, y, lo, hi in zip(a, b, low, high):
        if x == y:
            if not lo <= x <= hi:
                return 0., 0.
        else:
            u, v = sorted(((lo-x)/(y-x), (hi-x)/(y-x)))
            left, right = max(left, u), min(right, v)
    return left, max(left, right)


def _spans(a, b, road, width):
    if width == "auto" and road.get("cells_xz"):
        # Use the actual paved blocks. Intervals may overlap on shared edges.
        return [_clip(a, b, (x, z), (x+1, z+1)) for x, z in road["cells_xz"]]
    if width == "auto" and road.get("bbox_xz") and road.get("axis") != "diag":
        box = road["bbox_xz"]
        # bbox_xz indexes the first and last paved blocks. Block i spans [i, i+1].
        lo, hi = _clip(a, b, box["min"], [x+1 for x in box["max"]])
        return [(lo, hi)]
    # The strip of a finite polyline is a union of rectangles and vertex disks.
    radius = (road["width"] if width == "auto" else width) / 2
    line = [_xz(p) for p in road["centerline"]]
    spans = []
    for p, q in pairwise(line):
        length = math.dist(p, q)
        if not length:
            continue
        ux, uz = (q[0]-p[0])/length, (q[1]-p[1])/length

        def local(point):
            x, z = point[0]-p[0], point[1]-p[1]
            return x*ux + z*uz, z*ux - x*uz

        spans.append(_clip(local(a), local(b), (0., -radius), (length, radius)))
    dx, dz = b[0]-a[0], b[1]-a[1]
    norm = dx*dx + dz*dz
    for x, z in line:
        center = ((x-a[0])*dx + (z-a[1])*dz) / norm
        h = radius**2 - ((x-a[0])*dz - (z-a[1])*dx)**2 / norm
        if h >= 0:
            half = math.sqrt(h/norm)
            spans.append((max(0., center-half), min(1., center+half)))
    return spans


def _fraction(a, b, road, width):
    spans = _spans(a, b, road, width)
    for branch in road.get("control_paths", ()):
        spans.extend(_spans(a, b, branch, width))
    return _covered(spans)


def _covered(spans):
    end = total = 0.
    for lo, hi in sorted(spans):
        total += max(0., hi-max(end, lo))
        end = max(end, hi)
    return min(total, 1.)


def _leg(roads, anchors, positions, width):
    switches = _switches(anchors, positions)
    inside = total = 0.
    current = 0
    for t, (a, b) in enumerate(pairwise(map(_xz, positions))):
        current = switches.get(t, current)
        length = math.dist(a, b)
        if length:
            inside += length * _fraction(a, b, roads[current], width)
            total += length
    return {"rar": inside/total if total else None, "inside": inside, "total": total}


def _entrance_paths(route, manifest, roads, anchors, width):
    """Extend only the part of a verified entrance edge between the door and pavement.

    An optional entrance can be several blocks off its assigned street. Its
    connector is part of the recorded grid path, not a new street, and must
    not extend other visits to the same segment. Never use rollout positions
    to infer the connector.
    """
    path, lengths = route.get("path_world"), route.get("edge_distances")
    if not path or not lengths or len(lengths) != len(roads):
        return
    buildings = manifest.get("buildings", ())
    if isinstance(buildings, dict):
        buildings = buildings.values()
    approaches = {(b["instance_id"], tuple(e["approach_world_pos"]))
                  for b in buildings if "instance_id" in b
                  for e in b.get("entrances", ()) if e.get("approach_world_pos")}
    for i, (a, b) in enumerate(pairwise(accumulate(lengths, initial=0))):
        road = roads[i]
        if not road.get("bbox_xz") or road.get("axis") not in ("x", "z"):
            continue
        for anchor, start, stop in ((anchors[i], a, b), (anchors[i+1], b, a)):
            if (anchor.get("source_kind") != "building" or
                    anchor.get("anchor_type") != "building_approach" or
                    (anchor.get("source_id"), tuple(path[start])) not in approaches or
                    tuple(anchor["world_pos"]) != tuple(path[start])):
                continue
            # Stop at the pavement. A fixed-width strip can be narrower than
            # the pavement. In that case follow only the same perpendicular
            # approach to the centre, never a later detour along the road.
            box = road["bbox_xz"]
            line = []
            step = 1 if stop > start else -1
            lateral = 2 if road["axis"] == "x" else 0
            for j in range(start, stop + step, step):
                p = path[j]
                if line and (line[-1][1] != p[1] or math.dist(line[-1], p) != 1):
                    break
                line.append(p)
                if all(lo <= v <= hi for lo, v, hi in zip(box["min"], _xz(p), box["max"])):
                    if width != "auto" and j != stop:
                        centre = road["centerline"][0][lateral]
                        q = path[j+step]
                        if (math.dist(p, q) == 1 and
                                abs(q[lateral]-centre) < abs(p[lateral]-centre)):
                            continue
                    if len(line) > 1:
                        branch = dict(centerline=line, width=1)
                        roads[i] = dict(road, control_paths=[*roads[i].get("control_paths", ()), branch])
                    break


def route_adherence(route, manifest, positions, *, width="auto", turnaround_frame=None):
    """Measure horizontal movement within the active reference road on each leg.

    Width is the full strip width in blocks or "auto" for the road's cell bounds.
    Positions are XYZ triples including the initial pose. For a return_to_start
    route, turnaround_frame is the actual first turnaround visit (zero-based),
    not the reference path index. An unstarted return leg is reported as None.
    """
    if width != "auto":
        if isinstance(width, bool) or not isinstance(width, (float, int)) or not math.isfinite(width) or width <= 0:
            raise ValueError("width must be 'auto' or a finite positive number")
    positions = list(positions)
    if any(len(p) != 3 or not all(map(math.isfinite, p)) for p in positions):
        raise ValueError("positions must be finite XYZ triples")
    returning = route.get("task") == "return_to_start"
    if turnaround_frame is not None and (not returning or type(turnaround_frame) is not int
                                         or not 0 <= turnaround_frame < len(positions)):
        raise ValueError("invalid turnaround frame")
    ids = route["road_segment_ids"]
    if not ids or (returning and (len(ids) % 2 or ids != ids[::-1])):
        raise ValueError("expected ordered road segments, mirrored on return")
    lookup = {s["segment_id"]: s for s in manifest["road_network"]["segments"]}
    roads = [lookup[s] for s in ids]
    # Only extend the active road, never an unrelated parallel road or another visit.
    for gate in route.get("interactions", ()):
        if "branch_index" not in gate:
            continue
        i = gate["branch_index"]
        start, end = route["path_world"][i], gate["visit"]
        edge = next(k for k, last in enumerate(accumulate(route["edge_distances"])) if i < last)
        road = roads[edge]
        branch = dict(centerline=[start, end], width=1,
                      bbox_xz={"min": list(map(min, _xz(start), _xz(end))),
                               "max": list(map(max, _xz(start), _xz(end)))})
        roads[edge] = dict(road, control_paths=[*road.get("control_paths", ()), branch])
    anchors = route.get("anchors")
    if isinstance(anchors, dict):
        anchors = [anchors[key] for key in route["anchor_ids"]]
    if anchors is None:
        anchors = [{"world_pos": route["path_world"][i]}
                   for i in accumulate(route["edge_distances"], initial=0)]
    if len(anchors) != len(ids)+1:
        raise ValueError("expected one more anchor than road segments")
    _entrance_paths(route, manifest, roads, anchors, width)
    n = len(ids)//2 if returning else len(ids)
    cut = len(positions) if turnaround_frame is None else turnaround_frame+1
    outbound = _leg(roads[:n], anchors[:n+1], positions[:cut], width)
    back = None
    if turnaround_frame is not None:
        back = _leg(roads[n:], anchors[n:], positions[turnaround_frame:], width)
    return {"outbound": outbound, "return": back}
