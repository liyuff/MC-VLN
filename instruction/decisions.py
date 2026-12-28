"""Count outbound landmark turns using the same events at sampling and publication."""

from collections import defaultdict

from .config import VISIBILITY_DEFAULTS
from .events import PASS_DISTANCE, _position, _road_heading, _xz, build_scene_context, extract_events
from .landmarks import LandmarkPlanner, _distance, _key
from .language import turn_locator
from .natural import preview_forms
from .obstacles import _action, _maneuver_link
from .relations import _axis, _cross, _delta


def _is_building(item):
    if not item.get("navigation", {}).get("can_be_landmark", True):
        return False
    if "structure_kind" in item:
        return item["structure_kind"] == "complete_building"
    return item.get("worldgen_tier") in ("core_building", "abandoned_building")


def _straight_links(scene):
    """Index only connected, straight roads. Endpoint alignment alone misses bends."""
    links = defaultdict(set)
    for segment in scene.segments.values():
        a, b = str(segment["from_node"]), str(segment["to_node"])
        start = _position(scene.nodes.get(a, {}))
        end = _position(scene.nodes.get(b, {}))
        if start is None or end is None or start == end:
            continue
        line = [_xz(p) for p in segment.get("centerline") or ()] or [start, end]
        if line[0] == end:
            line.reverse()
        heading = _axis(_delta(start, end))
        if not heading or line[0] != start or line[-1] != end:
            continue
        if any(_axis(_delta(p, q)) != heading for p, q in zip(line, line[1:]) if p != q):
            continue
        links[a, heading].add(b)
        links[b, (-heading[0], -heading[1])].add(a)
    return links


def _direction_only(cue, direction, crossings, landmark, bridge_span=None):
    """Reject extra locators such as 'at the second intersection' even in TURN_BY."""
    # Visible obstacle and door actions precede the maneuver.
    text = cue["text"].casefold()
    start, end = cue["path_span"]
    actions = [_action(item) for item in crossings
               if start <= item["path_index"] < end]
    if cue.get("template_id", "").startswith("natural_preview_"):
        return cue["text"] in preview_forms(direction, landmark.slots, actions)
    if cue.get("template_id", "").startswith("expanded_v1."):
        from .phrases import STYLES, bridge_command, turn_forms
        prefix = ", ".join(actions)
        for style, name in enumerate(STYLES):
            for i, form in enumerate(turn_forms(direction, landmark.slots, style, landmark.metadata), 1):
                if cue["template_id"] == f"expanded_v1.{name}.turn_by.{i:02d}":
                    if actions:
                        form = prefix + _maneuver_link(prefix, form) + form[:1].lower() + form[1:]
                    elif bridge_span and start <= bridge_span[0] < bridge_span[1] <= end:
                        # Only the independently verified approach can precede
                        # this turn. Its actual locator must still match exactly.
                        form = bridge_command(style) + form
                    return text == form.casefold()
        return False
    if actions:
        prefix = ", ".join(actions)
        text = text.removeprefix(prefix + _maneuver_link(prefix))
    ref = cue["slots"]["landmark_ref"].casefold()
    # Rebuild the allowed locator from the source event. Never accept
    # arbitrary extra hints from the rendered sentence's template slots.
    locators = {f"by {ref}", f"at {ref}", turn_locator(ref, landmark.slots)}
    return text in {f"{command} {locator}."
                    for command in (f"turn {direction}", f"make a {direction} turn",
                                    f"take a {direction}")
                    for locator in locators}


