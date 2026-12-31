"""Single-process execution and durable, channel-aware logs for validated commands."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from io import StringIO
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import threading
import time

from .batches import _plain, find_batch, list_batches
from .replay import _child, _public


_ID = re.compile(r"job_[0-9]{6,}")
_INTERRUPTED = "本地服务重启，任务已中断"


def _clean(value, secrets=(), key="", *, redact_keys=False):
    """Convert command metadata before it enters memory history, logs or HTTP."""
    if isinstance(value, dict):
        return {(_clean(k, secrets) if redact_keys else k):
                _clean(v, secrets, k, redact_keys=redact_keys or k == "receipt") for k, v in value.items()
                if k.lower() not in {"api_key", "mcvln_api_key", "authorization"}}
    if isinstance(value, (tuple, list)):
        return [_clean(v, secrets, redact_keys=redact_keys) for v in value]
    if type(value) is int and (key == "seed" or key.endswith("_seed") or abs(value) >= 2**53):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None  # A malformed metric must not prevent the next atomic history write.
    if isinstance(value, str):
        for token in secrets:
            value = value.replace(token, "***")
    return value


def _terminate_tree(proc):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            proc.kill()
        return

    # A child may ignore SIGTERM even if its parent has already exited.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            proc.poll()
            os.killpg(proc.pid, 0)
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class Runner:
    def __init__(self, staging: Path, *, exclusive=False):
        self.root = Path(staging).absolute()
        self.lock = threading.RLock()
        self._ring = deque(maxlen=1024)
        self.active_paths = ()
        self._stop = threading.Event()
        self._cursor = None
        self._exclusive = exclusive
        self._closed = False
        self._lease = self._thread = None
        try:
            self._restore(self._history_path())
        except Exception:
            self.close()
            raise

    def _restore(self, path):
        rows = []
        if path.is_file():
            self.claim(restoring=True)
            rows = json.loads(path.read_bytes())
        self.history = _clean(rows)
        if not isinstance(rows, list) or any(not _ID.fullmatch(j["id"]) for j in self.history):
            raise ValueError("历史任务编号无效")
        self._number = max((int(j["id"][4:]) for j in self.history), default=0)
        for job in self.history:
            if job.get("state") == "running":
                job.update(state="failed", error=_INTERRUPTED)
        if rows != self.history:
            self._save()

    def claim(self, *, restoring=False):
        """Protect recovery and mutations from a second server on another port.

        Called under the runner lock. Empty workspaces stay read-only until the
        first mutation. The OS releases the lease even if a server crashes.
        """
        if self._closed:
            raise RuntimeError("服务已关闭")
        if not self._exclusive or self._lease:
            return
        path = self._path("jobs", "workspace.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        lease = path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                lease.seek(0)
                msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lease.close()
            raise OSError("此暂存区已有工作台在使用，请更换 --staging 或关闭原服务") from exc
        if not restoring and self._history_path().exists():
            lease.close()
            raise RuntimeError("其他服务已更新历史，请重启本工作台")
        self._lease = lease

    def close(self):
        with self.lock:
            self._closed = True
            self._stop.set()
        if self._thread:
            self._thread.join()
        if self._lease:
            self._lease.close()

    def _path(self, *parts):
        path = _child(self.root, "ui", *parts)
        if not _plain(path):
            raise ValueError("任务目录不能包含链接")
        return path

    def _history_path(self):
        return self._path("jobs", "history.json")

    def log_path(self, id):
        if not isinstance(id, str) or not _ID.fullmatch(id):
            raise ValueError("任务编号无效")
        return self._path("logs", id + ".log")

    def _save(self):
        path = self._history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf8")
        try:
            with tmp:
                json.dump(self.history, tmp, ensure_ascii=False, allow_nan=False)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def _snapshot(self, job):
        result = deepcopy(job)
        if result["state"] == "running":
            result["elapsed"] = round(time.monotonic() - self._start_time, 2)
        return result

    def status(self):
        with self.lock:
            if not self.history:
                return dict(id=None, command_id="", kind="", state="idle", command="", started=0,
                            elapsed=0, log="", receipt={}, error="", batch_id=None, run_id=None)
            return self._snapshot(self.history[-1])

    def list(self):
        with self.lock:
            return [self._snapshot(job) for job in reversed(self.history)]

    def delete(self, ids):
        with self.lock:
            self._history_path()
            paths = [self.log_path(i) for i in ids]
            keys = set(ids)
            selected = [j for j in self.history if j["id"] in keys]
            if len(selected) != len(keys):
                raise ValueError("找不到任务")
            if any(j["state"] == "running" for j in selected):
                raise ValueError("运行中的任务不能删除")
            for path in paths:
                path.unlink(missing_ok=True)
            if self.history and self.history[-1]["id"] in keys:
                self._ring.clear()
            self._cursor = None
            self.history[:] = [j for j in self.history if j["id"] not in keys]
            self._save()

    def logs(self, id, after=0):
        if type(after) is not int or after < 0:
            raise ValueError("日志游标无效")
        with self.lock:
            path = self.log_path(id)
            if not any(j["id"] == id for j in self.history):
                raise ValueError("找不到任务")
            if id == self.history[-1]["id"] and self._ring and after >= self._ring[0]["seq"] - 1:
                lines = [row for row in self._ring if row["seq"] > after]
                return dict(lines=lines[:256], more=len(lines) > 256)
            if not path.is_file():
                return dict(lines=[], more=False)
            # Reuse one sequential paging cursor. Disk access stays bounded for
            # the usual case of scrolling through a long completed test run.
            lines = []
            with path.open("rb") as stream:
                if self._cursor and self._cursor[:2] == (id, after):
                    stream.seek(self._cursor[2])
                for raw in stream:
                    if not raw.endswith(b"\n"):  # interrupted last write
                        break
                    row = json.loads(raw)
                    if row["seq"] > after:
                        lines.append(row)
                    if len(lines) == 256:
                        self._cursor = id, row["seq"], stream.tell()
                        return dict(lines=lines, more=bool(stream.read(1)))
            return dict(lines=lines, more=False)

    def cancel(self, id):
        with self.lock:
            if not self.history or self.history[-1]["id"] != id or self.history[-1]["state"] != "running":
                raise ValueError("该任务未在运行")
            self._stop.set()
            return self.status()

    def start(self, *, command_id, params, argv, cwd, env, command, targets=(), outputs=(),
              finish=None, spawn=None, kind=None, batch_id=None):
        """Only called with back-end constructed arguments. Never expose argv over HTTP."""
        raw = params.pop("api_key", None)
        environ = dict(env)
        key = environ.pop("MCVLN_API_KEY", None)
        tokens = {s for s in (raw, key, os.environ.get("MCVLN_API_KEY")) if s}
        tokens.update(json.dumps(s)[1:-1] for s in tuple(tokens))
        tokens = sorted(tokens, key=len, reverse=True)
        if command_id == "api_eval" and key:
            environ["MCVLN_API_KEY"] = key
        with self.lock:
            if self.history and self.history[-1]["state"] == "running":
                raise RuntimeError("已有任务正在运行")
            self.claim()
            self._number += 1
            id = f"job_{self._number:06d}"
            path = self.log_path(id)
            path.parent.mkdir(parents=True, exist_ok=True)
            targets = [str(Path(p).absolute()) for p in targets]
            outputs = [str(Path(p).absolute()) for p in outputs]
            job = _clean(dict(command=command, params=params, batch_id=batch_id,
                              targets=targets, outputs=outputs), tokens)
            job.update(id=id, command_id=command_id, kind=kind or command_id,
                       state="running", started=time.time(), elapsed=0, log="", error="",
                       receipt={}, run_id=None, returncode=None)
            log = path.open("x", encoding="utf8", newline="\n")
            self.history.append(job)
            try:
                self._save()
            except Exception:
                self.history.pop()
                log.close()
                path.unlink()
                raise
            self._ring.clear()
            self.active_paths = tuple(targets + outputs)
            self._stop.clear()
            self._start_time = time.monotonic()
            self._thread = threading.Thread(target=self._worker, daemon=False,
                                            args=(job, argv, cwd, environ, tokens, log,
                                                  spawn or subprocess.Popen, finish))
            self._thread.start()
            return self._snapshot(job)

    def _worker(self, job, argv, cwd, env, tokens, log, spawn, finish):
        code, error, result = None, "", {}
        try:
            child_env = os.environ.copy()
            child_env.pop("MCVLN_API_KEY", None)
            child_env.update(env, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            group = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else dict(start_new_session=True)
            with log:
                try:
                    proc = spawn(argv, shell=False, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding="utf8", errors="replace", **group)
                finally:
                    child_env.pop("MCVLN_API_KEY", None)
                    env.pop("MCVLN_API_KEY", None)
                code, out, err = self._collect(proc, log, tokens, job)
            if finish and not self._stop.is_set():
                result = _clean(finish(out, err, code), tokens)
            error = result.pop("error", "")
            if code and not error:
                error = (err.strip() or out.strip() or f"退出码 {code}").splitlines()[-1][-4000:]
        except Exception as exc:
            error = _clean(str(exc) or type(exc).__name__, tokens)[-4000:]
        with self.lock:
            state = "cancelled" if self._stop.is_set() else "failed" if error or code else "succeeded"
            self.active_paths = ()
            job.update(result)
            job.update(state=state, returncode=code, error="" if state == "cancelled" else error,
                       elapsed=round(time.monotonic() - self._start_time, 2))
            self._save()

    def _collect(self, proc, log, tokens, job):
        completed = isinstance(proc, subprocess.CompletedProcess)
        tails = {"out": deque(), "err": deque()}
        failures = []

        def drain(stream, pipe):
            tail, size = tails[stream], 0
            with pipe:
                for line in iter(pipe.readline, ""):
                    line = _clean(line, tokens)
                    tail.append(line)
                    size += len(line)
                    while size > 8 * 1024 * 1024 and len(tail) > 1:
                        size -= len(tail.popleft())
                    with self.lock:
                        job["log"] = (job["log"] + line[-4000:])[-4000:]
                        if failures:
                            continue  # keep draining even if the disk is full
                        text = line.rstrip("\r\n")
                        for offset in range(0, max(len(text), 1), 8192):
                            seq = self._ring[-1]["seq"] + 1 if self._ring else 1
                            row = dict(seq=seq, t=round(time.monotonic() - self._start_time, 3),
                                       stream=stream, text=text[offset:offset+8192])
                            try:
                                log.write(json.dumps(row, ensure_ascii=False) + "\n")
                                log.flush()
                                self._ring.append(row)
                            except OSError as exc:
                                failures.append(exc)
                                break

        readers = []
        for channel, pipe in (("out", proc.stdout), ("err", proc.stderr)):
            if completed:
                pipe = StringIO(pipe or "")
            thread = threading.Thread(target=drain, args=(channel, pipe), daemon=True)
            thread.start()
            readers.append(thread)
        if not completed:
            while proc.poll() is None or any(thread.is_alive() for thread in readers):
                if self._stop.wait(0.05):
                    _terminate_tree(proc)
                    break
            proc.wait()
        for thread in readers:
            thread.join()
        if failures:
            raise failures[0]
        return proc.returncode, "".join(tails["out"]), "".join(tails["err"])


def _last_object(text):
    """Skip simulator chatter and consume whole (possibly indented) objects."""
    decoder = json.JSONDecoder(object_hook=_public)
    last, pos = None, 0
    while (start := text.find("{", pos)) >= 0:
        try:
            last, pos = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            pos = start + 1
    return last


def receipt_parser(command_id, staging: Path, runs: Path, *, world=None, output=None,
                   batch_id=None, plan_only=False, multiple_worlds=False):
    """Snapshot existing batches before launch. Ignore stale failures on reuse."""
    track = command_id in ("difficulty", "route_gen") and not plan_only

    def batches():
        if world is None:
            return []
        root = _child(staging, str(world))
        return [row for row in list_batches(root)
                if row["map_dir"] == "." and row["batch"] != "legacy"]

    previous = {r["batch"] for r in batches()} if track and not multiple_worlds else set()

    def finish(out, err, code):
        key, run_id, receipt = batch_id, None, None
        if command_id == "unittest":
            matches = re.findall(r"^Ran (\d+) tests? in ([0-9.]+)s\s+(OK|FAILED)\b", err, re.M)
            if matches:
                tests, elapsed, status = matches[-1]
                receipt = dict(tests=int(tests), elapsed=float(elapsed), status=status)
        elif command_id == "api_eval":
            summary = _child(runs / "ui", str(output), "summary.json")
            if summary.is_file():
                receipt = json.loads(summary.read_bytes(), object_hook=_public)
                run_id = output.relative_to(runs).as_posix()
            else:
                receipt = _last_object(out)
        elif command_id != "route_gen":
            receipt = _last_object(out)

        if track and multiple_worlds:
            # Each attempt has its own map_<seed>/routes/batch_000001. Never confuse
            # the first shortfall with the selected map, or trust paths from a report.
            selection = _child(world, "selection.json")
            if selection.is_file():
                outcome = json.loads(selection.read_bytes(), object_hook=_public)
                receipt = dict(receipt or {}, selection=outcome)
                if code and outcome.get("attempts"):
                    last = outcome["attempts"][-1]["map"]
                    row = next((r for r in list_batches(world)
                                if r["map_dir"] == last and r["status"] == "incomplete"), None)
                    if row:
                        key = (world / row["id"]).relative_to(staging).as_posix()

        if track and not multiple_worlds and (command_id == "route_gen" or code or not receipt):
            candidates = [r for r in batches() if r["batch"] not in previous and
                          (command_id == "route_gen" or r["status"] == "incomplete")]
            if candidates:
                row = max(candidates, key=lambda r: int(r["batch"].split("_")[1]))
                key = (world / row["id"]).relative_to(staging).as_posix()
                report = _child(world, "routes", row["batch"], "generation_report.json")
                if report.is_file():
                    try:
                        receipt = json.loads(report.read_bytes(), object_hook=_public)
                    except (OSError, ValueError):
                        if not code:
                            raise
                        # Preserve the failed batch even if its report was interrupted.
                        receipt = {}
        elif not code and not plan_only and command_id in ("difficulty", "instruction_gen"):
            field = "instructions_path" if command_id == "difficulty" else "output_path"
            target = (receipt or {}).get(field)
            if target:
                path = _child(staging, str(target))
                if world is not None and not path.is_relative_to(world):
                    raise ValueError("指令回执与所选地图不匹配")
                key = find_batch(staging, path)
            elif not key:
                raise ValueError("回执缺少指令路径")
        if not code and not isinstance(receipt, dict):
            raise ValueError("命令已结束，但未找到有效的结果回执")
        result = dict(receipt=receipt or {}, batch_id=key, run_id=run_id)
        if command_id == "world_gen" and world:
            result["map_id"] = world.relative_to(staging).as_posix()
        if command_id == "capture" and output:
            result["dataset_id"] = (output.relative_to(staging).as_posix()
                                    if output.is_relative_to(staging / "captures") else "dataset")
        return result

    return finish
