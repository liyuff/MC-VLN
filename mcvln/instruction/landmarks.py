"""Select at most one optional landmark per edge, before picking any wording."""

from collections import defaultdict
from itertools import groupby
from math import hypot

from .events import _building_geometry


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
        self.names = defaultdict(dict)
        self.visibility = visibility
        self.max_distance = max_distance
        for key, building in scene.buildings.items():
            center, box = _building_geometry(key, scene)
            if center is not None:
                self.names[_key(building["building_ref"])][key] = box or (*center, *center)

    def _assess(self, event, role, path, start):
        at = event.route_index
        target = event.source_ids["building_id"]
        ref = event.slots["building_ref"]
        nearby = self.names[_key(ref)]
        side = event.slots.get("side")
        unique = not any(
            other != target and _distance(box, path[at]) <= self.max_distance
            and not _other_side(box, path, at, side)
            for other, box in nearby.items()
        )
        span = None
        if ref in _GENERIC:
            reason = "generic"
        elif not unique:
            reason = "ambiguous"
        elif target in nearby and _distance(nearby[target], path[at]) > self.max_distance:
            reason = "too_far"
        elif self.visibility is not None:
            span = self.visibility.visible_span(target, path, start, at)
            reason = "eligible" if span else "insufficient_view"
        else:
            reason = "eligible"
        info = dict(role=role, unique=unique, expected_visible_span=span, status=reason)
        event.metadata["landmark"] = info
        return info

    def plan(self, route, events):
        path = route["path_world"]
        last_turn = 0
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
                    info = self._assess(event, "destination", path, 0)
                    if info["status"] == "eligible":
                        info["status"] = "selected"
                    else:
                        self._distance_goal(event, path, edge[0].route_index)
                if event.type != "PASS_BUILDING":
                    continue
                at = event.route_index
                role = "decision" if at in turns else "confirmation"
                start = max([last_turn] + [i for i in turns if i < at])
                info = self._assess(event, role, path, start)
                if info["status"] != "eligible":
                    continue
                info["status"] = "alternative"
                # Prefer exact anchor references, then a sustained view and a known side.
                lo, hi = info["expected_visible_span"] or (0, 0)
                score = (at == end, hi - lo, "side" in event.slots, at)
                candidates.append((score, info))
            # A measured distance starts at the anchor, never at an intervening landmark.
            if candidates and "distance_goal" not in edge[-1].metadata:
                max(candidates, key=lambda item: item[0])[1]["status"] = "selected"
            if turns:
                last_turn = turns[-1]

    @staticmethod
    def _distance_goal(event, path, start):
        # Only count unit steps on one straight, level approach. The physical
        # destination and its IDs stay intact even when its name is unusable.
        end = event.route_index
        dx, dy, dz = (b-a for a, b in zip(path[start], path[end]))
        if (not dy and (not dx or not dz) and abs(dx) + abs(dz) == end - start
                and all(a[1] == b[1] and abs(a[0]-b[0]) + abs(a[2]-b[2]) == 1
                        for a, b in zip(path[start:end], path[start+1:end+1]))):
            event.metadata["distance_goal"] = end - start
        else:
            # No reliable distance wording for a sparse, multi-turn edge.
            # Retain the explicit task target with its failed check recorded.
            event.metadata["landmark"]["required_target"] = True


def sentence_mentions(events):
    """Use the selected source events, including all parts of a merged straight."""
    result = []
    for event in events:
        info = event["metadata"].get("landmark")
        if info and (info["status"] == "selected" or info.get("required_target")):
            result.append(dict(event_id=event["event_id"], building_id=event["source_ids"]["building_id"],
                               role=info["role"], unique=info["unique"],
                               expected_visible_span=list(info["expected_visible_span"])
                               if info["expected_visible_span"] else None))
    return result
