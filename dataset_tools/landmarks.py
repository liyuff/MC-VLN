"""Cross-check expert-camera landmark exposure independently of planned path spans."""

import json
from math import hypot


def _measure_window(index, poses, key, start, stop, *, count_rays=False):
    """Half-open frame intervals. Measure horizontal travel within each run separately."""
    spans = []
    distance = longest = 0.0
    best = None
    peak = 0.0
    in_view = blocked = fully_blocked = 0
    for i in range(start, stop):
        pose = poses[i]
        position = pose["x"], pose["y"], pose["z"]
        if count_rays:
            rays = {}
            ratio, box = index.measure(key, position, pose["yaw"], pose["pitch"], rays=rays)
            in_view += bool(rays)
            blocked += "blocked" in rays
            fully_blocked += "blocked" in rays and "clear" not in rays
        else:
            ratio, box = index.measure(key, position, pose["yaw"], pose["pitch"])
        if ratio < index.min_ratio:
            continue
        if spans and spans[-1][1] == i:
            prev = poses[i-1]
            distance += hypot(position[0] - prev["x"], position[2] - prev["z"])
            spans[-1][1] = i + 1
            longest = max(longest, distance)
        else:
            spans.append([i, i + 1])
            distance = 0.0
        if ratio > peak:
            peak = ratio
            best = dict(frame_id=i, sample_box_xyxy=box, visible_ratio=round(ratio, 5))
    result = dict(visible_frame_spans=spans, best_frame=best, longest_distance=round(longest, 5),
                  sustained=longest >= index.min_distance)
    if count_rays:
        result["occlusion"] = dict(frames_in_view=in_view, frames_with_blocked_rays=blocked,
                                   frames_all_rays_blocked=fully_blocked)
    return result


def measure_recording(sample, *, include_ordinals=True):
    """Use recorded poses and camera settings, never a predicted frame or model action."""
    settings = sample["instruction"].get("landmark_planning", {})
    if settings.get("mode") != "voxel":
        return None
    from instruction.visibility import VisibilityIndex

    world, meta = sample["world_dir"], sample["capture"]
    camera = meta["config"]
    options = {k: v for k, v in settings.items() if k != "mode"}
    options.update(width=camera["render_width"], height=camera["render_height"],
                   vertical_fov=meta["backend"].get("fov", settings["vertical_fov"]))
    index = VisibilityIndex(json.loads((world / "manifest.json").read_bytes()),
                            world / "voxels.npz", **options)
    with (sample["capture_dir"] / "states.jsonl").open(encoding="utf-8") as stream:
        poses = [json.loads(line)["pose"] for line in stream]
    timing = sample["alignment"]
    points = timing["route_points"]
    path = sample["route"]["path_world"]
    events = {e["event_id"]: e for e in timing["events"]}
    turns = [e["route_index"] for e in timing["events"]
             if e["type"] == "JUNCTION" and e["slots"]["direction"] != "straight"]

    def approach(key, at, lower, *, count_rays=False):
        # Count only the approach to this instance. Arrival or a later look
        # back at the row must never justify a decision made earlier.
        begin, distance = at, 0.0
        while begin > lower:
            a, b = path[begin - 1], path[begin]
            distance += hypot(b[0]-a[0], b[2]-a[2])
            if distance > index.lookahead:
                break
            begin -= 1
        first = points[begin]["departure_frame"] if begin in turns else None
        start = first if first is not None else points[begin]["arrival_frame"]
        stop = points[at]["arrival_frame"]
        return dict(checked_frame_span=[start, stop],
                    **_measure_window(index, poses, key, start, stop, count_rays=count_rays))

    rows = []
    for sentence in sample["instruction"]["sentences"]:
        for mention in sentence.get("landmark_mentions", ()):
            key, role = mention["building_id"], mention["role"]
            event = events[mention["event_id"]]
            at, meta = event["route_index"], event.get("metadata", {})
            lower = 0 if role == "destination" else max((t for t in turns if t < at), default=0)
            numbered = include_ordinals and ("building_ordinal" in meta or "house_ordinal" in meta)
            if numbered:
                lower = max(lower, meta["count_from_index"])
            evidence = approach(key, at, lower, count_rays=numbered)
            row = dict(sentence_id=sentence["sentence_id"], event_id=mention["event_id"],
                       building_id=key, role=role, **evidence)
            if role == "decision":
                row["visible_before_decision"] = bool(evidence["visible_frame_spans"])
            if numbered:
                kind = "building" if "building_ordinal" in meta else "house"
                ids, steps = meta[f"counted_{kind}_ids"], meta[f"counted_{kind}_indices"]
                if (not ids or len(ids) != len(steps) or len(ids) != meta[kind + "_ordinal"]
                        or (ids[-1], steps[-1]) != (key, at)):
                    raise ValueError(f"{event['event_id']}: inconsistent ordinal target")
                members = []
                for rank, (bid, step) in enumerate(zip(ids, steps), 1):
                    view = evidence if rank == len(ids) else approach(bid, step, lower, count_rays=True)
                    frames = sum(end - start for start, end in view["visible_frame_spans"])
                    members.append(dict(rank=rank, building_id=bid, route_index=step,
                                        visible_frames=frames, **view))
                row.update(count_from_index=meta["count_from_index"], counted_buildings=members)
            rows.append(row)
    return rows


