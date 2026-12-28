"""Identify an entrance maneuver inside a single verified road-graph edge."""

from itertools import pairwise


class AmbiguousConnector(ValueError):
    """A side entrance cannot be described using a single grounded road turn."""


def _heading(a, b):
    return b[0] - a[0], b[2] - a[2]


def entrance_turns(route, scene=None):
    """Yield (step, direction, joining, building, segment) on the outbound leg.

    Native road-graph edges may include a walk from a side door to the
    actual street. A heading change there is not a junction in the manifest.
    Only inspect typed entrance edges. Never infer turns from agent motion.
    """
    anchors = route.get("anchors")
    distances = route.get("edge_distances")
    segments = route.get("road_segment_ids")
    if not anchors or not distances or not segments:
        return
    if isinstance(anchors, dict):
        anchors = [anchors[k] for k in route["anchor_ids"]]
    n = len(distances) // 2 if route.get("task") == "return_to_start" else len(distances)
    path = route["path_world"]
    end = route.get("turnaround_index", len(path) - 1)
    for j, start, stop in ((0, 0, distances[0]), (n, end - distances[n-1], end)):
        anchor = anchors[j]
        if anchor.get("source_kind") != "building" or anchor.get("anchor_type") != "building_approach":
            continue
        sid = segments[0 if j == 0 else n-1]
        directions = [_heading(a, b) for a, b in pairwise(path[start:stop+1])]
        changes = [(i, a, b) for i, (a, b) in enumerate(pairwise(directions), start+1) if a != b]
        if scene is not None:
            # A last lateral lane adjustment would change the heading of the
            # next junction. Do not pass it off as a second street crossing.
            axis = scene.segments.get(sid, {}).get("axis")
            dx, dz = directions[-1 if j == 0 else 0]
            if (axis == "x" and dz) or (axis == "z" and dx):
                raise AmbiguousConnector("entrance approach disagrees with road heading")
        if not changes:
            continue
        if len(changes) != 1:
            raise AmbiguousConnector("multiple bends inside an entrance approach")
        i, (dx, dz), (ex, ez) = changes[0]
        if dx * ex + dz * ez or abs(dx * ez - dz * ex) != 1:
            raise AmbiguousConnector("expected a perpendicular entrance approach")
        direction = "right" if dx * ez - dz * ex > 0 else "left"
        yield i, direction, j == 0, anchor["source_id"], sid
