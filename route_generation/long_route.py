"""在特征锚点图上生成并验收完整长距离路线。"""

from collections import Counter, defaultdict, deque
from collections.abc import Iterator
from dataclasses import dataclass, fields, replace
from functools import lru_cache
import hashlib
import heapq
import json
from math import sqrt
from pathlib import Path
import random
from typing import Any

from .anchors import Anchor
from .ordinals import approach_prefixes, ordinal_opportunity, side_approaches
from .config import RouteConfig
from .diversity import diversify
from .dynamic import dynamic_encounters
from .road_graph import RoadEdge, RoadGraph

from common.interactions import annotate, limits
from instruction.decisions import LandmarkDecisions, unmet_requirement
from instruction.config import VISIBILITY_DEFAULTS
from instruction.landmarks import LandmarkPlanner
from common.world_context import WorldContext
from common.navigation import NavigationGeometry
from common.obstacle_labels import ObstacleIndex
from common.route_batches import reserve_output
from world_generation.trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE


Point = tuple[int, int]


@dataclass
class RouteGenerationResult:
    """批量路线生成结果。"""

    routes: list[dict]
    report: dict
    routes_path: Path
    report_path: Path


def _load_inputs(config: RouteConfig) -> tuple[NavigationGeometry, dict]:
    """只读取世界生成阶段验收过的清单。"""
    manifest = json.loads(config.manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain a JSON object")
    geometry = NavigationGeometry(manifest)
    if (config.world_id != config.manifest_path.parent.resolve().name
            or tuple(config.origin) != geometry.origin or config.feet_y != geometry.origin[1]):
        raise ValueError("Manifest world ID, origin or feet height mismatch")
    return geometry, manifest


def _edge_path(
    edge: RoadEdge,
    from_anchor_id: str,
    graph: RoadGraph,
) -> tuple[Point, ...] | None:
    """获取边的有向网格路径，并验证端点、距离和局部连续性。"""
    try:
        path = edge.path_from(from_anchor_id)
    except (AttributeError, ValueError):
        return None

    if len(path) < 2:
        return None

    start_anchor = graph.anchors.get(from_anchor_id)
    to_anchor = graph.anchors.get(edge.other(from_anchor_id))

    if start_anchor is None or to_anchor is None:
        return None

    if start_anchor.grid_pos is None or to_anchor.grid_pos is None:
        return None

    if path[0] != start_anchor.grid_pos or path[-1] != to_anchor.grid_pos:
        return None

    if edge.distance != len(path) - 1:
        return None

    if len(set(path)) != len(path):
        return None

    # 边的内部路径不能穿过其他锚点，否则锚点图会漏记实际经过的特征点。
    endpoint_ids = {from_anchor_id, edge.other(from_anchor_id)}
    interior = set(path[1:-1])
    for anchor_id, anchor in graph.anchors.items():
        if anchor_id not in endpoint_ids and anchor.grid_pos in interior:
            return None

    for a, b in zip(path, path[1:]):
        dx, dz = abs(a[0] - b[0]), abs(a[1] - b[1])
        if (edge.diagonal and (dx, dz) != (1, 1)) or (not edge.diagonal and dx + dz != 1):
            return None
    if edge.diagonal:
        # A zigzag cannot claim the length or maneuver of a single straight diagonal.
        if any(abs(path[-1][k]-path[0][k]) != edge.distance for k in (0, 1)):
            return None

    return path


# A junction may span several short road segments. Inspect actual moves,
# including bends *inside* edges, rather than counting anchors as turns.
_MIN_START_T_DISTANCE = 6
_JUNCTION_SPAN = 16
_LOCAL_STEPS = 64
Turn = tuple[int, Point]


def _turns(points, offset: int = 0) -> list[Turn]:
    return [(i, b) for i, (a, b, c) in enumerate(zip(points, points[1:], points[2:]), offset + 1)
            if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1])]


def _short_start_t(path: list[Point], exits: dict[Point, frozenset]) -> bool:
    """Check only the first turn on the initial straight, excluding the goal."""
    turns = _turns(path[:_MIN_START_T_DISTANCE + 1])
    if not turns:
        return False
    i, (x, z) = turns[0]
    dx, dz = x - path[i-1][0], z - path[i-1][1]
    # A head-on T has exactly the approach and two perpendicular exits.
    if abs(dx) + abs(dz) != 1 or exits.get((x, z)) != {(-dx, -dz), (-dz, dx), (dz, -dx)}:
        return False
    return (path[i+1][0] - x, path[i+1][1] - z) in {(-dz, dx), (dz, -dx)}


def _sharp_turn(a: Point, b: Point, c: Point) -> bool:
    """Negative dot product means a 135° turn or a reversal on this grid."""
    return (b[0]-a[0]) * (c[0]-b[0]) + (b[1]-a[1]) * (c[1]-b[1]) < 0


def _minimum_diagonals(graph: RoadGraph, config: RouteConfig) -> int:
    if config.min_diagonal_segments is not None:
        return config.min_diagonal_segments
    return int(graph.diagonal_map and config.max_diagonal_segments > 0)


