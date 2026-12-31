"""One measured, independently audited expert trajectory. No API/model calls."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


class ReplayRejected(ValueError):
    """The candidate failed a route, physical crossing, or visibility check."""


class ReplayError(RuntimeError):
    """Recording or verification could not be executed reliably."""


def _verification():
    """Use the repository's audit code even when an external adapter is installed."""
    import capture
    import dataset_tools
    from benchmark200 import verify_measured

    for module in (capture, dataset_tools, verify_measured):
        if not Path(module.__file__).resolve().is_relative_to(PROJECT):
            raise ReplayError(f"{module.__name__} loaded outside the project at {PROJECT}")
    return dataset_tools.verify_dataset, verify_measured


def _runtime():
    """Import the optional backend only for real recordings."""
    raw = os.environ.get("MCVLN_RUNTIME_ROOT")
    if not raw or not Path(raw).is_absolute():
        raise ReplayError("Set MCVLN_RUNTIME_ROOT to the absolute external directory containing qa_runtime")
    root = Path(raw).resolve()
    package = (root / "qa_runtime").resolve()
    if (
        root.is_relative_to(PROJECT)
        or package.is_relative_to(PROJECT)
        or not package.is_relative_to(root)
        or not package.is_dir()
    ):
        raise ReplayError(f"Expected an external qa_runtime directory under {root}")
    try:
        verify_dataset, verify_measured = _verification()
        from qa_runtime import local_engine, measured
    except ImportError as exc:
        raise ReplayError(f"Cannot load measured recording dependencies from {root}: {exc}") from exc
    for module in (measured, local_engine):
        if not Path(module.__file__).resolve().is_relative_to(package):
            raise ReplayError(f"{module.__name__} loaded outside the selected runtime at {root}")
    if local_engine.JAR_SHA256 != verify_measured.JAR_SHA256:
        raise ReplayError("The recording adapter targets a different mcprec build")
    return root, verify_dataset, verify_measured


def _check(ok, reason):
    if not ok:
        raise ReplayRejected(reason)


def _read(file):
    return json.loads(file.read_bytes())


def _source(task, dest):
    batch = dest / "routes/batch_000001"
    _check((batch / ".complete").is_file(), "Incomplete source batch")
    routes = batch / "routes.json"
    returning = "F" in task["skills"]
    labels = batch / "instructions" / ("return_to_start.json" if returning else "instructions.json")
    (route,) = _read(routes)["routes"]
    (instr,) = _read(labels)["routes"]
    (label,) = instr["instructions"]
    _check(
        route["world_id"] == label["world_id"] == dest.name
        and route["route_id"] == label["route_id"] == instr["route_id"]
        and label["variant_id"] == 0
        and label["language"] == "en",
        "Wrong source route or label",
    )
    return routes, labels, route, label


