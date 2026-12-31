"""Independent replay of live scoreboard evidence and both physical trajectories."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path

from capture.backend import CaptureBackendError
from capture.dynamic import check_dynamic_passages
from dataset_tools import verify_dataset

# Trusted reference build of mcprec 6.13, independent of recorded metadata.
SOURCE = "integrated_server_scoreboard:mcvln_tick"
WARMUP = 210
JAR_SHA256 = "ec966a21a7bfc82ce56c4980649dc351254d4bb4d69ab08f5f836f1aa02afe30"


def evidence_dir(dataset):
    root = Path(dataset).resolve()
    return root.with_name(root.name + ".evidence")


def sampler_hash(runtime_root=None):
    """Read the trusted sampler build without importing the recording adapter."""
    raw = runtime_root if runtime_root is not None else os.environ.get("MCVLN_RUNTIME_ROOT")
    if not raw or not Path(raw).is_absolute():
        raise RuntimeError("Provide the absolute path of a trusted external runtime with --runtime-root")
    root = Path(raw).resolve()
    project = Path(__file__).resolve().parents[1]
    path = (root / "qa_runtime" / "phase-classes" / "PhaseReader.class").resolve()
    if root.is_relative_to(project) or path.is_relative_to(project) or not path.is_relative_to(root):
        raise RuntimeError("Expected the sampler class inside the selected external runtime")
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError(f"Missing or empty trusted sampler class: {path}")
    return {"PhaseReader.class": hashlib.sha256(path.read_bytes()).hexdigest()}


def check_mechanisms(samples, passages):
    """Check the datapack's actual activity and barrier occupancy, in addition to timing."""
    for passage in passages:
        site = passage["id"]
        for i in range(passage["entry"], passage["exit"] + 1):
            row = samples[i]
            active = row.get("active", {}).get(site)
            if type(active) is not int or active != 1:
                raise CaptureBackendError(f"No active mechanism for {site} at frame {i}")
            if passage["kind"] in ("rising_gate", "rising_pillar"):
                height = row.get("heights", {}).get(site)
                if type(height) is not int or height != 0:
                    raise CaptureBackendError(f"Missing or nonzero barrier height for {site} at frame {i}")


def server_check(route, samples, turn_frame):
    if not samples:
        raise CaptureBackendError("No measured server observations")
    for sample in samples:
        point = sample["server_pose"]
        if len(point) != 5 or not all(math.isfinite(x) for x in point):
            raise CaptureBackendError("Missing or invalid server pose")
        if type(sample.get("hits")) is not int or sample["hits"] != 0:
            raise CaptureBackendError(f"Invalid or nonzero measured hit count at tick {sample['tick']}")
    if route.get("turnaround_index") is not None and turn_frame is None:
        raise CaptureBackendError("Missing observed turnaround")
    passages = check_dynamic_passages(
        route, [s["server_pose"][:3] for s in samples], [s["phases"] for s in samples], turnaround=turn_frame
    )
    if not passages or not all(p["passed"] for p in passages):
        raise CaptureBackendError(f"Unverified server-side crossing: {passages}")
    check_mechanisms(samples, passages)
    client = check_dynamic_passages(
        route, [s["client_pose"][:3] for s in samples], [s["phases"] for s in samples], turnaround=turn_frame
    )
    if not client or not all(p["passed"] for p in client):
        raise CaptureBackendError(f"Unverified client-side crossing: {client}")
    check_mechanisms(samples, client)
    return passages


def require(ok, message):
    if not ok:
        raise ValueError(message)


def rows(file):
    with Path(file).open(encoding="utf8") as stream:
        for line in stream:
            yield json.loads(line)


