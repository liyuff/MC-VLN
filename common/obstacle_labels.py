"""Shared obstacle geometry for planning, instruction generation and validation."""

from copy import deepcopy
from hashlib import sha256
import json

from .navigation import NavigationGeometry, crossing_rows
from world_generation.obstacles import CLEARANCE, gap_offsets, verify_obstacles


def _lanes(obstacle, geometry, segment):
    """Check straight approaches and side lanes against the declared road and occupancy."""
    dx, dz = (1, 0) if obstacle["axis"] == "x" else (0, 1)
    if geometry is None:  # Minimal in-memory language fixtures have no world bounds.
        return set() if obstacle["kind"] == "jump" else {(dz, -dx), (-dz, dx)}
    ox, _, oz = geometry.origin
    x, _, z = obstacle["center"]
    box = segment["bbox_xz"]
    (x0, z0), (x1, z1) = box["min"], box["max"]

    def clear(a, b):
        return x0 <= a <= x1 and z0 <= b <= z1 and geometry.is_clear((a-ox, b-oz))

    offsets = gap_offsets(obstacle)
    occupied = ((x+dx*t+dz*s, z+dz*t+dx*s) for t in offsets for s in (-1, 0, 1)) if offsets else (
        (a, b) for a, _, b in obstacle["blocks"])
    if any(not (x0 <= a <= x1 and z0 <= b <= z1) for a, b in occupied):
        raise ValueError(f"{obstacle['obstacle_id']}: obstacle outside its road")
    if any(not clear(x + dx*t, z + dz*t) for t in range(-CLEARANCE, CLEARANCE + 1)
           if t and t not in offsets):
        raise ValueError(f"{obstacle['obstacle_id']}: obstructed approach or landing")
    if obstacle["kind"] == "jump":
        return set()
    return {(sx, sz) for sx, sz in ((dz, -dx), (-dz, dx))
            if all(clear(x + sx + dx*t, z + sz + dz*t) for t in range(-4, 5))}


class ObstacleIndex:
    """Index fixed sites once per world. Only validated centers can be virtual steps."""

    def __init__(self, manifest, geometry=None):
        roads = manifest.get("road_network", {})
        if geometry is None and roads.get("obstacles") and "bounds" in manifest.get("world", {}):
            geometry = NavigationGeometry(manifest)
        sites = geometry.sites if geometry is not None else verify_obstacles(roads)
        self.centers = {tuple(o["center"]): o for o in sites}
        segments = {s["segment_id"]: s for s in roads["segments"]} if sites else {}
        self.lanes = {o["obstacle_id"]: _lanes(o, geometry, segments[o["road_segment_id"]])
                      for o in sites}
        # An offset centerline must not silently hide a crossing from the labels.
        self.sections = {}
        for site in sites:
            for x, y, z in crossing_rows(site):
                for offset in (-1, 0, 1):
                    point = (x, y, z + offset) if site["axis"] == "x" else (x + offset, y, z)
                    self.sections[point] = site

    def sides(self, obstacle, dx, dz):
        lanes = self.lanes[obstacle["obstacle_id"]]
        return [side for side, offset in (("left", (dz, -dx)), ("right", (-dz, dx)))
                if offset in lanes]

    def edge_encounters(self, path, segment, start=0):
        """Use the same geometry for directed search edges and saved routes."""
        for i, point in enumerate(path):
            obstacle = self.sections.get(tuple(point))
            if obstacle is None:
                continue
            if gap_offsets(obstacle) and tuple(point) != tuple(obstacle["center"]):
                # All extra rows are adjacent to the anchor. Never accept a path
                # starting or turning inside a gap, or count a second encounter.
                if (not i or i+1 == len(path)
                        or obstacle["center"] not in (path[i-1], path[i+1])):
                    raise ValueError("Incomplete or off-center gap crossing")
                continue
            if (segment != obstacle["road_segment_id"] or i < CLEARANCE
                    or len(path) - 1 - i < CLEARANCE):
                raise ValueError("Obstacle is on the wrong road or too close to a turn")
            x, y, z = obstacle["center"]
            dx, dz = path[i + 1][0] - x, path[i + 1][2] - z
            if (abs(dx) + abs(dz) != 1 or (dx != 0) != (obstacle["axis"] == "x")
                    or any(path[i + t] != [x + t*dx, y, z + t*dz]
                           for t in range(-CLEARANCE, CLEARANCE + 1))):
                raise ValueError("Obstacle requires a straight approach and exit")
            yield dict(obstacle, path_index=start + i, direction=[dx, dz])

    def encounters(self, route):
        """Recover every physical encounter in path order, including the return leg."""
        if not self.centers:
            return
        path = route["path_world"]
        distances, segments = route["edge_distances"], route["road_segment_ids"]
        if (len(distances) != len(segments) or any(type(n) is not int or n <= 0 for n in distances)
                or sum(distances) != len(path) - 1):
            raise ValueError("Obstacle path and road edges disagree")
        start = 0
        for segment, length in zip(segments, distances):
            yield from self.edge_encounters(path[start:start + length + 1], segment, start)
            start += length

    def annotate(self, route, bypass_side):
        labels = []
        for event in self.encounters(route):
            side = reference = None
            if event["kind"] == "bypass":
                options = self.sides(event, *event["direction"])
                if not options or (bypass_side not in ("either", "random") and bypass_side not in options):
                    raise ValueError("Requested bypass lane unavailable")
                side = bypass_side
                if side == "random":
                    key = [route["seed"], route["route_id"], event["obstacle_id"]]
                    digest = sha256(json.dumps(key).encode()).digest()
                    side = options[int.from_bytes(digest[:8], "big") % len(options)]
                reference = options[0] if side == "either" else side
            labels.append(dict(event, side=side, reference_side=reference))
        if labels:
            route["obstacles"] = labels


