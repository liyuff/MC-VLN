"""Read-only geometry for one candidate, shared until it is rejected or rendered."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, is_dataclass
from functools import cached_property
from itertools import accumulate, pairwise
from math import atan2, degrees, hypot
from types import MappingProxyType

from .events import (
    JUNCTION_KINDS, NavigationEvent, Point2, Point3, Record, SceneContext,
    _anchor_lookup, _dot, _edge_ends, _kind, _node_visits, _record, _reference,
    _resolve_target, _road_heading, _road_spans, _sub, _xz,
)
from .relations import junction_slots


def _freeze(value):
    """Detach nested JSON data such as anchor positions and entrance records."""
    if value is None or isinstance(value, (str, int, float, bytes)):
        return value
    # Check common JSON containers before the abstract collection types.
    if isinstance(value, (list, tuple, Sequence)):
        return tuple(map(_freeze, value))
    if isinstance(value, (dict, Mapping)):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, set):
        return frozenset(map(_freeze, value))
    if is_dataclass(value) or hasattr(value, "__dict__"):
        return _freeze(_record(value))
    return value


def _scene_indexes(scene):
    # A legacy map can be rendered with ordinals disabled. The scene copy
    # shares its physical indexes even when the rendering mode differs.
    return scene.nodes, scene.segments, scene.buildings, scene.exits, scene.adjacency


# The path is already snapshotted in trajectory. Difficulty and landmark
# requirements are filled in after the geometry filters have run.
_GEOMETRY_FIELDS = (
    "start_anchor_id", "goal_anchor_id", "start_building_id", "goal_building_id",
    "anchor_ids", "road_segment_ids", "edge_distances", "segment_visits",
    "anchors", "anchor_visits", "start_anchor", "goal_anchor",
)


def _route_signature(route, anchors):
    if anchors is not None and (
        isinstance(anchors, (Iterator, str, bytes, bytearray)) or not isinstance(anchors, (Mapping, Sequence))
    ):
        raise TypeError("RouteContext requires a mapping or sequence of anchors. Use list(anchors) first.")
    geometry = tuple((key, _freeze(route[key])) for key in _GEOMETRY_FIELDS if key in route)
    return geometry, _freeze(anchors)


@dataclass(frozen=True, slots=True)
class JunctionSpec:
    route_index: int
    node_ids: tuple[str, ...]
    incoming_segment_id: str | None
    outgoing_segment_id: str | None
    slots: Mapping[str, str]
    turn_angle_degrees: float

    @property
    def node_id(self):
        return self.node_ids[0]


@dataclass(frozen=True)
class RouteContext:
    """Snapshot of one live candidate. Build a new one for every sampling attempt.

    A candidate's difficulty and landmark requirements may be filled in later.
    Its path and anchors must stay fixed for the lifetime of this context.
    """

    trajectory: tuple[Point3, ...]
    points_xz: tuple[Point2, ...]
    anchor_lookup: Mapping[str, Record]
    node_visits: Mapping[str, tuple[int, ...]]
    edge_ends: tuple[int, ...]
    road_spans: tuple[tuple[int, int, str], ...]
    start_target: Record
    goal_target: Record
    junction_specs: tuple[JunctionSpec, ...]
    turn_headings: Mapping[int, Point2]
    _indexes: tuple = field(repr=False, compare=False)
    _signature: tuple = field(repr=False)
    _settings: tuple

    @classmethod
    def build(cls, scene: SceneContext, route: Record, *, anchors=None, heading_window=3,
              straight_angle=30.0, legacy=False) -> RouteContext:
        # Reject one-shot anchors before _anchor_lookup can consume them.
        signature = _route_signature(route, anchors)
        trajectory = tuple(map(tuple, route["path_world"]))
        points = tuple(map(_xz, trajectory))
        lookup = _anchor_lookup(route, anchors)
        visits = _node_visits(route, points, scene, lookup)
        ends = tuple(_edge_ends(route, points, lookup))
        spans = tuple(_road_spans(route, visits, scene, ends))
        start = _resolve_target(route.get("start_anchor_id"), points[0], scene, lookup,
                                route.get("start_building_id"))
        goal = _resolve_target(route.get("goal_anchor_id"), points[-1], scene, lookup,
                               route.get("goal_building_id"))
        specs, headings = _junction_specs(points, scene, visits, spans, heading_window, straight_angle, legacy)
        return cls(trajectory, points, _freeze(lookup),
                   MappingProxyType({node: tuple(indices) for node, indices in visits.items()}),
                   ends, spans, _freeze(start), _freeze(goal), specs, MappingProxyType(headings),
                   _scene_indexes(scene), signature, (heading_window, straight_angle, legacy))

    def check_route(self, scene, route, *, anchors=None):
        """Validate geometry inputs without imposing rendering settings."""
        if (any(old is not new for old, new in zip(self._indexes, _scene_indexes(scene), strict=True))
                or self.trajectory != tuple(map(tuple, route["path_world"]))
                or self._signature != _route_signature(route, anchors)):
            raise ValueError("RouteContext does not match the scene, route geometry or anchors")

    def check(self, scene, route, *, anchors=None, heading_window=3, straight_angle=30.0, legacy=False):
        self.check_route(scene, route, anchors=anchors)
        if self._settings != (heading_window, straight_angle, legacy):
            raise ValueError("RouteContext does not match the extraction settings")

    @cached_property
    def path(self) -> tuple[Point3, ...]:
        """Keep the renderer's float coordinates, including for integer input."""
        return tuple((x, float(p[1]), z) if len(p) == 3 else tuple(map(float, p))
                     for p, (x, z) in zip(self.trajectory, self.points_xz))

    @cached_property
    def cumulative_distances(self) -> tuple[float, ...]:
        # Subtract before rounding the coordinates to floats, as path_stats did.
        steps = (hypot(b[0] - a[0], b[2] - a[2]) for a, b in pairwise(self.trajectory))
        return tuple(accumulate(steps, initial=0.0))

    def make_junction_events(self) -> list[NavigationEvent]:
        """Give each planning pass its own dictionaries and nested alias lists."""
        events = []
        for spec in self.junction_specs:
            index = spec.route_index
            sources = {"node_id": spec.node_id, "node_ids": list(spec.node_ids)}
            if spec.incoming_segment_id is not None:
                sources["incoming_segment_id"] = spec.incoming_segment_id
            if spec.outgoing_segment_id is not None:
                sources["outgoing_segment_id"] = spec.outgoing_segment_id
            events.append(NavigationEvent(
                "", "JUNCTION", index, (index, index), self.path[index],
                dict(spec.slots), sources, {"turn_angle_degrees": spec.turn_angle_degrees},
            ))
        return events


