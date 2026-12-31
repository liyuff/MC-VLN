"""Disk accounting and deletion policy for temporary workbench artifacts."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from .cache import Cache
from .runner import Runner


def write(path, value=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf8")
    return path


class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dataset = self.root / "dataset"
        self.staging = self.dataset / ".staging"
        self.runs = self.root / "api_runs"
        self.world = self.staging / "ui/run_000001/map_42"
        self.evaluation = self.runs / "ui/eval_000002_episode_1"
        self.log = write(self.staging / "ui/logs/job_000001.log", "line")
        job = dict(id="job_000001", state="succeeded", command_id="difficulty", started=1,
                   outputs=[str(self.world)], targets=[str(self.world)])
        self.history = write(self.staging / "ui/jobs/history.json", json.dumps([job]))
        self.runner = Runner(self.staging)
        self.cache = Cache(self.staging, self.dataset, self.runs, self.runner)
        self.formal = write(self.dataset / "index.jsonl", "keep")
        write(self.world / "manifest.json", "{}")

    def test_inventory_and_independent_selection(self):
        batch = self.world / "routes/batch_000001"
        write(batch / ".complete")
        write(batch / "routes.json", "[]")
        write(batch / "instructions/instructions.json", "{}")
        capture = write(self.staging / "captures/cap_000002/index.jsonl", "rows")
        summary = write(self.evaluation / "summary.json", json.dumps(
            dict(episode="episode_1", model="test", scored=True, success=False, ending="budget")))
        listing = self.cache.scan()
        self.assertEqual(listing["total_bytes"], self.history.stat().st_size + summary.stat().st_size + 14)
        self.assertEqual(listing["jobs"][0]["bytes"], 4)
        rows = {r["id"]: r for r in listing["staging_runs"]}
        self.assertEqual(rows["run_000001"]["map_names"], ["map_42"])
        self.assertEqual(rows["run_000001"]["status"], "ready")
        self.assertEqual(listing["eval_runs"][0]["episode_id"], "episode_1")
        self.assertEqual(listing["eval_runs"][0]["ending"], "budget")
        self.cache.delete(dict(jobs=["job_000001"]))
        self.assertFalse(self.log.exists())
        self.assertEqual(json.loads(self.history.read_bytes()), [])
        self.assertTrue(self.world.exists())
        self.cache.delete(dict(staging_runs=["captures/cap_000002"], eval_runs=[self.evaluation.name]))
        self.assertFalse(capture.exists())
        self.assertFalse(summary.exists())
        self.assertTrue(self.world.exists())
        self.assertTrue(self.formal.is_file())

    def test_ready_reserve_keeps_the_whole_run_out_of_incomplete_filter(self):
        write(self.world / "routes/batch_000001/generation_report.json", "{}")
        other = self.world.parent / "map_43"
        write(other / "manifest.json", "{}")
        batch = other / "routes/batch_000001"
        write(batch / ".complete")
        write(batch / "routes.json", "[]")
        write(batch / "instructions/instructions.json", "{}")
        row, = self.cache.scan()["staging_runs"]
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["map_names"], ["map_42", "map_43"])

    def test_include_outputs_never_deletes_inputs_or_manual_maps(self):
        manual = write(self.staging / "maps/map_23/manifest.json")
        self.runner.history[0]["outputs"].extend([str(manual.parent), str(self.dataset)])
        self.cache.delete(dict(jobs=["job_000001"], include_outputs=True))
        self.assertFalse(self.world.parent.exists())
        self.assertTrue(manual.exists())
        self.assertTrue(self.formal.exists())

    def test_running_job_protects_log_inputs_and_outputs(self):
        write(self.evaluation / "summary.json", "{}")
        self.runner.history[0].update(state="running", targets=["***"])
        self.runner.active_paths = (str(self.evaluation / "summary.json"),)
        listing = self.cache.scan()
        for group in ("jobs", "staging_runs", "eval_runs"):
            row = listing[group][0]
            self.assertTrue(row["protected"])
            with self.assertRaises(ValueError):
                self.cache.delete({group: [row["id"]]})
        self.assertTrue(self.log.exists())
        self.assertTrue(self.world.exists())
        self.assertTrue(self.evaluation.exists())

    def test_reject_unknown_ids_and_formal_dataset_before_any_delete(self):
        manual = write(self.runs / "manual/summary.json")
        for bad in ["../maps", "run_000001/map_42", "ui/run_000001", str(self.dataset), "run_.."]:
            with self.assertRaises(ValueError):
                self.cache.delete(dict(staging_runs=["run_000001", bad], jobs=["job_000001"]))
        with self.assertRaises(ValueError):
            self.cache.delete(dict(eval_runs=["../manual"]))
        formal = write(self.dataset / "captures/cap_000001/capture.json")
        overlap = Cache(self.dataset, self.dataset, self.runs, self.runner)
        with self.assertRaises(ValueError):
            overlap.delete(dict(staging_runs=["captures/cap_000001"]))
        self.assertTrue(all(p.exists() for p in (self.log, self.world, self.formal, formal, manual)))

    def test_shared_workspace_and_runs_root(self):
        base = self.root / "workspace"
        for name in ["jobs", "logs", "run_000001", "eval_000001"]:
            (base / "ui" / name).mkdir(parents=True)
        cache = Cache(base, self.dataset, base, Runner(base))
        self.assertEqual([r["id"] for r in cache.scan()["eval_runs"]], ["eval_000001"])
        for name in ["jobs", "logs", "run_000001"]:
            with self.assertRaises(ValueError):
                cache.delete(dict(eval_runs=[name]))

    def test_reject_parent_and_nested_links(self):
        for dest in [self.staging / "ui/run_000002", self.world / "nested"]:
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(self.dataset), str(dest))
            else:
                dest.symlink_to(self.dataset, target_is_directory=True)
        self.assertEqual(self.cache.scan()["staging_runs"], [])
        for key in ["run_000001", "run_000002"]:
            with self.assertRaises(ValueError):
                self.cache.delete(dict(staging_runs=[key]))
        self.assertTrue(self.formal.exists())