def _run(task, dest, out, routes, labels, route):
    root, _, _ = _runtime()
    log, temp, evidence = (out.with_name(out.name + suffix) for suffix in (".log", ".tmp", ".evidence"))
    if any(p.exists() or p.is_symlink() for p in (out, log, evidence, temp)):
        raise ReplayError(f"Use a new capture path for each attempt: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(out.parent).free < 14 * 2**30:
        raise ReplayError("Less than 14 GiB free before recording")
    temp.mkdir()
    paths = [str(PROJECT), str(PROJECT / "world_generation"), str(root)]
    paths.extend(p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p)
    env = dict(
        os.environ,
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        PYTHONPATH=os.pathsep.join(dict.fromkeys(paths)),
        TMP=str(temp),
        TEMP=str(temp),
        TMPDIR=str(temp),
    )
    command = [
        sys.executable,
        "-B",
        "-m",
        "capture",
        "--map-dir",
        str(dest),
        "--routes-path",
        str(routes),
        "--instructions-path",
        str(labels),
        "--route-id",
        route["route_id"],
        "--variant-id",
        "0",
        "--render-width",
        "854",
        "--render-height",
        "480",
        "--initial-pitch",
        "0",
        "--warmup-steps",
        "210",
        "--fov",
        "100",
        "--backend-factory",
        "qa_runtime.measured:create",
        "--output-dir",
        str(out),
    ]
    if "F" in task["skills"]:
        command.append("--return-to-start")
    with log.open("x", encoding="utf8") as stream:
        print(subprocess.list2cmdline(command), file=stream, flush=True)
        run = subprocess.run(
            command, cwd=PROJECT, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT
        )
    if run.returncode:
        detail = log.read_text(encoding="utf8", errors="replace").partition("\n")[2].strip()
        rejected = (
            "made no forward progress",
            "Route reached max_steps",
            "Invalid dynamic crossing",
            "Recorded route missed a gate",
            "Unverified server-side crossing",
            "Unverified client-side crossing",
            "did not reach the requested initial pose",
            "Invalid expert obstacle passage",
            "Invalid expert gate passage",
            "Invalid expert dynamic crossings",
            "Resample before recording",
            "nonzero measured hit count",
        )
        exc = ReplayRejected if any(x in detail for x in rejected) else ReplayError
        raise exc(f"Capture exited {run.returncode}: {detail[-700:]} ({log})")
    if not (out / "index.jsonl").is_file():
        raise ReplayError(f"Missing capture index. See {log}")


def _audit(task, out, route, label):
    verify_dataset, verify_measured = _verification()
    dynamic = bool(route.get("dynamic_obstacles"))
    if dynamic:
        # This also runs verify_dataset(audit=True), then independently reads both
        # snapshots for every game tick and checks the server and client crossings.
        measured = verify_measured.audit(out)
        verified = measured["audit"]
        (report,) = measured["measured"]
        _check(measured["verified"] and report["max_recorded_hits"] == 0, "Dynamic contact evidence")
    else:
        verified = verify_dataset(out, audit=True)
    _check(
        all(
            verified[k] == 1 for k in ("worlds", "routes", "captures", "episodes", "distinct_outbound_paths")
        ),
        "Expected exactly one trajectory",
    )
    item = _read(out / "index.jsonl")
    cap = out / "captures" / item["capture_id"]
    folder = out / "routes" / item["route_id"]
    meta, align, validation = (
        _read(cap / name) for name in ("capture.json", "alignment.json", "validation.json")
    )
    actual, written = (_read(folder / name) for name in ("route.json", "instruction.json"))
    _check(
        all(meta["source"][k] == label[k] for k in ("world_id", "route_id", "instruction_id"))
        and written["text"] == label["text"]
        and written["variant_id"] == 0,
        "Recorded route or English label differs from the source",
    )
    returning = "F" in task["skills"]
    path = route["path_world"]
    turn = align.get("turnaround_frame")
    _check(
        actual["path_world"] == path + (path[-2::-1] if returning else [])
        and (turn is not None) == returning
        and actual.get("turnaround_index") == (len(path) - 1 if returning else None),
        "Wrong path or missing return",
    )
    n = validation["num_frames"]
    _check(
        validation["status"] == "passed"
        and n == meta["num_frames"] == meta["num_actions"] + 1
        and meta["backend"]["name"] == "local_offline_mcprec_phase_read"
        and meta["backend"]["render_size"] == [854, 480]
        and meta["backend"]["fov"] == 100
        and meta["config"]["initial_pitch"] == 0
        and meta["config"]["warmup_steps"] == 210,
        "Unexpected recording status, length, or camera",
    )
    if dynamic:
        _check(report["frames"] == n and measured["reads"] == n * 2, "Incomplete scoreboard log")
    quality = validation.get("landmark_quality", {})
    _check(
        not verified["review"]
        and quality.get("method") == "recorded_pose_voxel_projection"
        and not quality.get("review_event_ids")
        and not quality.get("ordinal_review")
        and quality["mentions"] == quality["visible"] == quality["sustained"]
        and quality["decisions"] == quality["visible_before_decision"]
        and quality.get("counted_visible", 0)
        == quality.get("counted_sustained", 0)
        == quality.get("counted_buildings", 0),
        f"Landmark review needed: {verified['review']}, {quality}",
    )
    # Each source crossing must be verified individually in both directions when F is present.
    counts = [written["road_relation_counts"]["selected"], quality.get("counted_buildings", 0)]
    for sites, events, key in (
        ("obstacles", "obstacle_passages", "obstacle_id"),
        ("dynamic_obstacles", "dynamic_passages", "id"),
        ("interactions", "interaction_passages", "interaction_id"),
    ):
        required = [(s[key], s["kind"], s["path_index"], "outbound") for s in route.get(sites, ())]
        counts.append(len(required))
        if returning:
            required += [(name, kind, 2 * (len(path) - 1) - i, "return") for name, kind, i, _ in required]
        passages = validation.get(events, [])
        observed = [(e[key], e["kind"], e["path_index"], e["phase"]) for e in passages]
        _check(
            Counter(required) == Counter(observed) and all(e["passed"] for e in passages),
            f"Missing or failed {events}",
        )
    counts.append(int(turn is not None))
    skills = "".join(code for code, count in zip("ABCDEF", counts) if count)
    _check(skills == task["skills"], f"Recorded skills {skills} differ from {task['skills']}")
    return dict(
        frames=n,
        actions=n - 1,
        sentences=validation["num_sentences"],
        counts=counts,
        skills=skills,
        final_error_xz=validation["final_error_xz"],
        turnaround_frame=turn,
        landmark_quality=quality,
        frames_sha256_tree=validation["frames_sha256_tree"],
        dynamic_reads=measured["reads"] if dynamic else 0,
        dynamic_sha256=measured["raw_sha256"] if dynamic else None,
        server_passages=len(report["server"]) if dynamic else 0,
    )


def audit_replay(task, dest: Path, out: Path) -> dict:
    """Recheck a finished, single-route recording without launching the game."""
    _, _, route, label = _source(task, Path(dest))
    return _audit(task, Path(out), route, label)


def replay(task, dest: Path, out: Path) -> dict:
    """Run one isolated recording, then re-read and audit its complete evidence."""
    dest, out = Path(dest).resolve(), Path(out).resolve()
    if out.is_relative_to(PROJECT) or out.is_relative_to(dest) or dest.is_relative_to(out):
        raise ReplayError("Choose a capture directory outside the project, separate from the map")
    try:
        routes, labels, route, label = _source(task, dest)
        _run(task, dest, out, routes, labels, route)
        return _audit(task, out, route, label)
    except (ReplayRejected, ReplayError):
        raise
    except (ValueError, AssertionError) as exc:
        raise ReplayRejected(f"Capture verification failed: {exc}") from exc
    except Exception as exc:
        raise ReplayError(f"Replay unavailable: {type(exc).__name__}: {exc}") from exc
