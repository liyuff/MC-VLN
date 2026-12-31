"""Read saved captures and evaluations without loading a game or a model client."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re

_PRIVATE = {"api_key", "apikey", "authorization", "token", "access_token", "password",
            "secret", "jpeg", "base64", "image_url", "image_base64", "headers"}


def _child(root: Path, *parts: str) -> Path:
    """All callers start from a resolved root. Reject links, including junctions."""
    path = root.joinpath(*parts)
    try:
        resolved = path.resolve()
    except RuntimeError as exc:
        raise ValueError("文件路径存在循环链接") from exc
    if resolved != path or not resolved.is_relative_to(root):
        raise ValueError("数据路径超出目录或包含链接")
    return resolved


def _public(record):
    # Never mirror extra request credentials or inline screenshots from custom logs.
    return {k: v for k, v in record.items() if k.lower() not in _PRIVATE
            and not k.lower().endswith("_api_key")
            and not (isinstance(v, str) and v.startswith("data:image/"))}


def _record(text):
    value = json.loads(text, object_hook=_public)
    if not isinstance(value, dict):
        raise ValueError("预期 JSON 对象")
    return value


def _read(folder, name):
    return _record(_child(folder, name).read_text(encoding="utf-8"))


def _rows(folder, name):
    with _child(folder, name).open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield _record(line)


def _version(folder, name):
    stat = _child(folder, name).stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _entries(root):
    if not _child(root, "index.jsonl").is_file():
        return
    for row in _rows(root, "index.jsonl"):
        fields = {key: row.get(key) for key in ("world_id", "route_id", "capture_id")}
        fields["id"] = row.get("episode_id")
        if not all(isinstance(v, str) and re.fullmatch(r"[\w-]+", v) for v in fields.values()):
            raise ValueError("数据集索引含无效 ID")
        yield fields


def episodes(dataset: Path) -> list[dict]:
    return list(_entries(dataset.resolve()))


def _entry(root, id):
    if not isinstance(id, str):
        raise ValueError("无效样本 ID")
    return _cached_entry(root, id, _version(root, "index.jsonl"))


# Cache only metadata. Every frame request still checks the image path and its parents.
@lru_cache(maxsize=16)
def _cached_entry(root, id, version):
    for entry in _entries(root):
        if entry["id"] == id:
            return entry
    raise ValueError("数据集索引中找不到此样本")


def _pose(row):
    pose = row.get("pose")
    if not isinstance(pose, dict) or not all(
        type(pose.get(k)) in (int, float) and math.isfinite(pose[k]) for k in ("x", "y", "z", "yaw")
    ):
        raise ValueError("位姿缺少有效坐标或朝向")
    return dict(position=[pose[k] for k in ("x", "y", "z")], yaw=pose["yaw"])


def _controls(action):
    if not isinstance(action, dict):
        raise ValueError("无效采集动作")
    labels = [key for key in ("forward", "sprint", "jump", "use") if action.get(key)]
    camera = action.get("camera", [0, 0])
    if not isinstance(camera, list) or len(camera) != 2 or not all(type(v) in (int, float) for v in camera):
        raise ValueError("无效视角变化")
    labels.extend(f"{axis} {v:+.1f}°" for axis, v in zip(("pitch", "yaw"), camera) if v)
    return " · ".join(labels) or "等待"


def _reference(root, entry):
    world = _child(root, "worlds", entry["world_id"])
    route = _child(root, "routes", entry["route_id"])
    return dict(manifest=_read(world, "manifest.json"), route=_read(route, "route.json"),
                instruction=_read(route, "instruction.json"))


def reference(dataset: Path, id: str) -> dict:
    """Load the expert reference for an evaluation, without the recording."""
    root = dataset.resolve()
    return _reference(root, _entry(root, id))


def episode(dataset: Path, id: str) -> dict:
    root = dataset.resolve()
    entry = _entry(root, id)
    capture = _child(root, "captures", entry["capture_id"])
    alignment = _read(capture, "alignment.json")
    frames = []
    for i, state in enumerate(_rows(capture, "states.jsonl")):
        if state.get("frame_id") != i:
            raise ValueError("采集帧号不连续")
        frames.append(dict(**_pose(state), action="结束"))
    if not frames or alignment.get("frame_count", len(frames)) != len(frames):
        raise ValueError("采集帧数与对齐记录不符")
    # action[i] takes frame[i] to frame[i + 1]. The last observation has no action.
    count = 0
    for i, row in enumerate(_rows(capture, "actions.jsonl")):
        if i + 1 >= len(frames) or row.get("from_frame_id") != i or row.get("to_frame_id") != i + 1:
            raise ValueError("采集动作与帧号不匹配")
        frames[i]["action"] = _controls(row.get("action"))
        count += 1
    if count != len(frames) - 1:
        raise ValueError("采集动作数量与帧数不符")
    return dict(**entry, **_reference(root, entry), frames=frames, alignment=alignment,
                validation=_read(capture, "validation.json"))


def _run_folder(root, id):
    if not isinstance(id, str) or any(c in id for c in ("\\", ":", "\0")) or any(
        not part or part.endswith((".", " ")) for part in id.split("/")
    ):
        raise ValueError("无效评测目录")
    return _child(root, id)


def _sidecar(folder, name):
    """Optional local metadata may be missing, stale or still being written."""
    try:
        return _read(folder, name)
    except (OSError, ValueError):
        return {}


def _summary(folder):
    """Normalize the Windows evaluator's split log format without rescoring."""
    summary = _read(folder, "summary.json")
    metadata = _sidecar(folder, "session.json")
    if any(metadata[k] != summary[k] for k in ("episode", "model", "batch_id", "ending")
           if k in metadata and k in summary):
        metadata = {}
    for key in ("episode", "model", "eval_mode", "stop_radius", "vertical_fov", "memory_mode", "batch_id"):
        if key not in summary and isinstance(metadata.get(key), (str, int, float)):
            summary[key] = metadata[key]
    if "sim_steps" not in summary and type(summary.get("simulation_steps")) is int:
        summary["sim_steps"] = summary["simulation_steps"]
    if summary.get("scored") is not True or summary.get("valid") is False:
        return summary
    metrics = _sidecar(folder, "metrics.json")
    # A paused or resumed trial may leave a metrics file for an earlier prefix.
    if "sim_steps" not in metrics and "simulation_steps" in metrics:
        metrics["sim_steps"] = metrics["simulation_steps"]
    keys = ("scored", "valid", "ending", "simulation_steps", "sim_steps", "sr",
            "decisions", "calls", "episode", "model", "batch_id", "stop_radius", "sr_version")
    if (metrics.get("scored") is not True or metrics.get("valid") is False or
            (summary.get("success") is not None and metrics.get("sr", summary["success"]) != summary["success"]) or
            any(k not in metrics for k in ("sim_steps", "decisions") if k in summary) or
            any(summary[k] != metrics[k] for k in keys if k in summary and k in metrics)):
        metrics = {}
    if summary.get("success") is None:
        sr = summary.get("sr")
        if sr is None:
            sr = metrics.get("sr")
        if type(sr) in (int, float, bool) and sr in (0, 1):
            summary["success"] = bool(sr)
            summary["score_source"] = "summary.sr" if summary.get("sr") is not None else "metrics.sr"
    for key in ("ne", "osr", "wcr", "progress", "ndtw", "sdtw", "ta", "turn_coverage", "stop_radius",
                "rar", "rar_legs", "route_width_blocks", "rar_version", "turnaround_reached"):
        if key in metrics:
            summary.setdefault(key, metrics[key])
    return summary


