"""Select at most one optional landmark per edge, before picking any wording."""

from dataclasses import replace
from itertools import groupby
from math import hypot

from .events import _box, _position, _road_heading, _xz
from .relations import _axis, _delta, turn_landmark_relation


_GENERIC = {"the building", "the roadside decoration", "the meeting point"}

# Reviewed street connections. Other arches can open onto plazas, and not
# every palm tree template has a wooden walkway.
_PASSAGE_ENTRIES = {
    "mcvln:chinese/archway/desert_single_span_chinese_archway": "the near side of the gray stone archway",
    "mcvln:road_structure/city_gate/desert_sandstone_city_gate": "the entrance to the sandstone passage",
}
_WOODEN_WALKWAYS = {
    "mcvln:nature/beach_oasis/desert_lagoon_beach_oasis",
    "mcvln:local_landmarks/snowy/holiday_tree",
}


def _key(ref):
    return " ".join(ref.casefold().split()).removeprefix("the ")


def _other_side(box, path, index, side):
    """A name can be qualified by side only if the other footprint is wholly opposite."""
    if side not in ("left", "right"):
        return False
    x, _, z = path[index]
    u, _, v = path[index - 1]
    offsets = [(x-u)*(b-z) - (z-v)*(a-x) for a in box[::2] for b in box[1::2]]
    return max(offsets) < 0 if side == "right" else min(offsets) > 0


def _distance(box, position):
    x, _, z = position
    a, b, c, d = box
    return hypot(max(a-x, x-c, 0), max(b-z, z-d, 0))


def _competing_turn(scene, event, junction, path):
    """Could walking farther on the same street satisfy the very same cue?

    Check connected exits, including short spurs. A second right turn
    before the statue is just as plausible even if it is not on the route.
    """
    relation = event.slots.get("turn_relation")
    if relation not in ("before", "alongside") or "building_ordinal" in event.metadata:
        return False
    body = scene.buildings[event.source_ids["building_id"]].get("landmark_body_xz")
    if not body:
        return False
    box = _box(body)
    ids, at = junction.source_ids, junction.route_index
    point, node = _xz(path[at]), ids["node_id"]
    incoming = _road_heading(scene, ids.get("incoming_segment_id"), node, True, point)
    outgoing = _road_heading(scene, ids.get("outgoing_segment_id"), node, False, point)
    heading = _axis(incoming or _delta(_xz(path[at-1]), point))
    branch = _axis(outgoing or _delta(point, _xz(path[at+1])))
    if not heading or not branch:
        return False
    pending = list(ids.get("node_ids") or [node])
    seen = set(pending)
    while pending:
        for other in scene.straight_links.get((pending.pop(), heading), ()):
            if other in seen:
                continue
            seen.add(other)
            pos = _position(scene.nodes[other])
            facts = turn_landmark_relation(pos, heading, box)
            if facts.get("turn_relation") != relation:
                continue
            if branch in scene.exits.get(other, ()):
                return True
            pending.extend(scene.nodes_at.get(pos, (other,)))
    return False