def quality(rows):
    """A review flag is diagnostic. Do not turn geometric exposure into visual recognition."""
    decisions = [r for r in rows if r["role"] == "decision"]
    counted = [(r["event_id"], b) for r in rows for b in r.get("counted_buildings", ())]
    review = [dict(event_id=eid, rank=b["rank"], building_id=b["building_id"],
                   route_index=b["route_index"],
                   reason="brief_view" if b["visible_frames"] else "no_visible_frames")
              for eid, b in counted if not b["sustained"]]
    flagged = {b["event_id"] for b in review}
    report = dict(method="recorded_pose_voxel_projection", mentions=len(rows),
                  visible=sum(bool(r["visible_frame_spans"]) for r in rows),
                  sustained=sum(r["sustained"] for r in rows), decisions=len(decisions),
                  visible_before_decision=sum(r["visible_before_decision"] for r in decisions),
                  review_event_ids=[r["event_id"] for r in rows
                                    if not r["sustained"] or r["event_id"] in flagged])
    if counted:
        report.update(counted_buildings=len(counted),
                      counted_visible=sum(bool(b["visible_frames"]) for _, b in counted),
                      counted_sustained=sum(b["sustained"] for _, b in counted), ordinal_review=review)
    return report


class RecordingAudit:
    """Group verified captures by their actual and planned cameras, without filtering them."""

    def __init__(self):
        self.cameras = {}
        self.review = []
        self.paired_ids = {}
        self.rechecked = []

    def _recheck_pairs(self, sample, planning):
        """Keep legacy reports reproducible and separately check their named pairs."""
        from instruction.paired import PAIRED_TEMPLATES
        evidence = sample.get("alignment", {}).get("landmark_visibility")
        if not evidence:
            return []
        root = sample["world_dir"]
        if root not in self.paired_ids:
            buildings = json.loads((root / "manifest.json").read_bytes())["buildings"]
            if isinstance(buildings, dict):
                buildings = [dict(b, instance_id=key) for key, b in buildings.items()]
            self.paired_ids[root] = {b.get("instance_id", b.get("building_id", b.get("id")))
                                     for b in buildings if b.get("template_id") in PAIRED_TEMPLATES}
        targets = {e["event_id"] for e in evidence if e["building_id"] in self.paired_ids[root]}
        if not targets:
            return []
        inst = dict(sample["instruction"], landmark_planning=dict(planning, feature_version=2))
        updated = measure_recording(dict(sample, instruction=inst),
                                    include_ordinals=sample["capture"].get("reference_version") == 2)
        affected = [row for row in updated if row["event_id"] in targets]
        review = quality(affected)["review_event_ids"]
        self.rechecked.append(dict(episode_id=sample["index"]["episode_id"],
                                   event_ids=sorted(targets), review_event_ids=review))
        return review

    def add(self, sample, report):
        meta = sample["capture"]
        planning = sample["instruction"].get("landmark_planning", {})
        expected = planning.get("vertical_fov") if planning.get("mode") == "voxel" else None
        version = planning.get("feature_version", 1) if planning.get("mode") == "voxel" else None
        actual = meta.get("backend", {}).get("fov")
        width, height = (meta["config"][key] for key in ("render_width", "render_height"))
        camera = (width, height, actual, expected, version)
        group = self.cameras.setdefault(camera, dict(
            width=width, height=height, recorded_vertical_fov=actual, planned_vertical_fov=expected,
            landmark_feature_version=version,
            episodes=0, frames=0, actions=0, assessed=0, flagged=0,
            mentions=0, sustained=0, decisions=0, visible_before_decision=0,
            counted_buildings=0, counted_visible=0, counted_sustained=0))
        group["episodes"] += 1
        group["frames"] += report["num_frames"]
        group["actions"] += report["num_actions"]
        measured = report.get("landmark_quality")
        flags = []
        affected = []
        if measured is None:
            flags.append("no_voxel_review")
        else:
            group["assessed"] += 1
            for key in ("mentions", "sustained", "decisions", "visible_before_decision",
                        "counted_buildings", "counted_visible", "counted_sustained"):
                group[key] += measured.get(key, 0)
            if measured["review_event_ids"]:
                flags.append("brief_or_missing_view")
            if version == 1:
                affected = self._recheck_pairs(sample, planning)
                if affected:
                    flags.append("paired_feature_not_sustained")
            if meta.get("reference_version") != 2 and any(
                    "building_ordinal" in e.get("metadata", {}) or "house_ordinal" in e.get("metadata", {})
                    for e in sample["alignment"]["events"]):
                flags.append("legacy_ordinal_not_measured")
        if actual is None:
            flags.append("unknown_recorded_fov")
        elif expected is not None and actual != expected:
            flags.append("fov_mismatch")
        if "duplicate_of" in sample["instruction"]:
            flags.append("duplicate_wording")
        if flags:
            group["flagged"] += 1
            events = list(dict.fromkeys((measured or {}).get("review_event_ids", []) + affected))
            self.review.append(dict(episode_id=sample["index"]["episode_id"], flags=flags,
                                    events=events))

    def summary(self):
        return dict(cameras=list(self.cameras.values()), review=self.review,
                    legacy_pair_rechecks=self.rechecked)