def _trial_folders(root):
    if not root or not _plain_root(root) or not root.is_dir():
        return
    for name in sorted(os.listdir(root), reverse=True):
        if re.fullmatch(r"[\w.-]+", name) and not name.endswith("."):
            try:
                yield _child(root, name, "trial")
            except (OSError, ValueError):
                continue


def _plain_root(path):
    try:
        return path.is_absolute() and path == path.resolve() and not path.is_symlink()
    except (OSError, RuntimeError):
        return False


def archived_trial(root, name):
    """Only direct <experiment>/trial runs with a Windows session can be opened."""
    if not root or not _plain_root(root) or not re.fullmatch(r"[\w.-]+/trial", name):
        raise ValueError("未知历史记录")
    folder = _run_folder(root, name)
    if not all(_child(folder, f).is_file() for f in
               ("session.json", "summary.json", "trajectory.jsonl", "decisions.jsonl")):
        raise ValueError("缺少历史记录文件")
    return name


def archive_runs(root):
    records = []
    for folder in _trial_folders(root):
        try:
            name = archived_trial(root, folder.relative_to(root).as_posix())
            records.append(dict(**_info("history:" + name, _summary(folder)), archived=True))
        except (OSError, ValueError):
            continue
    return records


def _local_task(root, folder, summary):
    """Only match files inside the selected runs root, never a path from a log."""
    if folder.name != "trial" or folder.parent == root:
        return {}
    try:
        session = _read(folder, "session.json")
        task = _child(folder.parent, "task")
        route = _read(task, "route.json")
        instruction = _read(task, "instruction.json")
        for key in ("world_id", "route_id"):
            if not (isinstance(session[key], str) and session[key] == route[key] == instruction[key]):
                return {}
        if (not session.get("episode") or session["episode"] != summary.get("episode") or
                any(session[k] != summary[k] for k in ("model", "batch_id", "ending")
                    if k in session and k in summary) or
                session["steps"] != len(route["path_world"]) - 1 or
                route.get("turnaround_index") != session.get("turnaround_step") or
                hashlib.sha256(instruction["text"].encode()).hexdigest() != session["instruction_sha256"]):
            return {}
        result = dict(route=route, instruction=instruction, reference_source="task")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    # An optional neighbouring map must contain the same outbound route.
    world_id = session["world_id"]
    if not re.fullmatch(r"[\w-]+", world_id):
        return result
    manifest = _nearby_map(folder.parent, world_id, route)
    # A continuation may contain the task but no world. Reuse only a sibling
    # from the very same experiment, with an identical verified outbound path.
    if manifest is None and session.get("batch_id"):
        for other in _trial_folders(root):
            if folder == other:
                continue
            sibling = _sidecar(other, "session.json")
            if not all(session[k] == sibling.get(k) for k in (
                    "batch_id", "world_id", "route_id", "episode", "instruction_sha256", "steps")):
                continue
            manifest = _nearby_map(other.parent, world_id, route)
            if manifest is not None:
                break
    if manifest is not None:
        result["manifest"] = manifest
    return result


