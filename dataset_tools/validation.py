"""Cross-check references, world geometry and recorded time windows in a split dataset."""
from __future__ import annotations

import hashlib
from itertools import accumulate
import json
import math
from pathlib import Path
import re
import subprocess
import sys

from common.world_context import WorldContext
from common.obstacle_labels import validate_obstacles
from common.interactions import validate_interactions

SPLITS = ("train", "val_seen", "val_unseen", "test")
IDS = ("episode_id", "world_id", "route_id", "instruction_id", "capture_id")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_hash(save):
    files = sorted(p for p in save.rglob("*") if p.is_file())
    require(files and (save / "level.dat").is_file(), "No world save")
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(save).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_world(folder, world_id):
    require(folder.name == world_id, "World directory and ID disagree")
    manifest = read(folder / "manifest.json")
    require(manifest["files"]["world_dir"] == "save", "Invalid world save path")
    run = subprocess.run(
        [sys.executable, "-B", "-m", "generation", "verify-map", "--map-dir", str(folder), "--json-stdout"],
        cwd=Path(__file__).resolve().parents[1] / "world_generation",
        capture_output=True, encoding="utf-8", errors="replace",
    )
    require(run.returncode == 0 and json.loads(run.stdout)["status"] == "ok",
            "Invalid Minecraft save or voxels: " + (run.stderr or run.stdout)[-800:])
    return world_geometry(manifest)


def world_geometry(manifest):
    """Reuse the verified world geometry and obstacle lanes across all its routes."""
    world = manifest if isinstance(manifest, WorldContext) else WorldContext(manifest)
    return world.geometry, world.obstacles


def _diagonal_steps(geometry, route):
    """Authorize unit diagonals only on the declared edge and in order."""
    if not geometry.diagonals:
        return set()
    from route_generation.road_graph import diagonal_path
    ids, distances = route["road_segment_ids"], route["edge_distances"]
    require(len(ids) == len(distances) and sum(distances) == route["num_steps"],
            "Invalid edge distances")
    indices, cursor, count = set(), 0, 0
    for sid, n in zip(ids, distances):
        require(type(n) is int and n > 0, "Invalid segment length")
        if sid in geometry.diagonals:
            expected = diagonal_path(geometry.diagonals[sid], geometry.origin, geometry)
            actual = tuple(map(tuple, route["path_grid"][cursor:cursor+n+1]))
            require(expected and actual in (expected, expected[::-1]), "Invalid diagonal crossing")
            indices.update(range(cursor+1, cursor+n+1))
            count += 1
        cursor += n
    distance = cursor + len(indices)*(math.sqrt(2)-1)
    require(route.get("diagonal_segments") == count
            and math.isclose(route.get("length_blocks", -1), distance), "Invalid diagonal statistics")
    return indices


def check_path(scene, route):
    geometry, obstacles = scene
    validate_obstacles(route, obstacles)
    centers = {o["path_index"] for o in route.get("obstacles", [])}
    validate_interactions(route, {"interactions": geometry.interactions,
                                  "spec": {"max_trigger_distance": geometry.max_trigger_distance}})
    ox, y, oz = geometry.origin
    require(len(route["path_grid"]) == len(route["path_world"]) == route["num_steps"]+1, "Route length")
    diagonal = _diagonal_steps(geometry, route)
    for i, (x, z) in enumerate(route["path_grid"]):
        require(type(x) is int and type(z) is int
                and route["path_world"][i] == [x+ox, y, z+oz]
                and ((x, z) in geometry.centers if i in centers else geometry.is_clear((x, z))),
                f"Invalid route point {i}")
        if i:
            u,v = route["path_grid"][i-1]
            require(i in diagonal or abs(x-u)+abs(z-v) == 1, f"Discontinuous route at {i}")
    if route.get("task") == "return_to_start":
        _check_return_path(route)


