import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from .jobs import Jobs


class JobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "暂存 目录"
        self.jobs = Jobs(self.root)

    def finish(self):
        deadline = time.monotonic() + 5
        while (state := self.jobs.status())["state"] == "running":
            if time.monotonic() >= deadline:
                self.fail("job did not finish")
            time.sleep(0.01)
        return state

    def test_preview_round_trip_no_writes(self):
        preview = self.jobs.plan(dict(seed=str(2**63 - 1), route_seed="-42",
                                      difficulty="easy", instruction_difficulty="hard"))
        self.assertFalse(self.root.exists())
        self.assertEqual(preview["plan"]["world"]["seed"], str(2**63 - 1))
        self.assertEqual(preview["params"]["instruction_seed"], str(2**63 - 1))
        self.assertEqual(preview["params"]["route_seed"], "-42")
        self.assertEqual(preview["plan"]["instruction"]["granularity"], "natural")
        self.assertNotIn("--plan-only", preview["command"])
        self.assertIn("--json-stdout", preview["command"])

    @patch("dev_ui.jobs.subprocess.run")
    def test_bad_inputs_do_not_launch(self, run):
        for params in [None, {"map_dir": "/tmp"}, {"difficulty": "expert"}, {"num_variants": True},
                       {"seed": 2**63}, {"num_routes": 0}, {"ordinal_template": "--reuse-world"}]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.jobs.start(params)
        run.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_repeat_preserves_world_id_and_verify_uses_exact_batch(self):
        targets = []

        def generate(args, **kwargs):
            target = Path(args[args.index("--map-dir") + 1])
            self.assertFalse(target.exists())
            targets.append(target)
            folder = target / "routes" / "batch_000001"
            prompt = folder / "instructions" / "instructions.json"
            prompt.parent.mkdir(parents=True)
            for path in [target / "manifest.json", folder / "routes.json", folder / ".complete", prompt]:
                path.touch()
            return subprocess.CompletedProcess(args, 0, json.dumps(dict(
                instructions_path=str(prompt), world_seed=42)), "")

        with patch("dev_ui.jobs.subprocess.run", side_effect=generate):
            for _ in range(2):
                self.jobs.start(dict(seed="42"))
                state = self.finish()
                self.assertEqual(state["state"], "succeeded", state)
                self.assertEqual(state["receipt"]["world_seed"], "42")
                self.assertIn("instructions.json", state["batch_id"])
        self.assertNotEqual(*targets)
        self.assertEqual(targets[0].name, targets[1].name)
        with patch("dev_ui.jobs.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, '{"validation":"passed"}', "")) as run:
            self.jobs.verify(state["batch_id"])
            done = self.finish()
        argv = run.call_args.args[0]
        self.assertIn("--verify-only", argv)
        self.assertIn(str(targets[1]), argv)
        self.assertEqual(done["batch_id"], state["batch_id"])
        self.assertEqual(done["state"], "succeeded")

    def test_exclusive_and_error_tail(self):
        release = threading.Event()

        def fail(args, **kwargs):
            release.wait(5)
            target = Path(args[args.index("--map-dir") + 1])
            folder = target / "routes" / "batch_000001"
            folder.mkdir(parents=True)
            (target / "manifest.json").touch()
            (folder / "generation_report.json").touch()
            return subprocess.CompletedProcess(args, 2, "", "x" * 8000 + "\n采样失败")

        with patch("dev_ui.jobs.subprocess.run", side_effect=fail):
            self.assertEqual(self.jobs.start({})["state"], "running")
            try:
                with self.assertRaises(RuntimeError):
                    self.jobs.start({})
            finally:
                release.set()
            done = self.finish()
        self.assertEqual(done["state"], "failed")
        self.assertIn("batch_000001", done["batch_id"])
        self.assertEqual(done["error"], "采样失败")
        self.assertLessEqual(len(done["log"]), 4000)
