"""Cross-check references, world geometry and recorded time windows in a split dataset."""
from __future__ import annotations

import hashlib
from io import BytesIO
from itertools import accumulate
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock

from common.world_context import WorldContext
from common.obstacle_labels import validate_obstacles
from world_generation.obstacles import gap_offsets
from common.interactions import validate_interactions
from route_generation.dynamic import validate_dynamic

SPLITS = ("train", "val_seen", "val_unseen", "test")
IDS = ("episode_id", "world_id", "route_id", "instruction_id", "capture_id")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def save_hash(save):
    files = sorted(p for p in save.rglob("*") if p.is_file())
    require(files and (save / "level.dat").is_file(), "No world save")
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(save).as_posix().encode() + b"\0")
        digest.update(_file_digest(path))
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


def _matching_edge(graph, start, end, sid, points):
    return next((edge for edge in graph.get_edges(start, end)
                 if edge.road_segment_id == sid and edge.distance == len(points)-1
                 and edge.path_from(start) == points), None)


def _road_steps(geometry, route):
    """Bind each scored road, including entrance connectors, to its directed grid path."""
    keys, distances = route["anchor_ids"], route["edge_distances"]
    rid = route.get("route_id", "route")
    require(isinstance(keys, list) and all(isinstance(k, str) for k in keys)
            and isinstance(distances, list) and len(keys) == len(distances)+1 and distances
            and all(type(n) is int and n > 0 for n in distances)
            and sum(distances) == route["num_steps"], f"{rid}: invalid edge distances")
    require(keys[0] == route.get("start_anchor_id", keys[0])
            and keys[-1] == route.get("goal_anchor_id", keys[-1]), f"{rid}: invalid start/goal")
    manifest = geometry.manifest
    if "schema_version" not in manifest and not manifest["road_network"].get("segments"):
        return set()  # Older geometry-only inputs have no declared road network.
    ids = route.get("road_segment_ids")
    require(isinstance(ids, list) and len(ids) == len(distances), f"{rid}: invalid road segment count")
    graph = geometry.reference_graph
    anchors = route.get("anchors")
    if anchors is not None:
        if isinstance(anchors, dict):
            anchors = [anchors.get(key) for key in keys]
        require(len(anchors) == len(keys), f"{rid}: invalid anchor count")
        for key, anchor, step in zip(keys, anchors, accumulate(distances, initial=0)):
            source = graph.anchors.get(key)
            require(isinstance(anchor, dict) and anchor.get("anchor_id", key) == key
                    and source is not None
                    and all(anchor[field] == getattr(source, field)
                            for field in ("source_id", "source_kind", "anchor_type") if field in anchor)
                    and anchor.get("world_pos") == route["path_world"][step]
                    and anchor.get("grid_pos", route["path_grid"][step]) == route["path_grid"][step],
                    f"{rid}: anchor {key} does not match path at step {step}")
    indices, cursor, count = set(), 0, 0
    for i, (sid, n) in enumerate(zip(ids, distances)):
        start, end = keys[i:i+2]
        points = tuple(map(tuple, route["path_grid"][cursor:cursor+n+1]))
        edge = _matching_edge(graph, start, end, sid, points)
        # A standalone sampler may have allowed a longer entrance connector.
        # Its length is bounded by this edge, even in pre-versioned exports.
        if edge is None and any(k.startswith("building:") for k in (start, end)):
            extended = WorldContext(manifest, geometry=geometry).graph(max_connector_distance=n)
            edge = _matching_edge(extended, start, end, sid, points)
        require(edge is not None, f"{rid}: road segment {i+1} ({sid}) does not match "
                                  f"{start} -> {end} at steps {cursor}..{cursor+n}")
        if edge.diagonal:
            indices.update(range(cursor+1, cursor+n+1))
            count += 1
        cursor += n
    distance = cursor + len(indices)*(math.sqrt(2)-1)
    if geometry.diagonals or "diagonal_segments" in route or "length_blocks" in route:
        require(route.get("diagonal_segments") == count
                and math.isclose(route.get("length_blocks", -1), distance), "Invalid diagonal statistics")
    return indices