class LandmarkPlanner:
    """Inspect all nearby names, including buildings not passed by the route."""

    def __init__(self, scene, max_distance, visibility=None):
        self.scene = scene
        self.names = scene.named_boxes
        self.visibility = visibility
        self.max_distance = max_distance

    def _assess(self, event, role, path, start, views, identified=False):
        at = event.route_index
        target = event.source_ids["building_id"]
        ref = event.slots["building_ref"]
        building = self.scene.buildings[target]
        nav = building.get("navigation", {})
        rank = event.metadata.get("building_ordinal") or event.metadata.get("house_ordinal")
        # Ordinal references are proved by the ordered footprints on this
        # approach. Still check distance against the actual house geometry.
        nearby = self.names.get(_key(building["building_ref"]), {})
        side = event.slots.get("side")
        unique = identified or bool(rank) or not any(
            other != target and _distance(box, path[at]) <= self.max_distance
            and not _other_side(box, path, at, side)
            for other, box in nearby.items()
        )
        span = None
        permission = "can_be_destination" if role == "destination" else "can_be_landmark"
        if not nav.get(permission, True):
            reason = "not_permitted"
        elif ref in _GENERIC:
            reason = "generic"
        elif not unique:
            reason = "ambiguous"
        elif target in nearby and _distance(nearby[target], path[at]) > self.max_distance:
            reason = "too_far"
        elif self.visibility is not None:
            if rank:
                # "Second" requires a view of the first house before passing it,
                # even when that first house is omitted from the spoken text.
                origin = event.metadata["count_from_index"]
                # On entry from another street, a camera looking straight
                # down the new row at the exact corner is optimistic. Keep
                # counting from the corner, but prove visibility after one
                # step of travel. Old worlds retain their previous sampling.
                if origin and "landmark_body_xz" in building:
                    origin += 1
                spans = []
                prefix = "counted_building" if "building_ordinal" in event.metadata else "counted_house"
                for bid, index in zip(event.metadata[prefix + "_ids"], event.metadata[prefix + "_indices"]):
                    key = (bid, origin, index)
                    if key not in views:
                        views[key] = self.visibility.visible_span(bid, path, origin, index)
                    spans.append(views[key])
                event.metadata["counted_visible_spans"] = spans
                span = spans[-1] if all(spans) else None
            else:
                span = self.visibility.visible_span(target, path, start, at)
            reason = "eligible" if span else "insufficient_view"
        else:
            # A geometry preview cannot certify a same-template ordinal.
            reason = "insufficient_view" if event.metadata.get("building_ordinal") else "eligible"
        info = dict(role=role, unique=unique, expected_visible_span=span, status=reason)
        event.metadata["landmark"] = info
        return info

    def _spur_destination(self, last, goal):
        """Resolve a final approach by position, even for a road-node turnaround."""
        ids = last.source_ids.get("road_segment_ids") or ()
        if last.type != "FOLLOW" or goal.type != "ARRIVE" or len(ids) != 1:
            return None
        sid = ids[0]
        spur = self.scene.segments.get(sid, {})
        bid = spur.get("target_building_id")
        building = self.scene.buildings.get(bid)
        if (spur.get("kind") != "spur" or not building or goal.source_ids.get("building_id", bid) != bid
                or building.get("worldgen_tier") == "prop" or building.get("structure_kind") == "prop"):
            return None
        for entry in self.scene.building_entrances.get(bid, ()):
            if (entry.get("connected_road_segment_id") == sid
                    and tuple(entry.get("approach_world_pos") or ()) == tuple(goal.world_pos)):
                return bid, building, entry
        return None

    def plan_endpoint(self, events):
        """Locate the stopping boundary independently of turn and ordinal wording."""
        if len(events) < 2:
            return
        goal = events[-1]
        target = self._spur_destination(events[-2], goal)
        if not target:
            return
        _, building, entry = target
        if entry.get("role") != "street_connection" or entry.get("door_world_positions"):
            return
        template = building.get("template_id")
        kind = goal.metadata["goal_kind"]
        if (kind == "road_endpoint" and template in _PASSAGE_ENTRIES
                and goal.slots.get("goal_ref") == "the end of the road"):
            goal.slots["goal_ref"] = _PASSAGE_ENTRIES[template]
        elif kind == "building" and template in _WOODEN_WALKWAYS:
            # Keep the original landmark (including "that" after counting) for verification.
            goal.slots["goal_ref"] = "the start of the wooden walkway leading to " + goal.slots["building_ref"]

    def plan_spur_turn(self, route, events, *, returning):
        """Describe a final move off the main road, keeping the original path and timing."""
        if len(events) < 3 or self.scene.ordinal_mode == "on":
            return
        # A single uninterrupted path, with the turn at the previous anchor.
        turn, last, goal = events[-3:]
        if (turn.type != "JUNCTION" or last.type != "FOLLOW" or goal.type != "ARRIVE"
                or turn.route_index != last.route_index
                or turn.metadata["edge_index"] + 1 != last.metadata["edge_index"]
                or turn.slots.get("direction") not in ("left", "right")
                or turn.slots.get("junction_kind") not in ("t_junction", "crossroads")
                or "road_relation" in turn.metadata or "diagonal_transition" in turn.slots):
            return
        incoming = self.scene.segments.get(turn.source_ids.get("incoming_segment_id"), {})
        sid = turn.source_ids.get("outgoing_segment_id")
        if incoming.get("kind") != "main" or last.source_ids.get("road_segment_ids") != [sid]:
            return
        target = self._spur_destination(last, goal)
        if not target:
            return
        bid, building, _ = target
        # Keep existing turn landmarks and ordinals. An earlier "go past …"
        # confirmation is retained as the prefix of the new maneuver.
        edge = [e for e in events if e.metadata["edge_index"] == turn.metadata["edge_index"]]
        if sum(e.type == "JUNCTION" for e in edge) != 1:
            return
        for event in edge:
            if event.metadata.get("landmark", {}).get("status") != "selected":
                continue
            if (event.route_index == turn.route_index or event.source_ids.get("building_id") == bid
                    or event.slots.get("turn_relation") in ("before", "alongside")
                    or "building_ordinal" in event.metadata or "house_ordinal" in event.metadata):
                return
        turn.metadata["spur_turn"] = True
        if goal.metadata["goal_kind"] == "road_endpoint" and goal.slots.get("goal_ref") == "the end of the road":
            goal.slots["goal_ref"] = "the end of the path"
        # A view after turning cannot justify naming the destination beforehand.
        ref = building["building_ref"]
        if self.visibility is None or _key(ref) == "house" or building.get("navigation", {}).get("ordinary_house"):
            return
        candidate = replace(turn, source_ids={"building_id": bid}, slots={"building_ref": ref}, metadata={})
        info = self._assess(candidate, "decision", route["path_world"], edge[0].route_index, {})
        if info["status"] != "eligible":
            return
        turn.source_ids["building_id"] = bid
        turn.slots["building_ref"] = ref
        turn.metadata["landmark"] = dict(info, status="selected")
        # Preserve separate time spans for the turn and stop, even in one sentence.
        if (not returning and goal.metadata["goal_kind"] == "building"
                and goal.slots.get("building_ref") == ref and "goal_ref" not in goal.slots):
            turn.metadata["joined_stop"] = True
            goal.metadata["stop_after_turn"] = turn.event_id

    def plan(self, route, events):
        path = route["path_world"]
        last_turn = 0
        views = {}
        identified_house = None
        last_ordinal = {}
        for _, group in groupby(events, lambda e: e.metadata["edge_index"]):
            edge = list(group)
            end = edge[-1].path_span[1]
            turns = [e.route_index for e in edge if e.type in ("JUNCTION", "CONNECTOR_TURN")
                     and e.slots["direction"] != "straight"]
            junction = next((e for e in edge if e.type == "JUNCTION" and e.route_index == end
                             and e.slots["direction"] != "straight"), None)
            connector = next((e for e in edge if e.type == "CONNECTOR_TURN"), None)
            if connector and connector.slots["connector"] == "leave":
                info = self._assess(connector, "decision", path, last_turn, views)
                if info["status"] == "eligible":
                    info["status"] = "selected"
            candidates = []
            for event in edge:
                if event.type == "ARRIVE" and "building_id" in event.source_ids:
                    # A short driveway can be preceded by a clear view of the destination
                    # from the main street. This evidence cannot authorize a turn cue.
                    identified = identified_house == event.source_ids["building_id"]
                    if identified:
                        # The player is now facing the entrance, so the previous
                        # left/right qualifier no longer describes the goal.
                        label = self.scene.buildings[identified_house]["building_ref"]
                        event.slots["building_ref"] = "that " + label.removeprefix("the ")
                    info = self._assess(event, "destination", path, 0, views, identified)
                    if info["status"] == "eligible":
                        info["status"] = "selected"
                if event.type != "PASS_BUILDING" or connector:
                    continue
                at = event.route_index
                role = "decision" if at in turns else "confirmation"
                start = max([last_turn] + [i for i in turns if i < at])
                info = self._assess(event, role, path, start, views)
                if info["status"] != "eligible":
                    continue
                if junction and _competing_turn(self.scene, event, junction, path):
                    info.update(status="ambiguous_turn", unique=False)
                    continue
                info["status"] = "alternative"
                # Prefer exact anchor references, then a sustained view and a known side.
                lo, hi = info["expected_visible_span"] or (0, 0)
                score = (bool(event.metadata.get("building_ordinal")), at == end,
                         hi - lo, "side" in event.slots, at)
                candidates.append((score, info, event))
            if turns:
                last_turn = turns[-1]
                identified_house = None
            if candidates:
                _, info, selected = max(candidates, key=lambda item: item[0])
                info["status"] = "selected"
                if selected.metadata.get("building_ordinal"):
                    # Do not give away the running count with second, third, ...
                    # confirmations before the last verified cue on this approach.
                    key = (selected.metadata["count_from_index"], selected.metadata["ordinal_side"])
                    previous = last_ordinal.get(key)
                    if previous is not None:
                        previous["status"] = "alternative"
                    last_ordinal[key] = info
                if (info["role"] == "decision" and selected.route_index == last_turn
                        and (selected.metadata.get("house_ordinal") or selected.metadata.get("building_ordinal"))):
                    identified_house = selected.source_ids["building_id"]


def sentence_mentions(events):
    """Use the selected source events, including all parts of a merged straight."""
    result = []
    for event in events:
        info = event["metadata"].get("landmark")
        if info and info["status"] == "selected":
            result.append(dict(event_id=event["event_id"], building_id=event["source_ids"]["building_id"],
                               role=info["role"], unique=info["unique"],
                               expected_visible_span=list(info["expected_visible_span"])
                               if info["expected_visible_span"] else None))
    return result