def _turn_issue(turns: list[Turn], gap: int) -> str | None:
    for i in range(1, len(turns)):
        if turns[i][0] - turns[i-1][0] < gap:
            return "turns_too_close"
        if i >= 2:
            xs, zs = zip(*(point for _, point in turns[i-2:i+1]))
            if max(xs) - min(xs) <= _JUNCTION_SPAN and max(zs) - min(zs) <= _JUNCTION_SPAN:
                return "too_many_junction_turns"
    return None


class _RoadIndex:
    """缓存符合路网和障碍约束的有向路径。局部绕行始终与未屏蔽已走路段的原图比较。"""

    def __init__(self, graph: RoadGraph, geometry: NavigationGeometry,
                 obstacles: ObstacleIndex | None = None, config: RouteConfig | None = None,
                 scene=None, dynamic=()):
        # A road index belongs to a single immutable world. Replay from disk
        # builds a fresh index and never consults this batch's walkability cache.
        self.geometry = geometry
        self.allows_step = lru_cache(maxsize=8192)(geometry.allows_step)
        self.zero_bounds = dict.fromkeys(graph.anchors, 0)
        self.dynamic = dynamic
        self.dynamic_arcs = set()
        self.ordinal = bool(scene and scene.ordinal_mode == "on")
        self.approaches = approach_prefixes(scene, graph) if self.ordinal else ()
        self.blocked_goals = set()
        if scene:
            blocked = {bid for bid, b in scene.buildings.items()
                       if not b.get("navigation", {}).get("can_be_destination", True)}
            for aid, anchor in graph.anchors.items():
                bid = (anchor.source_id if anchor.source_kind == "building"
                       else scene.nodes.get(anchor.source_id, {}).get("building_id"))
                if bid in blocked:
                    self.blocked_goals.add(aid)
        centers = {(s["center"][0]-config.origin[0], s["center"][2]-config.origin[2]) for s in dynamic}
        self.exits = {a.grid_pos: scene.exits[a.source_id] for a in graph.anchors.values()
                      if a.source_kind == "road_node" and a.source_id in scene.exits} if scene else {}
        self.obstacles = obstacles
        self.crossings = {}
        self.crossing_lengths = {}
        self.diagonals = []
        self.unavailable = set()
        self.adj = {key: [] for key in graph.anchors}
        for key in self.adj:
            for other, edge in graph.neighbors(key):
                if not edge.walkable or edge.distance < 1:
                    continue
                path = _edge_path(edge, key, graph)
                if not path or not all(self.allows_step(p) for p in path):
                    continue
                if obstacles and obstacles.centers:
                    # A connector can share a road ID without crossing its center.
                    ox, y, oz = config.origin
                    if getattr(geometry, "pavement", None):
                        world = [[x+ox, geometry.feet_at(x+ox, z+oz), z+oz] for x, z in path]
                    else:
                        world = [[x + ox, y, z + oz] for x, z in path]
                    try:
                        sites = list(obstacles.edge_encounters(world, edge.road_segment_id))
                    except ValueError:
                        continue
                    if sites:
                        site, = sites  # The manifest allows one obstacle per segment.
                        arc = (key, other, edge.road_segment_id)
                        sides = obstacles.sides(site, *site["direction"])
                        if site["kind"] == "bypass" and not sides:
                            continue
                        # Distance bounds use both directions. Apply the requested
                        # side relative to the actual heading in the DFS.
                        if (sides and config.bypass_side in ("left", "right")
                                and config.bypass_side not in sides):
                            self.unavailable.add(arc)
                        else:
                            self.crossings[arc] = site["kind"]
                            shortest = self.crossing_lengths.get(edge.road_segment_id, edge.distance)
                            self.crossing_lengths[edge.road_segment_id] = min(shortest, edge.distance)
                if centers and not centers.isdisjoint(path):
                    self.dynamic_arcs.add((key, other, edge.road_segment_id))
                if edge.diagonal:
                    self.diagonals.append((key, other, edge))
                self.adj[key].append((other, edge, path))
        self._bounds: dict[str, tuple[dict[str, float], dict[str, int]]] = {}

    def bounds(self, goal: str) -> tuple[dict[str, float], dict[str, int]]:
        """按实际长度计算最短距离，另算最少边数，作为 DFS 的乐观下界。"""
        if goal in self._bounds:
            return self._bounds[goal]
        distance = {goal: 0}
        heap = [(0, goal)]
        while heap:
            dist, current = heapq.heappop(heap)
            if dist != distance[current]:
                continue
            for neighbor, edge, _ in self.adj[current]:
                new_dist = dist + edge.length_blocks
                if new_dist < distance.get(neighbor, float("inf")):
                    distance[neighbor] = new_dist
                    heapq.heappush(heap, (new_dist, neighbor))

        hops = {goal: 0}
        queue = deque([goal])
        while queue:
            current = queue.popleft()
            for neighbor, _, _ in self.adj[current]:
                if neighbor not in hops:
                    hops[neighbor] = hops[current] + 1
                    queue.append(neighbor)

        self._bounds[goal] = distance, hops
        return distance, hops

    def local_detour(self, visits: list[tuple[str, float]], end: str, step: float, limit: float) -> bool:
        """检查以新锚点结尾的每个局部子路径，不对长途任务施加全局最短路限制。"""
        distances, _ = self.bounds(end)
        for anchor, earlier in reversed(visits):
            length = step - earlier
            if length > _LOCAL_STEPS:
                break
            if length > limit * distances[anchor] + 1e-9:
                return True
        return False