def mirror_obstacles(obstacles, turnaround):
    """Retracing uses the same physical lane, seen from the opposite heading."""
    reverse = {"left": "right", "right": "left", "either": "either", None: None}
    result = deepcopy(obstacles)
    for obstacle in reversed(obstacles):
        item = deepcopy(obstacle)
        item["path_index"] = 2 * turnaround - obstacle["path_index"]
        item["direction"] = [-d for d in obstacle["direction"]]
        for field in ("side", "reference_side"):
            item[field] = reverse[obstacle[field]]
        result.append(item)
    return result


def validate_obstacles(route, index):
    """Check completeness, world data, approach direction and physical lane feasibility."""
    try:
        events = list(index.encounters(route))
        labels = route.get("obstacles", [])
        if not isinstance(labels, list) or len(events) != len(labels):
            raise ValueError("Route obstacle count does not match the world path")
        for event, label in zip(events, labels):
            if (not isinstance(label, dict) or type(label.get("path_index")) is not int
                    or any(label.get(k) != v for k, v in event.items())
                    or any(k in label and k not in event for k in ("template_id", "block_states"))
                    or any(type(v) is not int for v in label["direction"] + label["center"])
                    or any(type(v) is not int for point in label["blocks"] for v in point)):
                raise ValueError("Route obstacle label disagrees with the world or path")
            side, reference = label["side"], label["reference_side"]
            if event["kind"] == "jump":
                if side is not None or reference is not None:
                    raise ValueError("Jump obstacles have no bypass side")
            elif (reference not in index.sides(event, *event["direction"])
                  or side not in ("either", reference)):
                raise ValueError("Invalid bypass side or unavailable reference lane")
        if labels and route.get("task") == "return_to_start":
            turn = route["turnaround_index"]
            if (type(turn) is not int or turn * 2 != len(route["path_world"]) - 1
                    or labels != mirror_obstacles(labels[:len(labels) // 2], turn)):
                raise ValueError("Return obstacle labels must retrace the same physical lanes")
    except (AttributeError, TypeError, KeyError, IndexError) as exc:
        raise ValueError("Malformed obstacle data") from exc
