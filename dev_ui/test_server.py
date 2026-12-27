"""Exercise the loopback API, including the boundaries around local CLI jobs."""
from http.client import HTTPConnection
import json
from pathlib import Path
import shlex
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from .server import Server


class ServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dataset = Path(tmp.name).resolve() / "my dataset"
        self.staging = self.dataset / ".staging"
        self.server = Server(0, self.dataset, self.staging, self.dataset.parent / "runs")
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        quiet = patch("dev_ui.server.Handler.log_request")
        quiet.start()
        self.addCleanup(quiet.stop)

    def request(self, path, payload=None, **headers):
        conn = HTTPConnection(*self.server.server_address, timeout=10)
        try:
            if payload is not None:
                headers.setdefault("Content-Type", "application/json")
                headers.setdefault("Origin", self.origin)
                conn.request("POST", path, json.dumps(payload), headers)
            else:
                conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            if response.getheader("Content-Type") == "application/json":
                return response.status, json.loads(raw)
            return response.status, raw
        finally:
            conn.close()

    def test_static_allowlist_and_empty_workspace(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertIn(b"MC-VLN", self.request("/")[1])
        for url in ("/app.js", "/map.js", "/ui.css", "/logo.svg"):
            self.assertEqual(self.request(url)[0], 200)
        for url in ("/../README.md", "/api/generate", "/server.py"):
            self.assertEqual(self.request(url)[0], 404)
        for url in ("/api/batches", "/api/episodes", "/api/runs"):
            self.assertEqual(self.request(url), (200, []))
        self.assertFalse(self.dataset.exists())

    def test_only_accept_local_json_job_requests(self):
        self.assertEqual(self.request("/api/info", Host="example.invalid")[0], 403)
        with patch.object(self.server.jobs, "start") as start:
            for headers in [{"Origin": "https://example.invalid"}, {"Content-Type": "text/plain"}]:
                self.assertEqual(self.request("/api/generate", {}, **headers)[0], 403)
            start.assert_not_called()
        self.assertEqual(self.request("/api/generate", {"command": "abc"})[0], 400)
        self.assertEqual(self.request("/api/job")[1]["state"], "idle")
        status, result = self.request("/api/plan", {"seed": "9223372036854775807"})
        self.assertEqual(status, 200)
        self.assertEqual(result["params"]["seed"], "9223372036854775807")
        self.assertFalse(self.dataset.exists())

    def test_capture_command_targets_exact_variant_and_revision(self):
        batch = self.staging / "map 42/routes/batch_000003"
        version = batch / "instruction_versions/version_000002"
        version.mkdir(parents=True)
        (self.dataset / "index.jsonl").touch()
        (batch.parents[1] / "manifest.json").write_text('{"seed":9223372036854775807}')
        (batch / ".complete").touch()
        row = dict(route_id="route_000004")
        (batch / "routes.json").write_text(json.dumps([row]))
        prompt = version / "instructions.json"
        prompt.write_text(json.dumps([dict(row, instructions=[dict(variant_id=1)])]))
        url = "/api/batch?" + urlencode({"id": prompt.relative_to(self.staging).as_posix()})
        status, data = self.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(data["manifest"]["seed"], "9223372036854775807")
        cmd = shlex.split(data["instructions"][0]["instructions"][0]["capture_command"])
        self.assertIn("--append", cmd)
        self.assertEqual(cmd[cmd.index("--route-id") + 1], "route_000004")
        self.assertEqual(cmd[cmd.index("--variant-id") + 1], "1")
        self.assertEqual(cmd[cmd.index("--routes-path") + 1], "routes/batch_000003/routes.json")
        self.assertEqual(cmd[cmd.index("--instructions-path") + 1],
                         "routes/batch_000003/instruction_versions/version_000002/instructions.json")
        self.assertFalse("capture_command" in prompt.read_text())