def _iter_anchor_paths(
    graph: RoadGraph,
    geometry: NavigationGeometry,
    start: str,
    goal: str | None,
    config: RouteConfig,
    rng: random.Random,
    max_states: int,
    index: _RoadIndex | None = None,
    prefix_anchors: tuple[str, ...] = (),
    rows: dict[str, list[tuple[str, ...]]] | None = None,
) -> Iterator[tuple[list[str], list[RoadEdge], list[tuple[Point, ...]]]]:
    """Search a fixed pair, or enumerate endpoints after passing an ordinal row."""
    start_pos = graph.anchors[start].grid_pos
    if start_pos is None or (goal is not None and graph.anchors[goal].grid_pos is None):
        return

    index = index or _RoadIndex(graph, geometry)
    if goal is None:
        # For an open endpoint the remaining distance and hops can both be zero.
        distances = hops = index.zero_bounds
    else:
        distances, hops = index.bounds(goal)
    if start not in distances or distances[start] > config.max_steps:
        return
    normal = config.route_mode == "normal"
    minimum_diagonals = _minimum_diagonals(graph, config)
    # Optimistic lower bound via either endpoint of each required diagonal.
    via = [(index.bounds(a)[0], edge.length_blocks + distances[b])
           for a, b, edge in index.diagonals if minimum_diagonals and b in distances]
    detour_threshold = distances[start] * config.max_local_detour
    if not normal and config.max_steps <= detour_threshold:
        return

    visits = [(start, 0)]
    path_edges: list[RoadEdge] = []
    edge_paths: list[tuple[Point, ...]] = []
    used_anchors = {start}
    used_grid = {start_pos}
    encountered = []
    shortest_crossing = min(index.crossing_lengths.values(), default=config.max_steps + 1)
    state_count = 0

    def dfs(current: str, used_steps: int, last_turns: list[Turn], diagonal_count: int,
            dynamic_count=0, passed=False):
        nonlocal state_count
        if state_count >= max_states:
            return
        state_count += 1
        length = visits[-1][1]
        if diagonal_count < minimum_diagonals and not any(
                length + to_a.get(current, float("inf")) + rest <= config.max_steps
                for to_a, rest in via):
            return

        if rows and not passed and current in rows:
            passed = any(len(visits) >= len(row) and
                         all(a == b[0] for a, b in zip(row, visits[-len(row):]))
                         for row in rows[current])
        open_goal = (goal is None and (passed or not rows) and current not in index.blocked_goals
                     and path_edges and not path_edges[-1].diagonal)
        if current == goal or open_goal:
            if (config.min_steps <= used_steps <= config.max_steps
                    and diagonal_count >= minimum_diagonals
                    and config.min_anchors <= len(visits) <= config.max_anchors
                    and len(encountered) >= config.min_obstacles
                    and dynamic_count >= config.min_dynamic_obstacles
                    and all(kind in encountered for kind in config.required_obstacles)
                    and (normal or length > detour_threshold)):
                yield [key for key, _ in visits], list(path_edges), list(edge_paths)
            if goal is not None:
                return
        if len(visits) >= config.max_anchors:
            return
        if len(visits) + config.min_dynamic_obstacles - dynamic_count > config.max_anchors:
            return
        if config.min_obstacles or config.required_obstacles:
            # Optimistic lower bound: one remaining obstacle per edge.
            needed = max(config.min_obstacles - len(encountered),
                         sum(kind not in encountered for kind in config.required_obstacles))
            if (length + needed * shortest_crossing > config.max_steps
                    or len(visits) + needed > config.max_anchors
                    or (config.max_obstacles is not None and len(encountered) + needed > config.max_obstacles)):
                return

        options = []
        for next_id, edge, segment in index.adj[current]:
            if len(visits) < len(prefix_anchors) and next_id != prefix_anchors[len(visits)]:
                continue
            if config.no_revisit_anchors and next_id in used_anchors:
                continue
            if config.no_revisit_grid and not used_grid.isdisjoint(segment[1:]):
                continue
            if edge.diagonal and (not path_edges or next_id == goal or path_edges[-1].diagonal
                                  or diagonal_count >= config.max_diagonal_segments):
                # A diagonal is a complete maneuver, with a 45° entry and exit.
                continue
            if (graph.diagonal_map and edge_paths
                    and _sharp_turn(edge_paths[-1][-2], segment[0], segment[1])):
                continue
            new_length = length + edge.length_blocks
            if new_length + distances[next_id] > config.max_steps:
                continue
            if len(visits) + 1 + hops[next_id] > config.max_anchors:
                continue
            kind = None
            if index.crossings or index.unavailable:
                arc = (current, next_id, edge.road_segment_id)
                if arc in index.unavailable:
                    continue
                kind = index.crossings.get(arc)
                if kind and config.max_obstacles is not None and len(encountered) >= config.max_obstacles:
                    continue

            turns = last_turns
            bends_here = False
            if normal:
                # Include the previous step so a bend at the joint is counted once.
                prefix = edge_paths[-1][-2:-1] if edge_paths else ()
                added = _turns(prefix + segment, used_steps - len(prefix))
                turns = last_turns + added
                if _turn_issue(turns, config.min_turn_gap):
                    continue
                if index.local_detour(visits, next_id, new_length, config.max_local_detour):
                    continue
                bends_here = bool(added and added[0][0] == used_steps)
            options.append((bends_here, next_id, edge, segment, turns[-2:], kind))

        rng.shuffle(options)
        if normal and len(options) > 1 and rng.random() < 0.7:
            options.sort(key=lambda option: option[0])
        if diagonal_count < minimum_diagonals:
            options.sort(key=lambda option: not option[2].diagonal)
        if dynamic_count < config.min_dynamic_obstacles:
            options.sort(key=lambda option: (current, option[1], option[2].road_segment_id) not in index.dynamic_arcs)

        for _, next_id, edge, segment, turns, kind in options:
            visits.append((next_id, length + edge.length_blocks))
            path_edges.append(edge)
            edge_paths.append(segment)
            if config.no_revisit_anchors:
                used_anchors.add(next_id)
            if config.no_revisit_grid:
                used_grid.update(segment[1:])
            if kind:
                encountered.append(kind)
            crossed = (current, next_id, edge.road_segment_id) in index.dynamic_arcs
            yield from dfs(next_id, used_steps + edge.distance, turns, diagonal_count + edge.diagonal,
                           dynamic_count + crossed, passed)
            if kind:
                encountered.pop()
            visits.pop()
            path_edges.pop()
            edge_paths.pop()
            if config.no_revisit_anchors:
                used_anchors.remove(next_id)
            if config.no_revisit_grid:
                used_grid.difference_update(segment[1:])
            if state_count >= max_states:
                break
        return

    yield from dfs(start, 0, [], 0)