def _check_return_path(route):
    turn = route["turnaround_index"]
    distances, ids = route["edge_distances"], route["anchor_ids"]
    half = len(distances) // 2
    require(type(turn) is int and turn > 0 and route["num_steps"] == 2 * turn
            and half > 0 and len(distances) == 2 * half and len(ids) == 2 * half + 1
            and all(type(d) is int and d > 0 for d in distances) and sum(distances[:half]) == turn,
            "Invalid turnaround or outbound edge lengths")
    require(route["path_grid"][turn] != route["path_grid"][0]
            and ids[0] == route["start_anchor_id"] == route["goal_anchor_id"]
            and ids[half] == route["turnaround_anchor_id"], "Invalid return endpoints")
    for key in ("path_grid", "path_world", "anchor_ids", "edge_distances", "road_segment_ids"):
        if key in route:
            require(route[key] == route[key][::-1], f"Return does not retrace {key}")
    anchors = route.get("anchors")
    if isinstance(anchors, list):
        require(anchors == anchors[::-1] and [a["anchor_id"] for a in anchors] == ids,
                "Inconsistent return anchors")
    if "road_segment_ids" in route:
        require(len(route["road_segment_ids"]) == len(distances), "Inconsistent return road segments")


def outbound_key(route):
    """A forward-only route and its round trip must stay in the same split."""
    end = route["turnaround_index"] if route.get("task") == "return_to_start" else route["num_steps"]
    path = route["path_grid"][:end + 1]
    return route["world_id"], hashlib.sha256(json.dumps(path).encode()).digest()


