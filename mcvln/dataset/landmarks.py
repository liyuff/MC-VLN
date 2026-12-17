"""Cross-check expert-camera landmark exposure independently of planned path spans."""

import json
from math import hypot


def _measure_window(index, poses, key, start, stop):
    """Half-open frame intervals. Measure horizontal travel within each run separately."""
    spans = []
    distance = longest = 0.0
    best = None
    peak = 0.0
    for i in range(start, stop):
        pose = poses[i]
        position = pose["x"], pose["y"], pose["z"]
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
    return dict(visible_frame_spans=spans, best_frame=best, longest_distance=round(longest, 5),
                sustained=longest >= index.min_distance)


def measure_recording(sample):
    """Use recorded poses and camera settings, never a predicted frame or model action."""
    settings = sample["instruction"].get("landmark_planning", {})
    if settings.get("mode") != "voxel":
        return None
    from ..instruction.visibility import VisibilityIndex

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
    rows = []
    for sentence in sample["instruction"]["sentences"]:
        for mention in sentence.get("landmark_mentions", ()):
            key, role = mention["building_id"], mention["role"]
            at = events[mention["event_id"]]["route_index"]
            # Limit evidence to this approach. At a decision, even the first frame
            # taken while turning is too late to justify a cue for that turn.
            lower = 0 if role == "destination" else max((t for t in turns if t < at), default=0)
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
            evidence = _measure_window(index, poses, key, start, stop)
            row = dict(sentence_id=sentence["sentence_id"], event_id=mention["event_id"],
                       building_id=key, role=role, checked_frame_span=[start, stop], **evidence)
            if role == "decision":
                row["visible_before_decision"] = bool(evidence["visible_frame_spans"])
            rows.append(row)
    return rows


def quality(rows):
    """A review flag is diagnostic. Do not turn geometric exposure into visual recognition."""
    decisions = [r for r in rows if r["role"] == "decision"]
    return dict(method="recorded_pose_voxel_projection", mentions=len(rows),
                visible=sum(bool(r["visible_frame_spans"]) for r in rows),
                sustained=sum(r["sustained"] for r in rows), decisions=len(decisions),
                visible_before_decision=sum(r["visible_before_decision"] for r in decisions),
                review_event_ids=[r["event_id"] for r in rows if not r["sustained"]])