def _search_anchor_path(*args, **kwargs):
    return next(_iter_anchor_paths(*args, **kwargs), None)


def _guided_paths(graph, geometry, config, index, rng):
    """Rotate starts before revisiting an endpoint on the same search tree."""
    rows = defaultdict(list)
    for prefix in index.approaches:
        rows[prefix[-1]].append(prefix)
    starts = sorted(graph.anchors)
    rng.shuffle(starts)
    active = deque(_iter_anchor_paths(
        graph, geometry, start, None, config, random.Random(rng.randrange(2**32)),
        config.max_search_states, index, rows=rows) for start in starts)
    while active:
        search = active.popleft()
        path = next(search, None)
        if path is not None:
            active.append(search)
        yield (rng.randrange(2**32) if path is not None else None), path


def _expand_path(
    anchor_ids: list[str],
    edge_paths: list[tuple[Point, ...]],
) -> list[Point] | None:
    if not anchor_ids or len(anchor_ids) != len(edge_paths) + 1:
        return None

    path = []
    for i, segment in enumerate(edge_paths):
        if not segment:
            return None

        if segment[0] == segment[-1]:
            return None

        if i == 0:
            path.extend(segment)
        else:
            if path[-1] != segment[0]:
                return None
            path.extend(segment[1:])

    return path