def _rows(root):
    with (root / "index.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def _load(root, row):
    for key in IDS:
        require(isinstance(row.get(key), str) and re.fullmatch(key[:-3] + r"_[0-9]{6,}", row[key]),
                "Invalid index field: " + key)
    world = root / "worlds" / row["world_id"]
    ref = root / "routes" / row["route_id"]
    cap = root / "captures" / row["capture_id"]
    route, inst = read(ref / "route.json"), read(ref / "instruction.json")
    capture, timing = read(cap / "capture.json"), read(cap / "alignment.json")
    for k in ("world_id", "route_id"):
        require(row[k] == route[k] == inst[k] == capture[k], "Inconsistent " + k)
    require(row["instruction_id"] == inst["instruction_id"] == timing["instruction_id"] == capture["instruction_id"]
            and row["capture_id"] == capture["capture_id"], "Mislinked labels or recording")
    require(capture["status"] == "completed" and inst["language"] == "en", "Incomplete recording or wrong language")
    return dict(index=row, world_dir=world, route_dir=ref, capture_dir=cap, route=route,
                instruction=inst, capture=capture, alignment=timing)


def load_sample(root, episode_id):
    """Read one logical training example, resolving global IDs relative to the root."""
    root = Path(root).resolve()
    for row in _rows(root):
        if row["episode_id"] == episode_id:
            return _load(root, row)
    raise KeyError(episode_id)


def _check_labels(route, inst, timing, n):
    from instruction.validation import check_events, check_sentence_windows
    events, sentences = timing["events"], inst["sentences"]
    distances = route["edge_distances"]
    require(len(distances) == len(route["anchor_ids"])-1 > 0, "Inconsistent edge count")
    turn = None
    if route.get("task") == "return_to_start":
        turn = route["turnaround_index"]
        require(all(inst.get(k) == route[k] for k in ("task", "turnaround_index", "turnaround_anchor_id"))
                and timing.get("task") == route["task"] and timing.get("turnaround_index") == turn
                and timing.get("turnaround_frame") == timing["route_points"][turn]["arrival_frame"],
                "Inconsistent turnaround metadata")
        types = [e["type"] for e in events]
        require(types[-2:] == ["WAYPOINT", "RETURN_TO_START"] and "ARRIVE" not in types
                and types.count("WAYPOINT") == types.count("RETURN_TO_START") == 1
                and events[-2]["path_span"] == [turn, turn] and events[-1]["path_span"] == [turn, 2*turn],
                "Invalid turnaround or return event")
        require(len(sentences) >= 2 and sentences[-2].get("group_id") == "WAYPOINT"
                and sentences[-1].get("group_id") == "RETURN_TO_START"
                and all(s.get("group_id") != "RETURN_TO_START" for s in sentences[:-1])
                and sentences[-1]["event_span"] == [len(events)-1, len(events)],
                "Expected a single instruction for the complete return")
        distances = distances[:len(distances)//2] + [turn]
    else:
        require(inst.get("task") != "return_to_start" and all(e["type"] != "RETURN_TO_START" for e in events),
                "Return instruction on a one-way route")
    ends = list(accumulate(distances))
    # Old captures contain one label per anchor interval but may lack full
    # event metadata. New labels also carry their granularity and template IDs.
    if "granularity" in inst:
        require(inst["granularity"] in ("anchor", "decision"), "Unknown instruction granularity")
        path = route["path_world"]
        check_events(path[:turn+1] if turn is not None else path, events, turn is not None)
        ends = check_sentence_windows(route, inst, events, ends, turn is not None)
    require(len(timing["sentences"]) == len(sentences) == len(ends), "Wrong sentence count")
    require(inst["text"] == " ".join(s["text"] for s in sentences), "Instruction text mismatch")
    path = event = frame = 0
    for i, (s, label) in enumerate(zip(sentences, timing["sentences"])):
        stop = ends[i]
        a, b = s["event_span"]
        require(event == a < b <= len(events) and s["event_ids"] == [e["event_id"] for e in events[a:b]]
                and s["path_span"] == [path, stop] and s["text"] == inst["text"][slice(*s["char_span"])],
                f"Sentence reference mismatch at {i}")
        require(all(label[k] == s[k] for k in ("sentence_id", "event_ids", "event_span", "path_span")),
                "Incorrect sentence in alignment")
        point = timing["route_points"][stop]
        boundary = point["departure_frame"]
        if stop == turn or boundary is None:
            boundary = point["arrival_frame"]
        end = n if i == len(sentences)-1 else boundary
        require(frame < end and label["frame_span"] == [frame, end]
                and label["action_span"] == [frame, min(n-1, end)], f"Gap or overlap at sentence {i}")
        path, event, frame = stop, b, end
    require((path, event, frame) == (route["num_steps"], len(events), n), "Incomplete labels")


def verify_capture(root, row):
    from PIL import Image
    from capture import CaptureConfig, Pose, RouteFollower
    from capture.obstacles import check_crossings
    from capture.gates import check_gate_passages
    from instruction.obstacles import check_obstacle_hints
    from .landmarks import measure_recording, quality
    sample = _load(root, row)
    route, inst = sample["route"], sample["instruction"]
    cap, meta, timing = sample["capture_dir"], sample["capture"], sample["alignment"]
    n = meta["num_frames"]
    require(n == meta["num_actions"]+1 > 0 and timing["frame_count"] == n, "Frame count mismatch")
    require((meta["frames_dir"], meta["states_path"], meta["actions_path"], meta["alignment_path"]) ==
            ("frames", "states.jsonl", "actions.jsonl", "alignment.json"), "Non-portable recording paths")
    _check_labels(route, inst, timing, n)
    config = CaptureConfig(map_dir=sample["world_dir"], world_dir="save", **meta["config"])
    check_obstacle_hints(route, inst, events=timing["events"])
    obstacles = route.get("obstacles", ())
    gates = route.get("interactions", ())
    follower = RouteFollower(route["path_world"], config, obstacles, gates)
    positions, jumps, uses, views = [], [], [], []
    require(sum(1 for _ in (cap / "frames").iterdir()) == n, "Unexpected frame count")
    digest = hashlib.sha256()
    with (cap / "states.jsonl").open(encoding="utf-8") as stream:
        count = 0
        for i, line in enumerate(stream):
            state = json.loads(line)
            name = f"frames/{i:06d}.png"
            require(state["frame_id"] == state["sim_step"] == i and state["image_path"] == name and
                    not state["terminated"] and not state["truncated"], f"Invalid observation {i}")
            require(all(math.isfinite(v) for v in state["pose"].values()), f"Invalid pose {i}")
            pose = Pose(**state["pose"])
            action = follower.update(pose, i)
            if obstacles or gates:
                positions.append(pose.position)
                views.append((pose.yaw, pose.pitch))
                if not action.done:
                    jumps.append(action.action.get("jump", 0))
                    uses.append(action.action.get("use", 0))
            require(action.route_index == state["progress"]["route_index"]
                    and action.done == state["progress"]["done"] == (i == n-1), f"Bad route progress {i}")
            with (cap / name).open("rb") as image_file:
                digest.update(hashlib.sha256(image_file.read()).digest())
                image_file.seek(0)
                with Image.open(image_file) as image:
                    require(image.format == "PNG" and image.mode == "RGB" and
                            image.size == (config.render_width, config.render_height), f"Invalid image {i}")
                    image.load()
            count += 1
        require(count == n and follower.done, "Incomplete states")
    with (cap / "actions.jsonl").open(encoding="utf-8") as stream:
        count = 0
        for i, line in enumerate(stream):
            a = json.loads(line)
            require(a["step_id"] == a["from_frame_id"] == i and a["to_frame_id"] == i+1 and
                    a["repeat"] == 1 and isinstance(a["action"], dict) and a["action"], f"Bad transition {i}")
            if obstacles:
                require(i < len(jumps) and a["action"].get("jump", 0) == jumps[i],
                        f"Unexpected or missing jump at {i}")
            if gates:
                require(i < len(uses) and a["action"].get("use", 0) == uses[i],
                        f"Unexpected or missing interaction at {i}")
            count += 1
        require(count == n-1, "Action count mismatch")
    expected = follower.alignment(timing["events"], n)
    require(timing["route_complete"] and timing["route_points"] == expected["route_points"], "Point timing mismatch")
    for event, window in zip(timing["events"], expected["events"]):
        require(all(event[k] == v for k,v in window.items()), "Event timing mismatch")
    x, _, z = route["path_world"][-1]
    checksums = {name: hashlib.sha256((cap / name).read_bytes()).hexdigest()
                 for name in ("states.jsonl", "actions.jsonl", "capture.json", "alignment.json")}
    report = dict(status="passed", capture_id=row["capture_id"], num_frames=n, num_actions=n-1,
                  num_sentences=len(inst["sentences"]), final_error_xz=round(math.hypot(pose.x-x, pose.z-z), 5),
                  frames_sha256_tree=digest.hexdigest(), sha256=checksums)
    evidence = measure_recording(sample)
    require(timing.get("landmark_visibility") == evidence, "Landmark exposure differs from recorded poses")
    if evidence is not None:
        report["landmark_quality"] = quality(evidence)
    if obstacles:
        passages = check_crossings(route, positions, jumps, hinted=inst["obstacle_hint"],
                                   turnaround=timing.get("turnaround_frame"), expert=True)
        for passage in passages:
            require(passage["passed"], f"Invalid expert obstacle passage: {passage}")
        report["obstacle_passages"] = passages
    if gates:
        passages = check_gate_passages(route, positions, uses, turnaround=timing.get("turnaround_frame"),
                                       views=views)
        for passage in passages:
            require(passage["passed"], f"Invalid expert gate passage: {passage}")
        require(timing.get("interaction_passages") == passages, "Interaction timing mismatch")
        report["interaction_passages"] = passages
    return report


def _verify_splits(root, samples, outbound):
    ids, worlds, routes = set(), {}, set()
    for split in SPLITS:
        group = read(root / "splits" / (split + ".json"))
        require(isinstance(group, list) and len(group) == len(set(group)) and set(group) <= samples.keys()
                and ids.isdisjoint(group), "Unknown or repeated episode ID: " + split)
        ids.update(group)
        used = {outbound[samples[e]["route_id"]] for e in group}
        require(routes.isdisjoint(used), "Captures of one route cross splits")
        routes.update(used)
        worlds[split] = {samples[e]["world_id"] for e in group}
    require(ids == samples.keys(), "An episode has no split")
    require(worlds["val_seen"] <= worlds["train"], "val_seen is outside the training worlds")
    require(worlds["val_unseen"].isdisjoint(worlds["train"]) and
            worlds["test"].isdisjoint(worlds["train"] | worlds["val_unseen"]), "World leakage across splits")


def verify_dataset(directory):
    root = Path(directory).resolve()
    worlds, samples, routes, instructions, captures = {}, {}, {}, {}, set()
    outbound = {}
    for row in _rows(root):
        data = _load(root, row)
        eid, wid, rid, iid, cid = (row[k] for k in IDS)
        require(eid not in samples and cid not in captures, "Duplicate episode or capture")
        samples[eid] = row
        captures.add(cid)
        require(routes.setdefault(rid, (wid, iid)) == (wid, iid) and instructions.setdefault(iid, rid) == rid,
                "Conflicting global IDs")
        if wid not in worlds:
            worlds[wid] = verify_world(data["world_dir"], wid)
        check_path(worlds[wid], data["route"])
        outbound[rid] = outbound_key(data["route"])
        report = verify_capture(root, row)
        require(read(data["capture_dir"] / "validation.json") == report, "Validation report mismatch")
    require(samples, "Empty dataset")
    _verify_splits(root, samples, outbound)
    for area, ids in (("worlds", worlds), ("routes", routes), ("captures", captures)):
        require({p.name for p in (root / area).iterdir()} == set(ids), "Unindexed entries in " + area)
    return dict(worlds=len(worlds), routes=len(routes), captures=len(captures), episodes=len(samples))