def read(file):
    return json.loads(file.read_bytes())


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def confirm_pair(one, two, seq, state, periods, previous):
    """Compare actual duplicate reads, not two values synthesized from a frame index."""
    require(one is not None and two is not None, "Missing score sample")
    require(
        type(one.get("seq")) is int
        and type(two.get("seq")) is int
        and one["seq"] == seq
        and two["seq"] == seq + 1,
        "Out-of-order score sample",
    )
    require("error" not in one and "error" not in two, "Sampler reported an error")
    require(
        {k: v for k, v in one.items() if k != "seq"} == {k: v for k, v in two.items() if k != "seq"},
        "Score changed between reads",
    )
    for item in (one, two):
        require(all(type(item.get(k)) is int for k in ("tick", "tick_end", "world_time")), "Invalid clock")
        require(set(item["phases"]) == set(periods) and bool(periods), "Missing dynamic site")
        require(
            all(type(v) is int and 0 <= v < periods[k] for k, v in item["phases"].items()),
            "Measured score outside period",
        )
        for field in ("client_pose", "server_pose"):
            require(len(item[field]) == 5 and all(map(number, item[field])), "Invalid pose")
        require(type(item.get("hits")) is int and item["hits"] == 0, "Missing or nonzero hits")
        for name, top in (("active", 1), ("heights", 3)):
            require(
                isinstance(item.get(name), dict)
                and all(
                    key in periods and type(value) is int and 0 <= value <= top
                    for key, value in item[name].items()
                ),
                "Invalid mechanism reading",
            )
    require(
        type(state.get("game_tick")) is int and one["tick"] == one["tick_end"] == state["game_tick"],
        "Wrong score timestamp",
    )
    require(
        one["phases"] == state["dynamic_phases"]
        and all(type(v) is int for v in state["dynamic_phases"].values()),
        "Wrong recorded phases",
    )
    if previous is not None:
        require(all(one[k] == previous[k] + 1 for k in ("tick", "world_time")), "Skipped game tick")
        require(
            all((v - previous["phases"][k]) % periods[k] == 1 for k, v in one["phases"].items()),
            "Discontinuous phase",
        )
    p = one["client_pose"]
    s = state["pose"]
    require(
        math.dist(p[:3], [s[k] for k in "xyz"]) <= 0.0001
        and abs(p[4] - s["pitch"]) <= 0.001
        and abs((p[3] - s["yaw"] + 180) % 360 - 180) <= 0.001,
        "Camera mismatch",
    )