def _validate_route(
    anchor_ids: list[str],
    path_grid: list[Point],
    graph: RoadGraph,
    geometry: NavigationGeometry,
    config: RouteConfig,
    index: _RoadIndex | None = None,
) -> str | None:
    if len(anchor_ids) < config.min_anchors or len(anchor_ids) > config.max_anchors:
        return "anchor_count_out_of_range"

    if len(path_grid) < 2:
        return "path_too_short"

    num_steps = len(path_grid) - 1
    if not config.min_steps <= num_steps <= config.max_steps:
        return "step_count_out_of_range"

    if config.no_revisit_anchors and len(anchor_ids) != len(set(anchor_ids)):
        return "repeated_anchor"

    if config.no_revisit_grid and len(path_grid) != len(set(path_grid)):
        return "repeated_grid_position"

    allows_step = index.allows_step if index is not None and index.geometry is geometry else geometry.allows_step
    for point in path_grid:
        if not geometry.in_bounds(point):
            return "grid_position_out_of_bounds"
        if not allows_step(point):
            return "grid_position_not_walkable"

    lengths = [0]
    for a, b in zip(path_grid, path_grid[1:]):
        dx, dz = abs(a[0]-b[0]), abs(a[1]-b[1])
        if max(dx, dz) != 1 or (dx and dz and not graph.diagonal_map):
            return "non_adjacent_grid_move"
        lengths.append(lengths[-1] + (sqrt(2) if dx and dz else 1))
    if lengths[-1] > config.max_steps:
        return "length_blocks_out_of_range"
    if graph.diagonal_map and any(_sharp_turn(a, b, c) for a, b, c in zip(path_grid, path_grid[1:], path_grid[2:])):
        return "sharp_diagonal_turn"

    for anchor_id in anchor_ids:
        anchor = graph.anchors.get(anchor_id)
        if anchor is None or anchor.grid_pos is None:
            return "missing_anchor_position"

    # 检查锚点是否按序出现在完整轨迹中。
    index = index or _RoadIndex(graph, geometry)
    if _short_start_t(path_grid, index.exits):
        return "start_t_junction_too_close"
    visits = []
    cursor = 0
    previous_index = 0
    diagonal_count = 0
    previous_diagonal = False
    for anchor_id in anchor_ids:
        target = graph.anchors[anchor_id].grid_pos
        while cursor < len(path_grid) and path_grid[cursor] != target:
            cursor += 1
        if cursor == len(path_grid):
            return "anchor_order_mismatch"
        if graph.diagonal_map and visits:
            # Only a complete, verified diagonal edge permits a simultaneous X/Z step.
            segment = tuple(path_grid[previous_index:cursor+1])
            match = next((edge for other, edge, path in index.adj[visits[-1][0]]
                          if other == anchor_id and path == segment), None)
            if match is None:
                return "unverified_diagonal_path"
            if match.diagonal:
                if previous_diagonal or previous_index == 0 or cursor == num_steps:
                    return "incomplete_diagonal_turn"
                diagonal_count += 1
            previous_diagonal = match.diagonal
        if config.route_mode == "normal" and index.local_detour(
                visits, anchor_id, lengths[cursor], config.max_local_detour):
            return "excessive_local_detour"
        visits.append((anchor_id, lengths[cursor]))
        previous_index = cursor
        cursor += 1

    if not _minimum_diagonals(graph, config) <= diagonal_count <= config.max_diagonal_segments:
        return "diagonal_count_out_of_range"

    if config.route_mode == "normal":
        return _turn_issue(_turns(path_grid), config.min_turn_gap)
    shortest, _ = index.bounds(anchor_ids[-1])
    if lengths[-1] <= config.max_local_detour * shortest[anchor_ids[0]]:
        return "detour_too_short"
    return None


def _make_route_record(
    route_id: str,
    route_seed: int,
    anchor_ids: list[str],
    edges: list[RoadEdge],
    edge_paths: list[tuple[Point, ...]],
    graph: RoadGraph,
    geometry: NavigationGeometry,
    config: RouteConfig,
    index: _RoadIndex | None = None,
) -> tuple[dict | None, str | None]:
    path_grid = _expand_path(anchor_ids, edge_paths)
    if path_grid is None:
        return None, "path_expansion_failed"

    reason = _validate_route(anchor_ids, path_grid, graph, geometry, config, index)
    if reason is not None:
        return None, reason

    ox, _, oz = config.origin
    if getattr(geometry, "pavement", None):
        path_world = [[x+ox, geometry.feet_at(x+ox, z+oz), z+oz] for x, z in path_grid]
    else:
        path_world = [[x + ox, config.feet_y, z + oz] for x, z in path_grid]

    anchor_records = []
    for anchor_id in anchor_ids:
        anchor = graph.anchors[anchor_id]
        anchor_records.append({
            "anchor_id": anchor.anchor_id,
            "anchor_type": anchor.anchor_type,
            "source_id": anchor.source_id,
            "source_kind": anchor.source_kind,
            "world_pos": list(anchor.world_pos),
            "grid_pos": list(anchor.grid_pos),
        })

    route = {
        "route_id": route_id,
        "route_mode": config.route_mode,
        "world_id": config.world_id,
        "seed": route_seed,
        "start_anchor_id": anchor_ids[0],
        "goal_anchor_id": anchor_ids[-1],
        "anchor_ids": anchor_ids,
        "anchors": anchor_records,
        "road_segment_ids": [edge.road_segment_id for edge in edges],
        "edge_distances": [edge.distance for edge in edges],
        "path_grid": [list(point) for point in path_grid],
        "path_world": path_world,
        "num_steps": len(path_grid) - 1,
    }
    if graph.diagonal_map:
        route.update(length_blocks=sum(edge.length_blocks for edge in edges),
                     diagonal_segments=sum(edge.diagonal for edge in edges))

    if index and index.obstacles:
        try:
            index.obstacles.annotate(route, config.bypass_side)
        except ValueError:
            return None, "invalid_obstacle_crossing"
    if index and index.dynamic:
        try:
            items = dynamic_encounters(route, index.dynamic)
        except ValueError:
            return None, "invalid_dynamic_crossing"
        if len(items) < config.min_dynamic_obstacles:
            return None, "dynamic_obstacle_count"
        if items:
            route["dynamic_obstacles"] = items
    problem = annotate(route, config, getattr(geometry, "interactions", ()),
                       max_trigger_distance=getattr(geometry, "max_trigger_distance", DEFAULT_MAX_TRIGGER_DISTANCE))
    if problem:
        return None, problem
    if "reference_path_world" in route:
        # Main-road indices stay stable, but the budget includes the round trip to the trigger.
        extra = len(route["reference_path_world"]) - len(path_world)
        if route.get("length_blocks", route["num_steps"]) + extra > config.max_steps:
            return None, "control_detour_exceeds_length_budget"
    return route, None


