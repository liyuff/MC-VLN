"""Run the existing MC-VLN commands in a single local worker."""
from __future__ import annotations

from itertools import count
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time

from .batches import find_batch, list_batches, verify_args


PROJECT = Path(__file__).resolve().parents[1]
LEVELS = ("easy", "medium", "hard")
CHOICES = {
    "difficulty": LEVELS,
    **{f"{axis}_difficulty": LEVELS for axis in
       ("route", "instruction", "environment", "obstacle", "memory")},
    "style": ("plains", "desert", "snowy", "taiga"),
    "granularity": ("anchor", "natural"),
    "ordinal_mode": ("on", "off"),
}
SEEDS = {"seed": "world", "route_seed": "route", "instruction_seed": "instruction"}
LIMITS = {"num_routes": (1, 100), "num_variants": (1, 20), "ordinal_count": (2, 60),
          **{key: (-2**63, 2**63 - 1) for key in SEEDS}}


def _validated(params):
    if not isinstance(params, dict) or params.keys() - CHOICES.keys() - LIMITS.keys() - {"ordinal_template"}:
        raise ValueError("无法识别的生成参数")
    result = {}
    for key, raw in params.items():
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        if type(raw) not in (int, str):
            raise ValueError(f"{key} 参数类型错误")
        value = str(raw).strip()
        if key in LIMITS:
            low, high = LIMITS[key]
            if not re.fullmatch(r"-?[0-9]{1,19}", value) or not low <= int(value) <= high:
                raise ValueError(f"{key} 必须是 {low} 到 {high} 之间的整数")
            value = str(int(value)) if key in SEEDS else int(value)
        elif key in CHOICES:
            if value not in CHOICES[key]:
                raise ValueError(f"{key} 选项无效")
        elif not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_:. /-]{0,159}", value):
            raise ValueError("请填写模板 ID 或审核过的英文名")
        result[key] = value
    return result


def _difficulty(params):
    argv = [sys.executable, "-B", "-m", "difficulty"]
    for key, value in params.items():
        argv.extend(["--" + key.replace("_", "-"), str(value)])
    return argv


def _display(argv):
    if os.name == "nt":
        def quote(s):
            return s if re.fullmatch(r"[A-Za-z0-9_-]+", s) else "'" + s.replace("'", "''") + "'"
        return "& " + " ".join(map(quote, argv))
    return shlex.join(argv)


def _string_seeds(obj):
    # The browser must never round a Python integer before sending it back.
    for key, value in obj.items():
        if (key == "seed" or key.endswith("_seed")) and isinstance(value, int):
            obj[key] = str(value)
    return obj


def _execute(argv):
    result = subprocess.run(
        argv, cwd=PROJECT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or f"退出码 {result.returncode}"
        raise RuntimeError(message[-4000:])
    return json.loads(result.stdout, object_hook=_string_seeds), result.stderr.strip()[-4000:]


class Jobs:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._lock = threading.Lock()
        self._job = dict(state="idle", kind="", command="", started=0, elapsed=0,
                         log="", receipt={}, batch_id=None, error="")

    def _check_idle(self):
        if self._job["state"] == "running":
            raise RuntimeError("已有任务正在运行")

    def _generation(self, params, *, reserve=False):
        ui = self.root / "ui"
        if ui.is_symlink() or ui.resolve() != ui:
            raise ValueError("生成目录不能为链接")
        # Only the last component enters the language seed. Keep it stable
        # across repetitions, reserving a new parent instead of overwriting.
        for n in count(1):
            folder = ui / f"run_{n:06d}"
            if folder.exists() or folder.is_symlink():
                continue
            if reserve:
                try:
                    folder.mkdir(parents=True)
                except FileExistsError:
                    continue
            target = folder / ("map_" + params["seed"])
            return _difficulty(params) + ["--map-dir", str(target), "--json-stdout"]

    def plan(self, params: dict) -> dict:
        params = _validated(params)
        with self._lock:
            self._check_idle()
            plan, _ = _execute(_difficulty(params) + ["--plan-only"])
            for key, section in SEEDS.items():
                params[key] = plan[section]["seed"]
            return dict(plan=plan, params=params, command=_display(self._generation(params)))

    def start(self, params: dict) -> dict:
        params = _validated(params)
        params.setdefault("seed", str(secrets.randbits(63)))
        with self._lock:
            self._check_idle()
            return self._launch("generate", self._generation(params, reserve=True), None)

    def verify(self, id: str) -> dict:
        if not isinstance(id, str) or not id:
            raise ValueError("请选择待复验的批次")
        with self._lock:
            self._check_idle()
            argv = [sys.executable, "-B", "-m", "instruction", *verify_args(self.root, id)]
            return self._launch("verify", argv, id)

    def status(self) -> dict:
        with self._lock:
            snapshot = self._job.copy()
            if snapshot["state"] == "running":
                snapshot["elapsed"] = round(time.monotonic() - self._start_time, 1)
            return snapshot

    def _launch(self, kind, argv, batch_id):
        self._start_time = time.monotonic()
        self._job = dict(state="running", kind=kind, command=_display(argv), started=time.time(),
                         elapsed=0, log="", receipt={}, batch_id=batch_id, error="")
        threading.Thread(target=self._worker, args=(argv, batch_id)).start()
        return self._job.copy()

    def _worker(self, argv, batch_id):
        receipt, log, error = {}, "", ""
        try:
            receipt, log = _execute(argv)
            if batch_id is None:
                batch_id = find_batch(self.root, Path(receipt["instructions_path"]))
        except Exception as exc:
            log = str(exc).strip()[-4000:] or type(exc).__name__
            error = log.splitlines()[-1]
            # Sampling can leave a report without a receipt or .complete flag.
            if batch_id is None:
                target = Path(argv[argv.index("--map-dir") + 1]).relative_to(self.root).as_posix()
                try:
                    for item in list_batches(self.root):
                        if item["map_dir"] == target and item["status"] == "incomplete":
                            batch_id = item["id"]
                            break
                except OSError:
                    pass
        with self._lock:
            self._job.update(state="failed" if error else "succeeded",
                             elapsed=round(time.monotonic() - self._start_time, 1),
                             receipt=receipt, log=log, batch_id=batch_id, error=error)