def audit(dataset, *, engine=None, runtime_root=None):
    root = Path(dataset).resolve()
    expected_sampler = sampler_hash(runtime_root)
    normal = verify_dataset(root, audit=True)
    home = Path(engine) if engine is not None else evidence_dir(root) / "engine"
    raw = home / "game/phase_reads.jsonl"
    online_file = home / "server_checks.jsonl"
    online = rows(online_file) if online_file.exists() else iter(())
    stream = rows(raw)
    seq = 1
    reports = []
    static = []
    for item in rows(root / "index.jsonl"):
        cid = item["capture_id"]
        cap = root / "captures" / cid
        route = read(root / "routes" / item["route_id"] / "route.json")
        meta = read(cap / "capture.json")
        backend = meta["backend"]
        require(
            backend.get("evidence_version") == 2 and "first_possible_read" in backend,
            "Missing version 2 contact and mechanism evidence",
        )
        require(
            backend["phase_source"] == SOURCE
            and backend["sampler_sha256"] == expected_sampler
            and backend["jar_sha256"] == JAR_SHA256
            and backend["samples_per_frame"] == 2,
            "Unexpected measurement backend",
        )
        require(
            backend["fov"] == meta["config"]["fov"] == 100.0
            and backend["render_size"] == [854, 480]
            and backend["warmup_steps"] == WARMUP,
            "Unexpected camera or warmup",
        )
        require(backend.get("first_possible_read", 1) == seq, "Incorrect episode offset")
        if not route.get("dynamic_obstacles"):
            static.append(cid)
            continue
        manifest = read(root / "worlds" / item["world_id"] / "manifest.json")
        periods = {s["id"]: s["period_ticks"] for s in manifest["dynamic_obstacles"]}
        require(
            all(periods.get(s["id"]) == s["period_ticks"] for s in route["dynamic_obstacles"]),
            "Route and map use different obstacle periods",
        )
        timing = read(cap / "alignment.json")
        turn = route.get("turnaround_index")
        turnaround = timing["route_points"][turn]["arrival_frame"] if turn is not None else None
        start = seq
        samples = []
        waits = []
        for i, state in enumerate(rows(cap / "states.jsonl")):
            one, two = next(stream, None), next(stream, None)
            confirm_pair(one, two, seq, state, periods, samples[-1] if samples else None)
            seq += 2
            samples.append(one)
            if state["progress"]["phase"] == "wait_dynamic":
                waits.append(i)
        require(len(samples) == meta["num_frames"] == meta["num_actions"] + 1, "Wrong frame count")
        actions = list(rows(cap / "actions.jsonl"))
        require(all(actions[i]["action"]["forward"] == 0 for i in waits), "Moved during a recorded wait")
        client = check_dynamic_passages(
            route,
            [x["client_pose"][:3] for x in samples],
            [x["phases"] for x in samples],
            turnaround=turnaround,
        )
        require(
            client == timing["dynamic_passages"] and all(x["passed"] for x in client),
            "Client trajectory cannot reproduce the published crossings",
        )
        server = server_check(route, samples, turnaround)
        if "first_possible_read" in backend:
            require(
                next(online, None)
                == dict(
                    route_id=meta["source"]["route_id"],
                    frames=len(samples),
                    first_read=start,
                    last_read=seq - 1,
                    server_passages=server,
                    turn_frame=turnaround,
                ),
                "Server log disagrees with evidence",
            )
        counts = [x["hits"] for x in samples if "hits" in x]
        evidence = []
        for site in route["dynamic_obstacles"]:
            name = site["id"]
            returning = turn is not None and site["path_index"] > turn
            start_frame = turnaround + 1 if returning else 0
            stop_frame = len(samples) if returning or turnaround is None else turnaround + 1
            leg_samples = samples[start_frame:stop_frame]
            occupancy = [x["heights"][name] for x in leg_samples if name in x["heights"]]
            evidence.append(
                dict(
                    site=name,
                    leg="return" if returning else "outbound",
                    frame_range=[start_frame, stop_frame - 1],
                    active_samples=sum(x["active"].get(name) == 1 for x in leg_samples),
                    heights_seen=sorted(set(occupancy)),
                    height_samples=len(occupancy),
                )
            )
        reports.append(
            dict(
                capture_id=cid,
                source=meta["source"],
                frames=len(samples),
                read_range=[start, seq - 1],
                tick_range=[samples[0]["tick"], samples[-1]["tick"]],
                wait_frames=len(waits),
                turn_frame=turnaround,
                hit_samples=len(counts),
                max_recorded_hits=max(counts, default=None),
                client=client,
                server=server,
                site_evidence=evidence,
            )
        )
    require(
        reports and next(stream, None) is None and next(online, None) is None, "Empty or unassigned evidence"
    )
    with raw.open("rb") as src:
        h = hashlib.sha256()
        for block in iter(lambda: src.read(1024 * 1024), b""):
            h.update(block)
        digest = h.hexdigest()
    return dict(
        verified=True,
        audit=normal,
        reads=seq - 1,
        raw_sha256=digest,
        measured=reports,
        static_capture_ids=static,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument(
        "--runtime-root",
        type=Path,
        required=True,
        help="Absolute trusted directory containing qa_runtime/phase-classes/PhaseReader.class",
    )
    parser.add_argument("--engine", type=Path, help="For a separate existing evidence directory")
    parser.add_argument("--report", type=Path, help="Write a new JSON report outside the dataset")
    args = parser.parse_args()
    report = audit(args.dataset, engine=args.engine, runtime_root=args.runtime_root)
    data = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    if args.report:
        if args.report.resolve().is_relative_to(args.dataset.resolve()):
            parser.error("Keep the report outside the dataset")
        with args.report.open("x", encoding="utf8") as out:
            print(data, file=out)
    print(data)