def _route_key(route):
    return tuple(route["anchor_ids"]), tuple(map(tuple, route["path_grid"]))


def _generate_one_route(
    graph: RoadGraph,
    geometry: NavigationGeometry,
    config: RouteConfig,
    rng: random.Random,
    route_index: int,
    seen_routes: set[tuple],
    index: _RoadIndex,
    landmarks: LandmarkDecisions | None,
    requirements: dict[str, int],
    accept=None,
    branches=(),
    guided=None,
    guided_after=0,
) -> tuple[dict | None, Counter]:
    """随机采样起终点并搜索一条满足约束的完整路线。"""
    failures = Counter()
    anchor_ids = sorted(graph.anchors)

    if len(anchor_ids) < config.min_anchors:
        failures["not_enough_valid_anchors"] += 1
        return None, failures

    if not graph.edges:
        failures["empty_road_graph"] += 1
        return None, failures

    needed = _minimum_diagonals(graph, config)
    diagonal_steps = {edge.road_segment_id: edge.distance for _, _, edge in index.diagonals}
    if len(diagonal_steps) < needed:
        failures["diagonal_constraints_unavailable"] += 1
        return None, failures
    # A diagonal step consumes one index but sqrt(2) blocks of the length budget.
    if needed and config.min_steps + needed * min(diagonal_steps.values()) * (sqrt(2)-1) > config.max_steps:
        failures["diagonal_length_budget_too_small"] += 1
        return None, failures

    if config.min_dynamic_obstacles > len(index.dynamic):
        failures["dynamic_obstacle_constraints_unavailable"] += 1
        return None, failures
    gates = getattr(geometry, "interactions", ())
    if (limits(config, gates)[0] > len(gates) or
            not set(config.required_interactions).issubset({g["kind"] for g in gates})):
        failures["interaction_constraints_unavailable"] += 1
        return None, failures
    minimum = max(config.min_obstacles, len(config.required_obstacles))
    lengths = sorted(index.crossing_lengths.values())
    if (not set(config.required_obstacles).issubset(index.crossings.values())
            or minimum >= config.max_anchors
            or minimum * min(lengths, default=config.max_steps + 1) > config.max_steps
            or (config.no_revisit_grid
                and (minimum > len(lengths) or sum(lengths[:minimum]) > config.max_steps))):
        failures["obstacle_constraints_unavailable"] += 1
        return None, failures

    if landmarks is not None:
        if (len(landmarks.scene.buildings) < max(requirements.values())
                or landmarks.building_count < config.min_landmark_dependent_junctions):
            failures["landmark_constraints_unavailable"] += 1
            return None, failures

    max_states = getattr(config, "max_search_states", 10000)

    for attempt in range(config.max_sampling_attempts):
        # Leave one in five original draws for other ways of reaching a row.
        candidate = None
        if guided is not None and attempt >= guided_after and attempt % 5 != 4:
            candidate = next(guided, None)
        if candidate is not None:
            route_seed, search_result = candidate
        else:
            start, goal = rng.sample(anchor_ids, 2)
            prefix = ()
            if index.approaches and attempt % 4 != 3:
                # Leave some ordinary draws for routes that reach the row after a turn.
                prefix = rng.choice(branches if branches and attempt % 4 < 2 else index.approaches)
                start = prefix[0]
                if attempt % 4 == 0:
                    # A turn into the final entrance is an especially useful ordinal cue.
                    goals = [k for k, edge, _ in index.adj[prefix[-1]]
                             if graph.anchors[k].anchor_type in ("building_approach", "building_entrance")
                             and k not in prefix]
                    if goals:
                        goal = rng.choice(goals)
            if start == goal or goal in index.blocked_goals or goal in prefix:
                failures["ineligible_goal"] += 1
                continue
            route_seed = rng.randrange(0, 2**32)
            route_rng = random.Random(route_seed)

            search_result = _search_anchor_path(
                graph,
                geometry,
                start,
                goal,
                config,
                route_rng,
                max_states,
                index,
                prefix,
            )

        if search_result is None:
            failures["no_feasible_anchor_path"] += 1
            continue

        route_anchor_ids, edges, edge_paths = search_result
        route, reason = _make_route_record(
            route_id=f"route_{route_index:06d}",
            route_seed=route_seed,
            anchor_ids=route_anchor_ids,
            edges=edges,
            edge_paths=edge_paths,
            graph=graph,
            geometry=geometry,
            config=config,
            index=index,
        )

        if reason is not None:
            failures[reason] += 1
            continue

        key = _route_key(route)
        if key in seen_routes:
            failures["duplicate_route"] += 1
            continue

        if landmarks is not None:
            counts = landmarks.preview(route)
            if index.ordinal and not counts.get("ordinal_landmarks"):
                failures["no_visible_ordinal"] += 1
                continue
            reason = unmet_requirement(counts, requirements)
            if reason:
                failures[reason] += 1
                continue
            route["landmark_requirements"] = requirements.copy()
            route["landmark_preview"] = counts

        seen_routes.add(key)
        if accept is not None:
            reason = accept(route)
            if reason:
                failures[reason] += 1
                continue
        return route, failures

    if not failures:
        failures["sampling_failed"] += 1

    return None, failures


