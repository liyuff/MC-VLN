"""Run a resumable queue of independently audited Minecraft routes."""

import hashlib
import json
import os
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from .plan200 import create
from .report200 import events, now, read, save, summary

PROJECT = Path(__file__).resolve().parents[1]


def configure(runtime_root=None):
    if not __debug__:
        raise RuntimeError("Do not disable validation assertions")
    paths = [str(PROJECT), str(PROJECT / "world_generation")]
    if runtime_root:
        root = str(Path(runtime_root).resolve())
        os.environ["MCVLN_RUNTIME_ROOT"] = root
        paths.append(root)
    sys.path[:0] = paths
    paths.extend(p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p)
    os.environ.update(
        PYTHONPATH=os.pathsep.join(dict.fromkeys(paths)),
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
    )


def environment():
    import generation

    import common
    import difficulty
    import instruction
    import route_generation
    import world_generation

    from .replay200 import _runtime

    for module in (difficulty, instruction, route_generation, common, world_generation, generation):
        if not all(Path(p).resolve().is_relative_to(PROJECT) for p in module.__path__):
            raise RuntimeError(f"{module} loaded outside this project")
    root, _, _ = _runtime()
    from qa_runtime.local_engine import JAR, JAVA, ROOT, WIRE

    for file in (JAVA, JAR, WIRE, ROOT / "phase-classes/PhaseReader.class"):
        if not file.is_file():
            raise FileNotFoundError(file)
    code = {}
    for name in (
        "benchmark200",
        "capture",
        "common",
        "dataset_tools",
        "difficulty",
        "instruction",
        "route_generation",
        "world_generation",
        "qa_runtime",
    ):
        parent = root if name == "qa_runtime" else PROJECT
        files = (parent / name).glob("*.py") if name == "qa_runtime" else (parent / name).rglob("*.py")
        for path in files:
            code[path.relative_to(parent).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return code


def plans(smoke=False):
    tasks = create()
    if smoke:
        return [
            dict(tasks[0], style="taiga", probe=95800),
            dict(next(t for t in tasks if t["id"] == "H09-06"), probe=96095),
        ]
    return tasks


def check_plan(tasks):
    from .inspect200 import _targets
    from .produce200 import _settings

    for t in tasks:
        _, strengths = _settings(t, t.get("probe", 8120000 + 1000 * t["number"]))
        expected = {k: v for k, v in zip("ABCDE", strengths) if v}
        if "F" in t["skills"]:
            expected["F"] = 3 if t["slot"] == "H07" else 2
        if _targets(t) != expected:
            raise ValueError(f"Inconsistent task settings for {t['id']}")


def bounds(base):
    if shutil.disk_usage(base).free < 14 * 2**30:
        raise OSError("Less than 14 GiB free. Preserve current results and resume after freeing space.")


@contextmanager
def lock(base):
    f = (base / "queue.lock").open("a+b")
    try:
        f.seek(0)
        if os.name == "nt":
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise SystemExit("This batch is already running.")
    try:
        yield
    finally:
        f.close()


def reserve(records, mutex, fp):
    with mutex:
        if fp in records:
            raise ValueError("Duplicate outbound route or reverse in the same layout")
        records.add(fp)


def attempt(base, t, i, records, mutex):
    from difficulty.pipeline import InsufficientRoutes

    from .inspect200 import inspect_map
    from .produce200 import produce
    from .replay200 import ReplayError, ReplayRejected, replay

    seed = t.get("probe", 8120000 + t["number"] * 1000) + i - 1
    d = base / t["id"] / f"a{i:03}"
    dest = d / f"map_{seed}"
    d.mkdir(parents=True, exist_ok=True)
    rec = dict(task=t, attempt=i, seed=seed, map=str(dest), started=now(), candidate=False, stage="generate")
    if (d / "request.json").exists():
        old = read(d / "request.json")
        if old["task"] != t or old["seed"] != seed:
            raise RuntimeError("Existing request is inconsistent")
        rec["started"] = old["started"]
    else:
        save(d / "request.json", rec)
    batch = dest / "routes/batch_000001"
    try:
        if not (batch / ".complete").exists():
            if dest.exists():
                raise RuntimeError("Generation interrupted before publication")
            produce(t, dest, seed)
        rec.update(candidate=True, stage="inspect")
        rec["map_check"] = inspect_map(t, dest)
        reserve(records, mutex, rec["map_check"]["fingerprint"])
        rec["stage"] = "replay"
        for n in range(1, 100):
            out = d / f"cap{n}"
            if any(d.glob(f"cap{n}.*")) or out.exists():
                continue
            bounds(base)
            rec["capture"] = str(out)
            try:
                rec["replay"] = replay(t, dest, out)
                break
            except ReplayError as ex:
                rec.setdefault("engine_errors", []).append(str(ex))
                if len(rec["engine_errors"]) >= 2:
                    raise
        else:
            raise RuntimeError("No empty capture path")
        rec.update(status="pass", stage="verified")
    except Exception as ex:
        with (d / "diagnostics.log").open("a", encoding="utf8") as f:
            traceback.print_exc(file=f)
        if isinstance(ex, InsufficientRoutes) or (
            rec["stage"] == "generate" and str(ex).startswith("World generation failed:")
        ):
            state = "no_route"
        elif isinstance(ex, ReplayRejected) or (
            rec["stage"] == "inspect" and isinstance(ex, (AssertionError, ValueError))
        ):
            state = "rejected"
        else:
            state = "unverified"
        rec.update(status=state, reason=f"{type(ex).__name__}: {ex}")
        if (batch / ".complete").exists():
            rec["candidate"] = True
    rec["finished"] = now()
    save(d / "result.json", rec)
    print(now(), t["id"], seed, rec["status"], rec.get("reason", "")[:220], flush=True)
    return rec


def process(base, tasks, smoke):
    mutex = threading.Lock()
    records = {e["map_check"]["fingerprint"] for t in tasks for e in events(base, t) if e["status"] == "pass"}
    halt = threading.Event()

    def run(t):
        done = list(events(base, t))
        if any(x["status"] == "pass" for x in done):
            return
        start = len(done) + 1
        failures = 0
        limit = 1 if smoke else {"H08": 64, "H09": 96}.get(t["slot"], 32)
        for i in range(start, min(1000, start + limit)):
            if halt.is_set():
                return
            bounds(base)
            rec = attempt(base, t, i, records, mutex)
            if rec["status"] == "pass":
                return
            if rec["status"] == "unverified":
                failures += 1
                if failures >= 2:
                    return

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            list(pool.map(run, tasks))
        except BaseException:
            halt.set()
            raise


def execute(base, tasks, smoke, code):
    end = base / "FINISHED.json"
    if end.exists() and read(end).get("complete"):
        print("Already complete", base, flush=True)
        return True
    prev = base / "run.json"
    if prev.exists() and read(prev)["code"] != code:
        raise ValueError("Batch code changed. Use a new output directory.")
    if end.exists():
        end.rename(base / f"previous-{time.time_ns()}.json")
    temp = base / "tmp"
    temp.mkdir(exist_ok=True)
    os.environ.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp))
    try:
        run = dict(started=now(), pid=os.getpid(), python=sys.executable, code=code)
        save(base / f"run-{time.time_ns()}.json", run)
        save(base / "run.json", run)
        print(now(), "Starting", base, flush=True)
        process(base, tasks, smoke)
        doc = summary(base, tasks)
        if code != environment():
            raise RuntimeError("Batch code changed during execution")
        save(end, dict(complete=doc["complete"], totals=doc["totals"], time_bjt=now()))
        print(doc["totals"], flush=True)
        return doc["complete"]
    except BaseException as ex:
        save(end, dict(complete=False, time_bjt=now(), error=str(ex)))
        raise