def check_path(scene, route):
    geometry, obstacles = scene
    validate_obstacles(route, obstacles)
    validate_dynamic(route, {"dynamic_obstacles": geometry.dynamic_obstacles})
    # Gap offsets run along the positive world axis. On a reverse traversal
    # the asymmetric two-block pit starts before its labeled center.
    centers = {o["path_index"] + t * sum(o["direction"])
               for o in route.get("obstacles", []) for t in gap_offsets(o) or (0,)}
    validate_interactions(route, {"interactions": geometry.interactions,
                                  "spec": {"max_trigger_distance": geometry.max_trigger_distance}})
    ox, y, oz = geometry.origin
    require(len(route["path_grid"]) == len(route["path_world"]) == route["num_steps"]+1, "Route length")
    diagonal = _road_steps(geometry, route)
    for i, (x, z) in enumerate(route["path_grid"]):
        require(type(x) is int and type(z) is int
                and route["path_world"][i] == [x+ox, geometry.feet_at(x+ox, z+oz), z+oz]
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


def _world_hashes(folder):
    return {"manifest.json": _file_digest(folder / "manifest.json").hex(),
            "voxels.npz": _file_digest(folder / "voxels.npz").hex(),
            "save": save_hash(folder / "save")}


class WorldPreflight:
    """One evaluation batch. Reuse expensive chunk decoding, never trust a directory name alone."""

    def __init__(self):
        self._verified = {}
        self._lock = Lock()

    def _check(self, folder, world_id, hashes):
        with self._lock:
            if folder not in self._verified:
                verify_world(folder, world_id)
                self._verified[folder] = hashes.copy()
            else:
                require(self._verified[folder] == hashes,
                        f"{world_id}: world changed after preflight")

    @classmethod
    def prepare(cls, root, episode_ids):
        """Check a selection before its first model call. No process-wide or persistent cache."""
        root = Path(root).resolve()
        pending = {episode_ids} if isinstance(episode_ids, str) else set(episode_ids)
        require(pending, "No episodes selected for preflight")
        batch, snapshots = cls(), {}
        for row in _rows(root):
            if row["episode_id"] in pending:
                _checked_sample(root, row, batch, snapshots)
                pending.remove(row["episode_id"])
        require(not pending, f"Unknown episodes: {sorted(pending)}")
        return batch


def load_sample(root, episode_id, *, preflight=None):
    """Reject mismatched labels before simulation, image rendering or a paid request."""
    root = Path(root).resolve()
    for row in _rows(root):
        if row["episode_id"] == episode_id:
            return _checked_sample(root, row, preflight, {})
    raise KeyError(episode_id)


def _checked_sample(root, row, preflight, snapshots):
    data = _load(root, row)
    folder, wid = data["world_dir"], row["world_id"]
    report = read(data["capture_dir"] / "validation.json")
    version = data["capture"].get("reference_version")
    if wid not in snapshots:
        snapshots[wid] = _world_hashes(folder)
    hashes = snapshots[wid]
    if "reference_version" in data["capture"]:
        for name, digest in _reference_hashes(data, hashes).items():
            require(report["sha256"].get(name) == digest,
                    f"{row['episode_id']}/{row['route_id']}: {name} changed after validation")
    # v1 did not bind the voxels or playable save. Decode them even for legacy
    # readers outside evaluation. Each rollout still checks current file bytes.
    if preflight is not None or version != 2:
        (preflight if preflight is not None else WorldPreflight())._check(folder, wid, hashes)
    if version is None:
        check_path(world_geometry(read(folder / "manifest.json")), data["route"])
        require(verify_capture(root, row) == report, "Validation report mismatch")
    return data


def _reference_hashes(sample, world_hashes=None):
    version = sample["capture"]["reference_version"]
    require(type(version) is int and version in (1, 2), "Unsupported reference version")
    folder = sample["world_dir"]
    if version == 2:
        hashes = dict(world_hashes if world_hashes is not None else _world_hashes(folder))
    else:
        hashes = {"manifest.json": _file_digest(folder / "manifest.json").hex()}
    paths = [sample["route_dir"] / "route.json", sample["route_dir"] / "instruction.json",
             sample["capture_dir"] / "capture.json", sample["capture_dir"] / "alignment.json"]
    hashes.update({p.name: _file_digest(p).hex() for p in paths})
    return hashes


def _check_landmark_sources(sample):
    """Bind named landmarks to the map and recompute numbered prefixes on the outward path."""
    from instruction.events import PASS_DISTANCE
    from instruction.house_ordinals import count_templates

    route = sample["route"]
    events = sample["alignment"]["events"]
    manifest = read(sample["world_dir"] / "manifest.json")
    selected = [e for e in events if e.get("metadata", {}).get("landmark", {}).get("status") == "selected"]
    if manifest.get("spec", {}).get("ordinal_mode") == "on":
        require(any("building_ordinal" in e["metadata"] for e in selected),
                f"{route['route_id']}: missing selected ordinal landmark")
    numbered = [e for e in events if "building_ordinal" in e.get("metadata", {})]
    if not selected and not numbered:
        return
    scene = WorldContext(manifest).scene
    for event in selected:
        meta = event["metadata"]
        if "building_ordinal" in meta or "house_ordinal" in meta:
            continue
        building = scene.buildings.get(event["source_ids"].get("building_id"))
        require(building, f"{event['event_id']}: unknown landmark")
        names = {building["building_ref"]}
        if event["type"] in ("ARRIVE", "WAYPOINT"):
            names.add("that " + building["building_ref"].removeprefix("the "))
        ref = meta.get("road_relation", event["slots"]).get("building_ref")
        require(ref in names, f"{event['event_id']}: landmark name disagrees with map")
    if not numbered:
        return
    end = route.get("turnaround_index", route["num_steps"])
    path = [(x, z) for x, _, z in route["path_world"][:end+1]]
    require(scene.ordinal_mode == "on", "Ordinal labels require an ordinal map")
    expected = {(step, bid): (phrase, evidence)
                for step, bid, phrase, evidence in count_templates(path, scene, PASS_DISTANCE)}
    for event in numbered:
        item = expected.get((event["route_index"], event["source_ids"]["building_id"]))
        require(item and item[0] == event["slots"]["building_ref"]
                and all(event["metadata"].get(k) == v for k, v in item[1].items()),
                f"{route['route_id']}/{event['event_id']}: ordinal evidence disagrees with map or path")


def _check_labels(route, inst, timing, n):
    from instruction.validation import check_events, check_sentence_windows
    if "difficulty" in route:
        require(route["difficulty"]["instruction"] == inst.get("instruction_difficulty", "custom"),
                f"{route['route_id']}: instruction difficulty does not match the route label")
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
        require(inst["granularity"] in ("anchor", "natural", "decision"), "Unknown instruction granularity")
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


def _frame_digest(folder, count, width, height):
    """Decode the bytes we hash. Consume results in frame order, including errors."""
    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image

    def check(i):
        payload = (folder / f"{i:06d}.png").read_bytes()
        with Image.open(BytesIO(payload)) as image:
            require(image.format == "PNG" and image.mode == "RGB" and image.size == (width, height),
                    f"Invalid image {i}")
            image.load()
        return hashlib.sha256(payload).digest()

    digest = hashlib.sha256()
    # Keep at most four full-HD decodes in flight. A large single frame or
    # short recording needs no thread pool. Bound the queue even on Python 3.10.
    workers = min(4, os.cpu_count() or 1, 4 * 1920 * 1080 // (width * height))
    if count < 16 or workers <= 1:
        for part in map(check, range(count)):
            digest.update(part)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for start in range(0, count, 64):
                for part in pool.map(check, range(start, min(count, start + 64))):
                    digest.update(part)
    return digest.hexdigest()


def verify_capture(root, row, *, world_hashes=None):
    from capture import CaptureConfig, Pose, RouteFollower
    from capture.obstacles import check_crossings
    from capture.gates import check_gate_passages
    from capture.dynamic import check_dynamic_passages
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
    _check_landmark_sources(sample)
    # Pre-v2 recordings of solid jumps used laterally shifted motion targets.
    settings = {"jump_path_version": 1, **meta["config"]}
    config = CaptureConfig(map_dir=sample["world_dir"], world_dir="save", **settings)
    check_obstacle_hints(route, inst, events=timing["events"])
    obstacles = route.get("obstacles", ())
    gates = route.get("interactions", ())
    dynamic = route.get("dynamic_obstacles", ())
    follower = RouteFollower(route["path_world"], config, obstacles, gates, dynamic)
    phases, forward = [], []
    positions, jumps, uses, views = [], [], [], []
    require(sum(1 for _ in (cap / "frames").iterdir()) == n, "Unexpected frame count")
    with (cap / "states.jsonl").open(encoding="utf-8") as stream:
        count = 0
        for i, line in enumerate(stream):
            state = json.loads(line)
            name = f"frames/{i:06d}.png"
            require(state["frame_id"] == state["sim_step"] == i and state["image_path"] == name and
                    not state["terminated"] and not state["truncated"], f"Invalid observation {i}")
            require(all(math.isfinite(v) for v in state["pose"].values()), f"Invalid pose {i}")
            pose = Pose(**state["pose"])
            action = follower.update(pose, i, dynamic_phases=state.get("dynamic_phases"))
            if dynamic:
                require(action.phase == state["progress"]["phase"], f"Incorrect dynamic progress {i}")
                phases.append(state.get("dynamic_phases"))
                forward.append(action.action["forward"])
            if obstacles or gates or dynamic:
                positions.append(pose.position)
                views.append((pose.yaw, pose.pitch))
                if not action.done:
                    jumps.append(action.action.get("jump", 0))
                    uses.append(action.action.get("use", 0))
            require(action.route_index == state["progress"]["route_index"]
                    and action.done == state["progress"]["done"] == (i == n-1), f"Bad route progress {i}")
            count += 1
        require(count == n and follower.done, "Incomplete states")
    frames_sha = _frame_digest(cap / "frames", n, config.render_width, config.render_height)
    with (cap / "actions.jsonl").open(encoding="utf-8") as stream:
        count = 0
        for i, line in enumerate(stream):
            a = json.loads(line)
            require(a["step_id"] == a["from_frame_id"] == i and a["to_frame_id"] == i+1 and
                    a["repeat"] == 1 and isinstance(a["action"], dict) and a["action"], f"Bad transition {i}")
            if dynamic:
                require(forward[i] == a["action"].get("forward", 0), f"Incorrect wait or advance at {i}")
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
    checksums = _reference_hashes(sample, world_hashes) if "reference_version" in meta else {}
    for name in ("states.jsonl", "actions.jsonl", "capture.json", "alignment.json"):
        if name not in checksums:
            checksums[name] = hashlib.sha256((cap / name).read_bytes()).hexdigest()
    report = dict(status="passed", capture_id=row["capture_id"], num_frames=n, num_actions=n-1,
                  num_sentences=len(inst["sentences"]), final_error_xz=round(math.hypot(pose.x-x, pose.z-z), 5),
                  frames_sha256_tree=frames_sha, sha256=checksums)
    # Pre-v2 reports described only the spoken target. Do not rewrite old captures.
    evidence = measure_recording(sample, include_ordinals=meta.get("reference_version") == 2)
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
    if dynamic:
        passages = check_dynamic_passages(route, positions, phases, turnaround=timing.get("turnaround_frame"))
        require(all(p["passed"] for p in passages), f"Invalid expert dynamic crossings: {passages}")
        require(timing.get("dynamic_passages") == passages, "Dynamic timing mismatch")
        report["dynamic_passages"] = passages
    return report


def _verify_splits(root, samples, outbound, *, groups=None, overlap=None):
    from .partition import check_overlap, layouts
    if groups is None:
        groups = {name: read(root / "splits" / (name + ".json")) for name in SPLITS}
    ids, worlds, routes = set(), {}, set()
    for split in SPLITS:
        group = groups[split]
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
    if worlds["val_unseen"] or worlds["test"] or overlap is not None:
        layout = layouts(root, set().union(*worlds.values()))
        assigned = {}
        for split in ("train", "val_unseen", "test"):
            for wid in worlds[split]:
                require(assigned.setdefault(layout[wid], split) == split,
                        f"World layout leakage across splits: {wid}")
        if overlap is not None:
            check_overlap(root, samples, groups, layout, overlap)
    return groups


def verify_dataset(directory, *, overlap=None, audit=False):
    from .landmarks import RecordingAudit
    if audit:
        evidence = RecordingAudit()
    root = Path(directory).resolve()
    worlds, samples, routes, instructions, captures = {}, {}, {}, {}, set()
    outbound, snapshots = {}, {}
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
            snapshots[wid] = _world_hashes(data["world_dir"])
        check_path(worlds[wid], data["route"])
        outbound[rid] = outbound_key(data["route"])
        report = verify_capture(root, row, world_hashes=snapshots[wid])
        require(read(data["capture_dir"] / "validation.json") == report, "Validation report mismatch")
        if audit:
            evidence.add(data, report)
    require(samples, "Empty dataset")
    groups = _verify_splits(root, samples, outbound, overlap=overlap)
    for area, ids in (("worlds", worlds), ("routes", routes), ("captures", captures)):
        require({p.name for p in (root / area).iterdir()} == set(ids), "Unindexed entries in " + area)
    result = dict(worlds=len(worlds), routes=len(routes), captures=len(captures), episodes=len(samples))
    if audit:
        result.update(splits={k: len(v) for k, v in groups.items()},
                      distinct_outbound_paths=len(set(outbound.values())), **evidence.summary())
    return result
