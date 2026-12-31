"""Discover and remove only outputs in the workbench's reserved namespaces."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import stat

from .batches import _plain, list_batches
from .replay import _child, _read


_GROUPS = ("jobs", "staging_runs", "eval_runs")


def _size(folder: Path) -> int:
    """Preflight the entire tree. Never follow or silently delete a nested link."""
    if not _plain(folder):
        raise ValueError("拒绝操作链接目录")
    size = 0
    stack = [folder]
    while stack:
        with os.scandir(stack.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                # Python 3.10 predates Path.is_junction on Windows.
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("缓存目录包含重解析点")
                if stat.S_ISDIR(info.st_mode):
                    stack.append(entry.path)
                elif stat.S_ISREG(info.st_mode):
                    size += info.st_size
                else:
                    raise ValueError("缓存目录包含链接或特殊文件")
    return size


def _inside(folder, targets):
    return any(Path(p).is_relative_to(folder) for p in targets)


def _running_paths(runner):
    # In-memory paths remain reliable even if redaction masked a path component in history.
    return list(getattr(runner, "active_paths", ())) + [
        p for job in runner.history if job["state"] == "running"
        for p in (*job.get("targets", ()), *job.get("outputs", ()))]


def _metadata(group, folder):
    if group == "eval_runs":
        try:
            summary = _read(folder, "summary.json")
        except (ValueError, OSError):
            summary = {}
        return dict(episode_id=summary.get("episode"), model=summary.get("model"),
                    scored=summary.get("scored"), success=summary.get("success"),
                    ending=summary.get("ending"))
    if folder.parent.name == "captures":
        return dict(map_names=[], status="ready" if (folder / "index.jsonl").is_file() else "incomplete")
    batches = list_batches(folder)
    names = sorted(p.name for p in folder.iterdir() if p.is_dir() and (p / "manifest.json").is_file())
    # A world-only job has no route batches yet. Avoid classifying it as a failed attempt.
    # A run can contain both failed seeds and a completed fallback. A completed
    # batch must never be preselected by the "failed or incomplete" cleanup filter.
    statuses = {batch["status"] for batch in batches}
    status = next((s for s in ("ready", "routes", "incomplete") if s in statuses),
                  "world" if names else "incomplete")
    return dict(map_names=names, status=status)


class Cache:
    def __init__(self, staging: Path, dataset: Path, runs: Path, runner):
        self.staging = staging.absolute()
        self.dataset = dataset.resolve()
        self.runs = runs.absolute()
        self.runner = runner

    def _dirs(self):
        # Build IDs from directory entries. Submitted IDs are never joined onto paths.
        for root, area, pattern, group in (
            (self.staging, "ui", r"run_[0-9]{6,}", "staging_runs"),
            (self.staging, "captures", r"cap_[0-9]{6,}", "staging_runs"),
            (self.runs, "ui", r"[^./\\:][^/\\:]*", "eval_runs"),
        ):
            base = root / area
            if not _plain(base) or not base.is_dir():
                continue
            # Protect overlapping command-line roots, including --staging == --dataset.
            if base.is_relative_to(self.dataset) and not (
                    group == "staging_runs" and root.is_relative_to(self.dataset / ".staging")):
                continue
            for folder in sorted(base.iterdir(), reverse=True):
                if not re.fullmatch(pattern, folder.name) or not _plain(folder) or not folder.is_dir():
                    continue
                if group == "eval_runs":
                    name = folder.name.casefold()
                    if root == self.staging and (name in {"jobs", "logs"} or name.startswith("run_")):
                        continue
                    if root.is_relative_to(self.staging / "ui") or root.is_relative_to(self.staging / "captures"):
                        continue
                if _inside(folder, (self.dataset, self.staging, self.runs)):
                    continue
                key = "captures/" + folder.name if area == "captures" else folder.name
                yield group, key, folder

    def scan(self):
        result = {group: [] for group in _GROUPS}
        with self.runner.lock:
            active = _running_paths(self.runner)
            for job in self.runner.history:
                key = job["id"]
                log = self.runner.log_path(key)
                result["jobs"].append(dict(
                    id=key, job_id=key, command_id=job.get("command_id"), state=job["state"],
                    started=job.get("started"), protected=job["state"] == "running",
                    bytes=log.stat().st_size if log.is_file() else 0))
            history = _child(self.staging, "ui", "jobs", "history.json")
            metadata_bytes = history.stat().st_size if history.is_file() else 0
        # Large frame trees may be changing. Keep disk scans off the log writer lock.
        for group, key, folder in self._dirs():
            try:
                result[group].append(dict(id=key, bytes=_size(folder), mtime=folder.stat().st_mtime,
                                          protected=_inside(folder, active), **_metadata(group, folder)))
            except (OSError, ValueError):
                continue
        result["total_bytes"] = metadata_bytes + sum(row["bytes"] for g in _GROUPS for row in result[g])
        return result

    def delete(self, payload):
        if not isinstance(payload, dict) or set(payload).difference(_GROUPS, {"include_outputs"}):
            raise ValueError("未知缓存分区")
        if type(payload.get("include_outputs", False)) is not bool:
            raise ValueError("关联删除选项应为布尔值")
        selected = {}
        for group in _GROUPS:
            keys = payload.get(group, [])
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                raise ValueError("请选择缓存条目")
            selected[group] = set(keys)
        with self.runner.lock:
            jobs = {job["id"]: job for job in self.runner.history}
            outputs = []
            for key in selected["jobs"]:
                if key not in jobs or jobs[key]["state"] == "running":
                    raise ValueError("任务不存在或仍在运行")
                if payload.get("include_outputs"):
                    outputs.extend(jobs[key].get("outputs", ()))
            active = _running_paths(self.runner)
            pending = []
            for group, key, folder in self._dirs():
                if key not in selected[group] and not _inside(folder, outputs):
                    continue
                if _inside(folder, active):
                    raise ValueError("目录正在被运行中的任务使用")
                _size(folder)
                pending.append(folder)
                selected[group].discard(key)
            if selected["staging_runs"] or selected["eval_runs"]:
                raise ValueError("无效缓存编号、越界路径或链接目录")
            # All requested IDs and subtrees must pass before deleting any item.
            if pending or selected["jobs"]:
                self.runner.claim()
            if selected["jobs"]:
                self.runner.delete(sorted(selected["jobs"]))
            for folder in pending:
                if not _plain(folder):
                    raise ValueError("缓存路径发生变化")
                shutil.rmtree(folder)
        return self.scan()