def _sampling_context(config, geometry, manifest, *, scene=None, obstacles=None, preview=True, world=None):
    if world is None:
        world = WorldContext(manifest, config.manifest_path.parent, geometry=geometry,
                             scene=scene, obstacles=obstacles)
    if world.manifest is not manifest or world.geometry is not geometry:
        raise ValueError("Cannot mix indexes from different worlds")
    index = world.road_index(config)
    requirements = dict(min_landmark_decisions=config.min_landmark_decisions,
                        min_landmark_dependent_junctions=config.min_landmark_dependent_junctions)
    landmarks = None
    if preview and (index.ordinal or any(requirements.values())):
        # Match the current instruction planner for paired towers and waterfalls.
        # Legacy draws retain the original whole-building preview.
        visibility = VISIBILITY_DEFAULTS
        if config.route_diversity == "prefer":
            visibility = dict(visibility, feature_version=2)
        views = world.visibility(visibility) if index.ordinal else None
        planner = LandmarkPlanner(world.scene, VISIBILITY_DEFAULTS["landmark_max_distance"], views)
        landmarks = LandmarkDecisions(world.scene, planner)
    return world.anchors, world.graph(config.max_connector_distance), world.obstacles, index, requirements, landmarks


def sampling_options(config):
    # Never restore machine-specific paths or world geometry from a report.
    derived = {"manifest_path", "output_dir", "origin", "feet_y", "world_id"}
    if not config.min_dynamic_obstacles:
        derived.add("min_dynamic_obstacles")  # Preserve existing signed reports by default.
    return {f.name: getattr(config, f.name) for f in fields(RouteConfig) if f.name not in derived}