class LandmarkDecisions:
    """A building disambiguates a turn if the same turn is available farther ahead."""

    def __init__(self, scene, planner):
        self.scene = scene
        self.planner = planner
        self.links = scene.straight_links
        self.building_count = sum(_is_building(b) for b in scene.buildings.values())

    @classmethod
    def from_manifest(cls, manifest):
        scene = build_scene_context(manifest)
        return cls(scene, LandmarkPlanner(scene, VISIBILITY_DEFAULTS["landmark_max_distance"]))

    def preview(self, route):
        # The search preview counts potential street decisions only. The
        # instruction pass verifies the entrance shape before publication.
        events = extract_events(route, self.scene, planned=True, connector_turns=False)
        self.planner.plan(route, events)
        counts = self.measure(route, events)
        if self.scene.ordinal_mode == "on":
            counts["ordinal_landmarks"] = sum(
                bool(e.metadata.get("building_ordinal"))
                and e.metadata.get("landmark", {}).get("status") == "selected" for e in events)
        return counts

    def _alternative(self, junction, building, path, at, numbered=False):
        sources = junction.source_ids
        node = sources["node_id"]
        if not _is_building(self.scene.buildings[building]):
            return None
        point = _xz(path[at])
        # Match event extraction even when the path shifts lanes near a junction.
        incoming = _road_heading(self.scene, sources.get("incoming_segment_id"), node, True, point)
        outgoing = _road_heading(self.scene, sources.get("outgoing_segment_id"), node, False, point)
        heading = _axis(incoming or _delta(_xz(path[at - 1]), point))
        turn = _axis(outgoing or _delta(point, _xz(path[at + 1])))
        exits = self.scene.exits[node]
        sign = -1 if junction.slots["direction"] == "left" else 1
        if (heading not in exits or turn not in exits or _cross(heading, turn) != sign
                or (-heading[0], -heading[1]) not in exits):
            return None
        ref = self.scene.buildings[building]["building_ref"]
        boxes = self.planner.names.get(_key(ref), {})
        if building not in boxes or _distance(boxes[building], path[at]) > PASS_DISTANCE:
            return None

        # A different house farther along this approach has a different
        # ordinal. A second turn next to this very house is still ambiguous.
        if numbered:
            boxes = {building: boxes[building]}

        # Earlier junctions are resolved by previous cues. Check every matching
        # turn ahead on the same straight road, stopping at bends and dead ends.
        # The visibility radius limits nearby names, not the block length.
        pending = [node]
        seen = {node}
        choices = []
        while pending:
            current = pending.pop()
            for other in self.links.get((current, heading), ()):
                if other in seen:
                    continue
                seen.add(other)
                x, z = _position(self.scene.nodes[other])
                distance = abs(x - point[0]) + abs(z - point[1])
                exits = self.scene.exits.get(other, ())
                if heading in exits:
                    pending.append(other)
                if len(exits) < 3 or turn not in exits:
                    continue
                # The same reference beside either turn would not identify this one.
                if any(_distance(box, (x, 0, z)) <= PASS_DISTANCE for box in boxes.values()):
                    return None
                choices.append((distance, other))
        return min(choices)[1] if choices else None

    def measure(self, route, events, sentences=None, *, crossings=None, bridge_span=None):
        if crossings is None:
            crossings = route.get("obstacles", ())
        path = route["path_world"]
        stop = route.get("turnaround_index", len(path) - 1)
        junctions = defaultdict(list)
        approach = {}
        previous_turn = 0
        for event in events:
            if event.type == "CONNECTOR_TURN":
                previous_turn = event.route_index
            if event.type == "JUNCTION":
                junctions[event.metadata["edge_index"]].append(event)
                if event.slots["direction"] != "straight":
                    approach[event.route_index] = event.route_index - previous_turn
                    previous_turn = event.route_index
        cues = None
        if sentences is not None:
            cues = {s["slots"]["landmark_event_id"]: s for s in sentences
                    if s["group_id"] in ("TURN_BY", "NEAREST_ROAD") and "landmark_event_id" in s["slots"]}

        decisions = []
        visited = set()
        for event in events:
            info = event.metadata.get("landmark", {})
            relation = event.metadata.get("road_relation")
            if ((event.type != "PASS_BUILDING" and not relation) or info.get("role") != "decision"
                    or info.get("status") != "selected" or not info.get("unique")):
                continue
            at = event.route_index
            turns = junctions[event.metadata["edge_index"]]
            if not 0 < at < stop or len(turns) != 1 or turns[0].route_index != at:
                continue
            junction = turns[0]
            node = junction.source_ids["node_id"]
            direction = junction.slots["direction"]
            if (direction not in ("left", "right") or len(self.scene.exits.get(node, ())) < 3
                    or junction.slots.get("junction_kind") not in ("t_junction", "crossroads")
                    or _xz(path[at]) in visited):
                continue
            # On unit-step routes even a clear view needs enough samples strictly
            # before the turn. Actual voxel spans are checked by the planner.
            if (self.planner.visibility is None
                    and approach[at] <= VISIBILITY_DEFAULTS["min_visible_distance"]):
                continue
            cue = cues.get(event.event_id) if cues is not None else None
            ref = relation["building_ref"] if relation else event.slots["building_ref"]
            if cues is not None:
                if (not cue or event.event_id not in cue["event_ids"] or cue["path_span"][1] != at
                        or cue["slots"].get("direction") != direction
                        or cue["slots"].get("landmark_ref") != ref
                        or ref.casefold() not in cue["text"].casefold()):
                    continue
            visited.add(_xz(path[at]))
            building = event.source_ids["building_id"]
            alternative = None
            if cues is None or relation or _direction_only(cue, direction, crossings, event, bridge_span):
                alternative = self._alternative(junction, building, path, at,
                                                numbered=bool(event.metadata.get("house_ordinal") or event.metadata.get("building_ordinal")))
            decisions.append(dict(route_index=at, node_id=node, building_id=building,
                                  direction=direction, alternative_node_id=alternative))
        return dict(landmark_decisions=len(decisions),
                    landmark_dependent_junctions=sum(d["alternative_node_id"] is not None
                                                     for d in decisions),
                    decisions=decisions)


def unmet_requirement(counts, requirements):
    for name in ("landmark_decisions", "landmark_dependent_junctions"):
        minimum = requirements["min_" + name]
        if type(minimum) is not int or minimum < 0:
            raise ValueError(f"min_{name} must be a non-negative integer")
        if counts[name] < minimum:
            return "too_few_" + name
    return None