def _junction_specs(points, scene, visits, spans, heading_window, straight_angle, legacy):
    by_index = defaultdict(list)
    for node_id, indices in visits.items():
        node = scene.nodes[node_id]
        exits = () if legacy else scene.exits.get(node_id, ())
        # A bend may carry a plain connection label in an older graph.
        bend = len(exits) == 2 and any((-dx, -dz) not in exits for dx, dz in exits)
        if (_kind(node) in JUNCTION_KINDS or len(scene.adjacency.get(node_id, ())) >= 3
                or len(exits) >= 3 or bend):
            for index in indices:
                if 0 < index < len(points) - 1:
                    by_index[index].append(node_id)
    boundaries = [0] + sorted(by_index) + [len(points) - 1]
    specs = []
    turn_headings = {}
    for order, index in enumerate(boundaries[1:-1], 1):
        node_ids = sorted(by_index[index], key=lambda node_id: (-len(scene.adjacency.get(node_id, ())), node_id))
        node_id = node_ids[0]
        incoming = [span for span in spans if span[0] < index <= span[1]]
        outgoing = [span for span in spans if span[0] <= index < span[1]]
        incoming_id = max(incoming)[2] if incoming else None
        outgoing_id = min(outgoing)[2] if outgoing else None
        before = max(boundaries[order - 1], index - heading_window)
        after = min(boundaries[order + 1], index + heading_window)
        exits = () if legacy else scene.exits.get(node_id, ())
        if exits:
            before, after = index - 1, index + 1
        point = points[index]
        a = _road_heading(scene, incoming_id, node_id, True, point) or _sub(point, points[before])
        b = _road_heading(scene, outgoing_id, node_id, False, point) or _sub(points[after], point)
        angle = degrees(atan2(a[0] * b[1] - a[1] * b[0], _dot(a, b)))
        direction = "straight" if abs(angle) <= straight_angle else "right" if angle > 0 else "left"
        if direction != "straight":
            turn_headings[index] = a
        slots = {"direction": direction,
                 "junction_ref": _reference(scene.nodes[node_id], "junction_ref", "the next intersection")}
        if not legacy:
            slots.update(junction_slots(exits, a, b) or {"junction_kind": "junction"})
            incoming_diag = scene.segments.get(incoming_id, {}).get("axis") == "diag"
            outgoing_diag = scene.segments.get(outgoing_id, {}).get("axis") == "diag"
            if incoming_diag != outgoing_diag:
                slots["diagonal_transition"] = "enter" if outgoing_diag else "exit"
        specs.append(JunctionSpec(index, tuple(node_ids), incoming_id, outgoing_id,
                                  MappingProxyType(slots), angle))
    return tuple(specs), turn_headings