def sampling_digest(manifest, options, routes):
    data = json.dumps([manifest, options, routes], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _plan_routes(config, geometry, manifest, *, accept=None, scene=None, obstacles=None, world=None,
                 ordinal_views=None):
    # The paired generator checks rendered turns, including NEAREST_ROAD cues.
    # Only standalone sampling needs a separate geometry-only preview.
    anchor_result, graph, obstacles, index, requirements, landmarks = _sampling_context(
        config, geometry, manifest, scene=scene, obstacles=obstacles, preview=accept is None, world=world)
    rng = random.Random(config.seed)
    routes = []
    seen_routes: set[tuple] = set()
    failure_counts = Counter()
    remaining = []
    branches = ()
    guided = None
    diagonals = _minimum_diagonals(graph, config)
    if (index.approaches or diagonals) and config.route_diversity == "prefer" and config.route_mode == "normal":
        guided = _guided_paths(graph, geometry, config, index, rng)

    def draw(slot, budget, improves=None):
        def qualify(route):
            if improves is not None and not improves(route):
                return "not_more_diverse"
            return accept(route) if accept is not None else None

        # An alternative rejected for one slot may improve a different slot.
        seen = seen_routes if improves is None else seen_routes.copy()
        options = config if improves is None else replace(config, max_sampling_attempts=budget)
        # Keep the first walk stable when adding more slots to a batch. With
        # required diagonals, explore through-streets early on subsequent walks.
        early = diagonals and slot and (index.approaches or improves is not None)
        delay = 0 if early else budget // 2
        return _generate_one_route(
            graph=graph, geometry=geometry, config=options,
            rng=rng, route_index=slot + 1, seen_routes=seen, index=index,
            landmarks=landmarks, requirements=requirements, accept=qualify,
            branches=branches if improves is not None else (), guided=guided, guided_after=delay)

    slots = config.num_routes
    if ordinal_views is not None and not ordinal_opportunity(index, config.origin, world.scene, ordinal_views,
                                                           geometry=geometry):
        failure_counts["ordinal_visibility_unavailable"] += 1
        slots = 0
    for slot in range(slots):
        route, failures = draw(slot, config.max_sampling_attempts)
        failure_counts.update(failures)

        if route is not None:
            routes.append(route)
            remaining.append(max(0, config.max_sampling_attempts - sum(failures.values()) - 1))

    diversity = None
    if config.route_diversity == "prefer" and len(routes) == config.num_routes > 1:
        branches = side_approaches(index, graph, config.max_steps)
        context = world.scene if world is not None else scene
        if context is None and landmarks is not None:
            context = landmarks.scene
        diversity = diversify(routes, remaining, context, draw)

    road_network = manifest.get("road_network", {})
    manifest_segments = road_network.get("segments", []) if isinstance(road_network, dict) else []
    if isinstance(manifest_segments, dict):
        road_segments_in_manifest = len(manifest_segments)
    elif isinstance(manifest_segments, list):
        road_segments_in_manifest = len(manifest_segments)
    else:
        road_segments_in_manifest = 0

    skipped = anchor_result.skipped_entrances + graph.skipped_entrances
    report = {
        "world_id": config.world_id,
        "seed": config.seed,
        "total_anchors": len(graph.anchors) + len(anchor_result.issues) + len(skipped),
        "valid_anchors": len(graph.anchors),
        "skipped_entrances": [
            {"anchor_id": item.anchor_id, "reason": item.reason} for item in skipped
        ],
        "anchor_issues": [
            {"anchor_id": issue.anchor_id, "reason": issue.reason}
            for issue in anchor_result.issues
        ],
        "road_segments_in_manifest": road_segments_in_manifest,
        "valid_graph_edges": len(graph.edges),
        "graph_issues_count": len(graph.issues),
        "road_graph_issues": [
            {"item_id": issue.item_id, "reason": issue.reason}
            for issue in graph.issues
        ],
        "route_mode": config.route_mode,
        **requirements,
        "min_turn_gap": config.min_turn_gap,
        "max_local_detour": config.max_local_detour,
        "local_steps": _LOCAL_STEPS,
        "junction_span": _JUNCTION_SPAN,
        "requested_routes": config.num_routes,
        "generated_routes": len(routes),
        "failed_routes": config.num_routes - len(routes),
        "validation_passed": len(routes),
        "failure_reasons": dict(failure_counts),
    }
    if (obstacles.centers or config.min_obstacles or config.max_obstacles is not None
            or config.required_obstacles or config.bypass_side != "either"):
        report.update(min_obstacles=config.min_obstacles, max_obstacles=config.max_obstacles,
                      required_obstacles=list(config.required_obstacles), bypass_side=config.bypass_side,
                      obstacle_counts=[len(route.get("obstacles", [])) for route in routes])
    if index.dynamic or config.min_dynamic_obstacles:
        report.update(min_dynamic_obstacles=config.min_dynamic_obstacles,
                      dynamic_obstacle_counts=[len(r.get("dynamic_obstacles", ())) for r in routes])
    if geometry.interactions:
        lo,hi = limits(config,geometry.interactions)
        report.update(min_interactions=lo, max_interactions=hi,
                      required_interactions=list(config.required_interactions),
                      interaction_counts=[len(r.get("interactions",())) for r in routes])
    if graph.diagonal_map or config.min_diagonal_segments:
        report.update(min_diagonal_segments=_minimum_diagonals(graph, config),
                      max_diagonal_segments=config.max_diagonal_segments,
                      diagonal_counts=[route["diagonal_segments"] for route in routes])

    routes_data = {
        "world_id": config.world_id,
        "seed": config.seed,
        "routes": routes,
    }

    report["sampling_config"] = sampling_options(config)
    if diversity is not None:
        report["diversity"] = diversity
    report["sampling_digest"] = sampling_digest(manifest, report["sampling_config"], routes_data)
    return routes_data, report


def write_batch(folder, routes_data, report):
    """Write into a reserved directory. The caller publishes the completion marker."""
    routes_path = folder / "routes.json"
    report_path = folder / "generation_report.json"
    with routes_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(routes_data, f, ensure_ascii=False, indent=2)
        f.write("\n")

    with report_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write("\n")

    return routes_path, report_path


def generate_routes(config: RouteConfig, *, world=None) -> RouteGenerationResult:
    """读取 manifest，构建锚点图并批量生成长路线。

    输出：
        默认在地图的 routes/batch_XXXXXX/ 下写入路线和报告。
        通过返回值的 routes_path、report_path 取得实际输出路径。
    """
    if not isinstance(config, RouteConfig):
        raise TypeError("config must be a RouteConfig")

    if world is None:
        geometry, manifest = _load_inputs(config)
        world = WorldContext(manifest, config.manifest_path.parent, geometry=geometry)
    routes_data, report = _plan_routes(config, world.geometry, world.manifest, world=world)
    folder, managed = reserve_output(config.manifest_path.parent, config.output_dir)
    routes_path, report_path = write_batch(folder, routes_data, report)
    if managed and not report["failed_routes"]:
        (folder / ".complete").touch(exist_ok=False)

    return RouteGenerationResult(
        routes=routes_data["routes"],
        report=report,
        routes_path=routes_path,
        report_path=report_path,
    )
