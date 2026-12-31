"""Real child processes, pipe pressure, cancellation and persistence in isolation."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch

from .runner import Runner, _terminate_tree


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.runner = Runner(self.root)
        self.addCleanup(self.stop)

    def stop(self):
        job = self.runner.status()
        if job["state"] == "running":
            self.runner.cancel(job["id"])
            self.done()

    def start(self, code, **extra):
        opts = dict(command_id="unittest", command="python -B -m unittest", params={}, env={})
        opts.update(extra)
        return self.runner.start(argv=[sys.executable, "-B", "-c", code], cwd=self.root, **opts)

    def wait(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                self.fail(str(self.runner.status()))
            time.sleep(0.02)

    def done(self):
        self.wait(lambda: self.runner.status()["state"] != "running")
        return self.runner.status()

    def test_live_log_cursor_and_exclusive_execution(self):
        job = self.start("""
from pathlib import Path
import sys, time, os
assert all(os.environ[k] == v for k, v in
           dict(PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8', PYTHONUTF8='1').items())
print('started')
print('warming up', file=sys.stderr)
while not Path('continue').is_file():
    time.sleep(0.02)
print('done')
""")
        id = job["id"]
        self.wait(lambda: len(self.runner.logs(id)["lines"]) == 2)
        self.assertEqual(self.runner.status()["state"], "running")
        lines = self.runner.logs(id)["lines"]
        self.assertEqual({r["stream"]: r["text"] for r in lines}, {"out": "started", "err": "warming up"})
        with self.assertRaises(RuntimeError):
            self.start("pass")
        with self.assertRaises(ValueError):
            self.runner.delete([id])
        (self.root / "continue").touch()
        self.assertEqual(self.done()["state"], "succeeded")
        delta = self.runner.logs(id, after=2)["lines"]
        self.assertEqual([(r["seq"], r["text"]) for r in delta], [(3, "done")])

    def test_cancel_process_tree(self):
        # The grandchild inherits both pipe handles. Successful join requires
        # killing it as well as the parent that the runner started.
        job = self.start("""
import subprocess, sys, time
subprocess.Popen([sys.executable, '-B', '-c', "import time; print('child',flush=True); time.sleep(15)"])
time.sleep(15)
""")
        self.wait(lambda: 'child' in self.runner.status()["log"])
        self.runner.cancel(job["id"])
        self.assertEqual(self.done()["state"], "cancelled")
        self.start("print('another job')")
        self.assertEqual(self.done()["state"], "succeeded")

    def test_posix_termination_waits_for_the_group_even_if_parent_exited(self):
        proc = Mock(pid=1234)
        proc.poll.return_value = 0
        with (patch("dev_ui.runner.os") as system,
              patch("dev_ui.runner.signal", SIGTERM=15, SIGKILL=9),
              patch("dev_ui.runner.time") as clock):
            system.name = "posix"
            clock.monotonic.side_effect = [0, 1, 3]
            _terminate_tree(proc)
            self.assertEqual(system.killpg.call_args_list, [call(1234, 15), call(1234, 0), call(1234, 9)])
            system.killpg.reset_mock()
            system.killpg.side_effect = ProcessLookupError
            _terminate_tree(proc)
            system.killpg.assert_called_once_with(1234, 15)

    def test_pipe_pressure_and_paging_after_restart(self):
        id = self.start("""
import sys
for i in range(1250):
    print('e' * 150, file=sys.stderr)
print('last')
""")["id"]
        self.assertEqual(self.done()["state"], "succeeded")
        for runner in (self.runner, Runner(self.root)):
            records = []
            while True:
                page = runner.logs(id, after=len(records))
                records.extend(page["lines"])
                if not page["more"]:
                    break
            self.assertEqual([r["seq"] for r in records], list(range(1, 1252)))
            self.assertEqual([r["text"] for r in records if r["stream"] == "out"], ["last"])

    def test_recovery_and_exact_seeds(self):
        self.start("print('abc')", params={"seed": -(2**63), "route_seed": 42},
                   finish=lambda out, err, code: {"receipt": {"world_seed": 2**63 - 1}})
        self.done()
        path = self.root / "ui/jobs/history.json"
        rows = json.loads(path.read_bytes())
        self.assertEqual(rows[0]["params"], {"seed": str(-(2**63)), "route_seed": "42"})
        self.assertEqual(rows[0]["receipt"]["world_seed"], str(2**63 - 1))
        rows[0]["state"] = "running"
        path.write_text(json.dumps(rows))
        recovered = Runner(self.root).status()
        self.assertEqual(recovered["state"], "failed")
        self.assertEqual(recovered["error"], "本地服务重启，任务已中断")
        self.assertEqual(json.loads(path.read_bytes())[0], recovered)

    def test_delete_latest_never_replays_its_cache_under_other_id(self):
        first = self.start("print('first')")["id"]
        self.done()
        last = self.start("print('last')")["id"]
        self.done()
        self.runner.delete([last])
        self.assertEqual(self.runner.logs(first)["lines"][0]["text"], "first")
        self.assertFalse(self.runner.log_path(last).exists())

    def test_env_and_persistent_log_redaction(self):
        token = "secret__test_123"
        with patch.dict(os.environ, MCVLN_API_KEY="inherited__456"):
            self.start("import os; assert 'MCVLN_API_KEY' not in os.environ")
            self.assertEqual(self.done()["state"], "succeeded")
            self.start("import os,sys; print(os.environ['MCVLN_API_KEY']); "
                       "print('inherited__456', file=sys.stderr)", command_id="api_eval",
                       params={"api_key": token}, env={"MCVLN_API_KEY": token},
                       finish=lambda *args: {"receipt": {"message": token, "nested": {token: float("inf")}}})
            job = self.done()
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(job["receipt"]["message"], "***")
        self.assertEqual(job["receipt"]["nested"], {"***": None})
        text = str(self.runner.list()) + str(self.runner.logs(job["id"]))
        text += "".join(file.read_text(encoding="utf8") for file in self.root.rglob("*") if file.is_file())
        self.assertNotIn(token, text)
        self.assertNotIn("inherited__456", text)

    def test_reject_redirects(self):
        for key in ("../job_000001", "job_123456/other", "x", None):
            with self.assertRaises(ValueError):
                self.runner.log_path(key)
        outside = self.root / "unmanaged"
        outside.mkdir()
        alias = self.root / "ui"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(alias))
        else:
            alias.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.start("pass")
        self.assertEqual(list(outside.iterdir()), [])
