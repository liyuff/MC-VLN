"""Select at most one optional landmark per edge, before picking any wording."""

from itertools import groupby
from math import hypot


_GENERIC = {"the building", "the roadside decoration", "the meeting point"}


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

    def plan(self, route, events):
        path = route["path_world"]
        last_turn = 0
        views = {}
        identified_house = None
        last_ordinal = {}
        for _, group in groupby(events, lambda e: e.metadata["edge_index"]):
            edge = list(group)
            end = edge[-1].path_span[1]
            turns = [e.route_index for e in edge if e.type == "JUNCTION"
                     and e.slots["direction"] != "straight"]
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
                if event.type != "PASS_BUILDING":
                    continue
                at = event.route_index
                role = "decision" if at in turns else "confirmation"
                start = max([last_turn] + [i for i in turns if i < at])
                info = self._assess(event, role, path, start, views)
                if info["status"] != "eligible":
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