def audit(base, tasks):
    """Recompute every accepted record in place, without launching Minecraft."""
    from .inspect200 import inspect_map
    from .replay200 import audit_replay

    for t in tasks:
        for row in events(base, t):
            if row["status"] != "pass":
                continue
            i = row["attempt"]
            seed = t.get("probe", 8120000 + t["number"] * 1000) + i - 1
            dest = base / t["id"] / f"a{i:03}" / f"map_{seed}"
            capture = Path(row["capture"]).resolve()
            if (
                row["seed"] != seed
                or Path(row["map"]).resolve() != dest
                or capture.parent != dest.parent
                or not capture.name.startswith("cap")
            ):
                raise ValueError(f"Unexpected evidence paths for {t['id']}")
            checks = {"map_check": inspect_map(t, dest), "replay": audit_replay(t, dest, capture)}
            for key, result in checks.items():
                # Convert tuples and integer keys as they appear in the JSON ledger.
                if json.loads(json.dumps(result, allow_nan=False)) != row[key]:
                    raise ValueError(f"{t['id']} differs from its recorded {key}")
    return summary(base, tasks)


def dispatch(args):
    base = args.output.resolve()
    if base.is_relative_to(PROJECT):
        raise ValueError("Choose an output directory outside the project")
    configure(getattr(args, "runtime_root", None))
    command = args.command
    smoke = getattr(args, "smoke", False)
    spec = base / "plan.json"
    if command == "audit":
        if not spec.is_file():
            raise ValueError("Missing plan.json")
        smoke = read(spec) == plans(True)
    tasks = plans(smoke)
    check_plan(tasks)
    if command == "run":
        code = environment()
    base.mkdir(parents=True, exist_ok=True)
    with lock(base):
        if spec.exists():
            if command == "sample" or read(spec) != tasks:
                raise ValueError("Plan mismatch. Use a separate directory.")
        elif any(p.name != "queue.lock" for p in base.iterdir()):
            raise ValueError("Use a fresh directory or resume a matching plan.")
        if command == "sample":
            from .inspect200 import inspect_map
            from .produce200 import produce

            task = next(t for t in tasks if t["id"] == args.task)
            dest = base / f"map_{args.seed}"
            produce(task, dest, args.seed)
            checks = inspect_map(task, dest)
            save(base / "offline.json", dict(task=task, seed=args.seed, map_check=checks))
            print("Static checks only", checks)
            return True
        if not spec.exists():
            save(spec, tasks)
        if command == "plan":
            print(len(tasks), "tasks verified", spec)
            return True
        if command == "audit":
            doc = audit(base, tasks)
            print(doc["totals"])
            return doc["complete"]
        return execute(base, tasks, smoke, code)
