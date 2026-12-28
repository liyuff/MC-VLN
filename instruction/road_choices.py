"""Choose unambiguous, visible nearest-road cues before rendering a route."""

from itertools import groupby
from math import inf, isfinite, nextafter

from .decisions import _is_building
from .events import _building_geometry, _numbered
from .landmarks import _distance, _GENERIC, _key
from .language import _make_rng
from .road_geometry import road_options


def winning_gap(distances, target, gap, limit):
    """A tie never qualifies, even when the user explicitly sets gap to zero."""
    if (len(distances) < 2 or target not in distances
            or not all(isfinite(d) and d >= 0 for d in distances.values())):
        return None
    best = distances[target]
    difference = min(d for key, d in distances.items() if key != target) - best
    if best > limit or difference <= 1e-8 or difference < gap:
        return None
    return difference


def _best(scene, planner, config, junction, path, start, previous_ref):
    ids = junction.source_ids
    stop = junction.route_index
    if len(scene.exits.get(ids.get("node_id"), ())) < 3:
        return None
    measure = road_options(scene, junction, exclude_main_straight=config.road_choice_version >= 2)
    target = ids.get("outgoing_segment_id")
    if target not in measure.measures or len(measure.measures) < 2:
        return None
    choices = []
    x, _, z = path[stop]
    # Include boundary candidates whose exact distance rounds to the limit.
    for bid in scene.building_grid.near_point(x, z, nextafter(planner.max_distance, inf)):
        item = scene.buildings[bid]
        ref = item["building_ref"]
        # Bare "the house" cannot replace the verified ordinal and side.
        if (not _is_building(item) or _numbered(item) or ref.casefold() in _GENERIC
                or (scene.ordinal_mode == "on" and bid in scene.ordinal_candidates)
                or _key(ref) == previous_ref):
            continue
        _, box = _building_geometry(bid, scene)
        if not box or _distance(box, path[stop]) > planner.max_distance:
            continue
        # The cue gives neither the turn direction nor the building's side.
        # An otherwise acceptable "on your left" qualifier cannot disambiguate it.
        nearby = planner.names[_key(ref)]
        if any(k != bid and _distance(other, path[stop]) <= planner.max_distance
               for k, other in nearby.items()):
            continue
        distances = measure(box)
        gap = winning_gap(distances, target, config.road_min_distance_gap,
                          config.road_max_landmark_distance)
        if gap is None:
            continue
        span = planner.visibility.visible_span(bid, path, start, stop)
        if not span:
            continue
        evidence = dict(building_id=bid, building_ref=ref, distances=distances, gap=gap,
                        outgoing_segment_id=target, min_gap=config.road_min_distance_gap,
                        max_distance=config.road_max_landmark_distance)
        if measure.excluded_straight is not None:
            evidence["excluded_straight_segment_id"] = measure.excluded_straight
        choices.append(((gap, span[1]-span[0], -distances[target]), evidence, span))
    return max(choices, key=lambda item: item[0], default=None)


def plan_road_choices(scene, planner, route, events, config, world_id, route_id):
    """Draw per eligible junction once for all language variants. Fill the floor
    from the smallest remaining draws so increasing difficulty is monotone.
    """
    minimum = config.min_road_relation_decisions
    p = config.road_relation_probability
    if planner is None or planner.visibility is None:
        return dict(eligible=0, selected=0, filled=0)
    rng = _make_rng(config.seed, world_id, route_id, -1)
    pool = []
    edges = [list(group) for _, group in groupby(events, lambda e: e.metadata.get("edge_index"))]
    # LandmarkPlanner uses "that house" only after identifying the destination
    # with a numbered turn. Never replace the turn it refers back to.
    referenced = {e.source_ids["building_id"] for e in events
                  if e.type == "ARRIVE" and e.slots.get("building_ref") == "that house"
                  and "building_id" in e.source_ids}
    previous = None
    for index, edge in enumerate(edges):
        # Do not ask for "the closest road to X" at two successive choices.
        # Apply before sampling so difficulty presets use the same candidate set.
        avoid, previous = previous, None
        junctions = [e for e in edge if e.type == "JUNCTION"]
        if "edge_index" not in edge[0].metadata or len(junctions) != 1:
            continue
        if any(e.metadata.get("building_ordinal")
               and e.metadata.get("landmark", {}).get("status") == "selected" for e in edge):
            continue  # Preserve the verified ordinal when drawing NEAREST_ROAD cues.
        if referenced and any(e.metadata.get("house_ordinal")
                              and e.source_ids.get("building_id") in referenced
                              and e.metadata.get("landmark", {}).get("status") == "selected"
                              for e in edge):
            continue
        junction = junctions[0]
        if junction.route_index != edge[-1].path_span[1]:
            continue
        best = _best(scene, planner, config, junction, route["path_world"], edge[0].route_index, avoid)
        if best:
            _, evidence, span = best
            previous = _key(evidence["building_ref"])
            pool.append((rng.random(), index, junction, evidence, span))
    pool.sort(key=lambda rec: rec[0])
    drawn = sum(row[0] < p for row in pool)
    count = min(len(pool), max(drawn, minimum))
    for _, index, junction, evidence, span in pool[:count]:
        for e in edges[index]:
            previous = e.metadata.get("landmark")
            if previous and previous["status"] == "selected":
                previous["status"] = "alternative"
        # An optional "pass X" on either adjoining straight repeats this cue.
        # Never drop a turn landmark, a stop, a waypoint or an obstacle.
        for neighbour in (index - 1, index + 1):
            if not 0 <= neighbour < len(edges):
                continue
            for e in edges[neighbour]:
                info = e.metadata.get("landmark", {})
                if (info.get("role") == "confirmation" and info.get("status") == "selected"
                        and e.source_ids.get("building_id") == evidence["building_id"]):
                    info["status"] = "alternative"
        # This is a landmark at a decision, not a claim that we passed the building.
        junction.source_ids["building_id"] = evidence["building_id"]
        junction.metadata["road_relation"] = evidence
        junction.metadata["landmark"] = dict(role="decision", unique=True, status="selected",
                                             expected_visible_span=span)
    return dict(eligible=len(pool), selected=count, filled=count-drawn)