def _nearby_map(parent, world_id, route):
    try:
        world = _child(parent, world_id)
        routes = _child(world, "routes")
        end = route.get("turnaround_index") or len(route["path_world"]) - 1
        for batch in sorted(routes.glob("batch_*")):
            if not re.fullmatch(r"batch_\d+", batch.name):
                continue
            records = _read(_child(routes, batch.name), "routes.json")["routes"]
            if any(r.get("route_id") == route["route_id"] and r.get("world_id") == world_id and
                   r.get("path_world") == route["path_world"][:end+1] for r in records):
                return _read(world, "manifest.json")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _info(id, summary):
    scored = summary.get("scored") is True and summary.get("valid") is not False
    return dict(id=id, episode_id=summary.get("episode"), model=summary.get("model"),
                scored=scored, success=summary.get("success") if scored else None,
                reason=summary.get("ending"))


def runs(runs_dir: Path) -> list[dict]:
    root = runs_dir.resolve()
    items = []
    for folder, dirs, files in os.walk(root):
        path = Path(folder)
        for d in dirs.copy():
            try:
                _child(path, d)
            except (OSError, ValueError):
                dirs.remove(d)
        if "summary.json" in files and path != root:
            name = path.relative_to(root).as_posix()
            try:
                items.append(_info(name, _summary(_run_folder(root, name))))
            except (OSError, ValueError):
                continue  # Another run may still be writing its summary.
    return sorted(items, key=lambda item: item["id"])


def _decisions(folder, summary):
    try:
        version = _version(folder, "decisions.jsonl")
    except FileNotFoundError:
        if summary.get("ending") == "error":
            return {}
        raise
    return _cached_decisions(folder, version)


@lru_cache(maxsize=4)
def _cached_decisions(folder, version):
    # The model observes the frame *before* its first tick. Never use a log-supplied path.
    decisions = {}
    for n, row in enumerate(_rows(folder, "decisions.jsonl"), 1):
        i = row.get("sim_step")
        if type(i) is not int or i < 0 or i in decisions or row.get("step") != n:
            raise ValueError("评测决策序号或帧号无效")
        decisions[i] = {k: row[k] for k in ("step", "sim_step", "action", "ticks", "elapsed_ms", "usage",
                                           "action_sim_step", "wait_steps", "wait_ms")
                        if k in row}
    return decisions


def _screenshot(folder, summary, decision, index):
    if decision:
        path = _child(folder, f"step_{decision['step']:06d}.jpg")
        if path.is_file():
            return path
    if index == summary.get("sim_steps"):
        path = _child(folder, "final.jpg")
        if path.is_file():
            return path
    return None


def run(runs_dir: Path, id: str) -> dict:
    folder = _run_folder(runs_dir.resolve(), id)
    summary = _summary(folder)
    steps = []
    result = dict(**_info(id, summary), summary=summary, steps=steps)
    result.update(_local_task(runs_dir.resolve(), folder, summary))
    # A failed preflight may produce only summary.json.
    if result["reason"] == "error" and not _child(folder, "trajectory.jsonl").is_file():
        return result
    decisions = _decisions(folder, summary)
    for i, state in enumerate(_rows(folder, "trajectory.jsonl")):
        if state.get("sim_step") != i:
            raise ValueError("评测轨迹步数不连续")
        decision = decisions.get(i)
        action = "结束"
        if decision:
            action = str(decision.get("action", ""))
            if decision.get("ticks"):
                action += f" × {decision['ticks']}"
        if i and i - 1 not in decisions:
            steps[-1]["action"] = _controls(state)
        steps.append(dict(**_pose(state), action=action, detail=dict(decision) if decision else {"sim_step": i},
                          image=_screenshot(folder, summary, decision, i) is not None))
    if any(i >= len(steps) for i in decisions):
        raise ValueError("评测决策缺少对应轨迹")
    return result


def image_path(root: Path, kind: str, id: str, index: int) -> Path:
    if type(index) is not int or index < 0:
        raise ValueError("无效帧号")
    root = root.resolve()
    if kind == "episode":
        capture = _child(root, "captures", _entry(root, id)["capture_id"])
        path = _child(capture, "frames", f"{index:06d}.png")
        if path.is_file():
            return path
    elif kind == "run":
        folder = _run_folder(root, id)
        summary = _summary(folder)
        path = _screenshot(folder, summary, _decisions(folder, summary).get(index), index)
        if path:
            return path
    else:
        raise ValueError("未知回放类型")
    raise FileNotFoundError("此帧没有截图")
