"""Exercise the loopback API, including the boundaries around local CLI jobs."""
import errno
from http.client import HTTPConnection
from io import StringIO
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from .__main__ import _same_workbench, main
from .server import Server, workspace_id


class StartupTests(unittest.TestCase):
    def test_unrelated_http_service_is_never_opened(self):
        with patch("dev_ui.__main__.HTTPConnection") as connection:
            reply = connection.return_value.getresponse.return_value.__enter__.return_value
            for status, mime, data in (
                (302, "application/json", b"{}"), (200, "text/html", b"<html>"),
                (200, "application/json", b"["), (200, "application/json", b"[]"),
                (200, "application/json", b'{"workspace_id":"another"}'),
            ):
                with self.subTest(status=status, mime=mime, data=data):
                    reply.status = status
                    reply.headers.get_content_type.return_value = mime
                    reply.read.return_value = data
                    self.assertFalse(_same_workbench(8765, "dataset", "stage", "runs"))
            connection.return_value.getresponse.side_effect = TimeoutError()
            self.assertFalse(_same_workbench(8765, "dataset", "stage", "runs"))

    def test_checkout_and_interpreter_participate_in_the_identity(self):
        paths = ("dataset", "stage", "runs")
        original = workspace_id(*paths)
        with patch("dev_ui.server.PROJECT", Path("different-checkout")):
            self.assertNotEqual(workspace_id(*paths), original)
        with patch.object(sys, "executable", "different-python"):
            self.assertNotEqual(workspace_id(*paths), original)

    def test_browser_launch_is_opt_in_and_uses_the_bound_port(self):
        for flag in ([], ["--open-browser"]):
            with (patch("dev_ui.__main__.Server") as server, patch("webbrowser.open") as launch,
                  patch.object(sys, "argv", ["dev_ui", "--port", "0", *flag]),
                  patch.object(sys, "stdout", StringIO())):
                server.return_value.server_port = 17333
                main()
                if flag:
                    launch.assert_called_once_with("http://127.0.0.1:17333/")
                else:
                    launch.assert_not_called()

    def test_only_port_conflicts_suggest_another_port(self):
        win_error = OSError("address already in use")
        win_error.winerror = 10048
        for error, suggest_port in [
            (OSError(errno.EADDRINUSE, "address already in use"), True),
            (OSError(10048, "address already in use"), True),
            (win_error, True),
            (OSError("此暂存区已有工作台在使用，请更换 --staging 或关闭原服务"), False),
            (PermissionError(errno.EACCES, "permission denied"), False),
            (ValueError("评测目录必须在数据集外，并与暂存区分开"), False),
        ]:
            with self.subTest(error=error), patch("dev_ui.__main__.Server", side_effect=error):
                with patch.object(sys, "argv", ["dev_ui"]), patch.object(sys, "stderr", StringIO()) as stderr:
                    with self.assertRaises(SystemExit) as exit_status:
                        main()
                self.assertEqual(exit_status.exception.code, 2)
                output = stderr.getvalue()
                self.assertIn(str(error), output)
                self.assertNotIn("Traceback", output)
                self.assertEqual("--port 0" in output, suggest_port)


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
            self.headers = response.headers
            raw = response.read()
            if response.getheader("Content-Type") == "application/json":
                return response.status, json.loads(raw)
            return response.status, raw
        finally:
            conn.close()

    def ok(self, path, payload=None):
        status, data = self.request(path, payload)
        self.assertEqual(status, 200, data)
        return data

    def test_relaunch_opens_only_the_same_running_workbench(self):
        argv = ["dev_ui", "--port", str(self.server.server_port),
                "--dataset", str(self.dataset), "--runs", str(self.server.runs)]
        initial = self.ok("/api/jobs")
        with (patch("webbrowser.open", return_value=True) as launch,
              patch.object(sys, "stdout", StringIO()), patch.object(sys, "stderr", StringIO())):
            with patch.object(sys, "argv", [*argv, "--open-browser"]):
                main()
            launch.assert_called_once_with(self.origin + "/")
            launch.reset_mock()
            for extra in ([], ["--open-browser", "--staging", str(self.dataset / "other")],
                          ["--open-browser", "--dataset", str(self.dataset.parent / "second")],
                          ["--open-browser", "--runs", str(self.dataset.parent / "other-runs")]):
                with self.subTest(extra=extra), patch.object(sys, "argv", [*argv, *extra]):
                    with self.assertRaises(SystemExit) as error:
                        main()
                    self.assertEqual(error.exception.code, 2)
                    launch.assert_not_called()
            self.assertEqual(self.ok("/api/jobs"), initial)

    def test_relaunch_reports_url_when_browser_cannot_open(self):
        argv = ["dev_ui", "--open-browser", "--port", str(self.server.server_port),
                "--dataset", str(self.dataset), "--runs", str(self.server.runs)]
        with (patch("webbrowser.open", return_value=False), patch.object(sys, "argv", argv),
              patch.object(sys, "stdout", StringIO()), patch.object(sys, "stderr", StringIO()) as stderr):
            with self.assertRaises(SystemExit):
                main()
            self.assertIn(self.origin, stderr.getvalue())

    def wait_for(self, path, ready):
        deadline = time.monotonic() + 10
        while True:
            data = self.ok(path)
            if ready(data):
                return data
            if time.monotonic() >= deadline:
                self.fail(f"Timeout polling {path}: {data}")
            time.sleep(0.03)

    def test_live_workbench_port_cannot_be_shared(self):
        with self.assertRaises(OSError) as conflict:
            with Server(self.server.server_port, self.dataset, self.staging, self.server.runs):
                self.fail("A second server bound to the same port")
        self.assertIn(conflict.exception.errno, (errno.EADDRINUSE, 10048))
        self.assertFalse(self.dataset.exists())

    def test_static_allowlist_and_empty_workspace(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertIn(b"MC-VLN", self.request("/")[1])
        for url in ("/app.js", "/map.js", "/commands.js", "/console.js", "/ui.css", "/logo.svg"):
            self.assertEqual(self.request(url)[0], 200)
        for url in ("/../README.md", "/api/generate", "/server.py"):
            self.assertEqual(self.request(url)[0], 404)
        for url in ("/api/batches", "/api/episodes", "/api/runs"):
            self.assertEqual(self.request(url), (200, []))
        self.assertFalse(self.dataset.exists())

    def test_optional_gallery_uses_only_local_clips_and_single_ranges(self):
        root = self.dataset.parent
        directory = root / ".cache/studio/demos"
        media = directory / "media"
        media.mkdir(parents=True)
        (media / "landmark.jpg").write_bytes(b"poster")
        (media / "landmark.mp4").write_bytes(bytes(range(24)))
        scripts = directory / "tasks.js"
        def tasks(lines):
            clips = {"landmark": dict(frames=20, dist="8 blocks", subtitle=lines),
                     "other": {"code": "do not expose"}}
            scripts.write_text("window.scenes = " + json.dumps(clips) + ";", encoding="utf-8")

        with patch("dev_ui.server.PROJECT", root):
            self.assertEqual(self.ok("/api/info")["demos"], [])
            tasks([[1, 20, "missing start", "invalid"]])
            self.assertEqual(self.ok("/api/info")["demos"], [])
            tasks([[0, 20, "左转", "Turn left."]])
            gallery = self.ok("/api/info")["demos"]
            self.assertEqual([item["id"] for item in gallery], ["landmark"])
            self.assertNotIn("do not expose", str(gallery))
            clip = "/api/demo?id=landmark&kind=mp4"
            self.assertEqual(self.ok("/api/demo?id=landmark&kind=jpg"), b"poster")
            self.assertEqual(self.ok(clip), bytes(range(24)))
            self.assertEqual(self.headers["Accept-Ranges"], "bytes")
            self.assertEqual(self.request(clip, Range="bytes=2-4"), (206, b"\x02\x03\x04"))
            self.assertEqual(self.headers["Content-Range"], "bytes 2-4/24")
            self.assertEqual(self.request(clip, Range="bytes=-1"), (206, b"\x17"))
            self.assertEqual(self.request(clip, Range="bytes=22-"), (206, b"\x16\x17"))
            for invalid in ("bytes=-", "bytes=33-", "bytes=9-8", "bytes=0-2,4-7"):
                self.assertEqual(self.request(clip, Range=invalid)[0], 416)
            for unsafe in ("id=..&kind=jpg", "id=other&kind=jpg", "id=landmark&kind=txt"):
                self.assertEqual(self.request("/api/demo?" + unsafe)[0], 400)

    def test_script_policy_and_origin_checks(self):
        html = self.ok("/").decode()
        csp = self.headers["Content-Security-Policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertNotRegex(csp, r"script-src[^;]*'unsafe-inline'")
        self.assertNotRegex(html, r"(?i)<script\b(?![^>]*\bsrc=)|\son\w+\s*=")
        self.assertEqual(self.request("/api/context", Origin="https://example.invalid")[0], 403)
        command = dict(command_id="world_gen", params={})
        for endpoint in ("/api/jobs/start", "/api/commands/preview", "/api/jobs/cancel", "/api/cache/delete"):
            for headers in ({"Host": "example.invalid"}, {"Origin": "null"}, {"Content-Type": "text/plain"}):
                with self.subTest(endpoint=endpoint, headers=headers):
                    self.assertEqual(self.request(endpoint, command, **headers)[0], 403)
        self.assertFalse(self.dataset.exists())

    def test_catalog_context_preview_and_request_boundaries(self):
        self.assertCountEqual(self.ok("/api/commands")["commands"], [
            "difficulty", "world_gen", "world_verify", "route_gen", "instruction_gen",
            "capture", "api_eval", "dataset_tools", "unittest"])
        context = self.ok("/api/context")
        self.assertEqual(context["maps"], [])
        self.assertIn("all_root", [row["id"] for row in context["tests"]])
        params = dict(seed=str(-2**63), route_seed=str(2**63 - 1), instruction_seed="12")
        preview = self.ok("/api/commands/preview", dict(command_id="difficulty", params=params))
        for field, value in params.items():
            self.assertEqual(preview["params"][field], value)
            for shell in ("powershell", "bash"):
                self.assertIn(value, preview[shell])
        for endpoint in ("/api/jobs/start", "/api/commands/preview"):
            for data in [dict(command_id="world_gen", params={}, argv=["echo"]),
                         dict(command_id="world_gen", params=dict(output_name="../outside")),
                         dict(command_id="unittest", params=dict(target="unknown.py"))]:
                self.assertEqual(self.request(endpoint, data)[0], 400)
        self.assertEqual(self.ok("/api/jobs"), [])
        self.assertFalse(self.dataset.exists())

    def test_stream_cancel_and_delete(self):
        # Exercise real OS pipes and cancellation without starting a game.
        popen = subprocess.Popen
        script = ("import sys,time\nprint('progress', flush=True)\n"
                  "print('warning', file=sys.stderr, flush=True)\ntime.sleep(30)")

        def launch(argv, **opts):
            return popen([sys.executable, "-B", "-c", script], **opts)

        command = dict(command_id="world_gen", params=dict(seed="9223372036854775807"))
        with patch("dev_ui.runner.subprocess.Popen", launch):
            job = self.ok("/api/jobs/start", command)
        key = job["id"]
        self.assertEqual(job["state"], "running")
        logs = "/api/jobs/logs?" + urlencode(dict(id=key))
        rows = self.wait_for(logs, lambda data: len(data["lines"]) >= 2)["lines"]
        self.assertCountEqual([(r["stream"], r["text"]) for r in rows],
                              [("out", "progress"), ("err", "warning")])
        self.assertEqual(self.ok(logs + "&after=" + str(rows[0]["seq"]))["lines"], rows[1:])
        self.assertEqual(self.request("/api/jobs/start", command)[0], 400)
        # A second port must not "recover" the live history as a crashed job.
        with self.assertRaisesRegex(OSError, "暂存区"):
            with Server(0, self.dataset, self.staging, self.server.runs):
                self.fail("Duplicate workspace opened")
        saved = json.loads((self.staging / "ui/jobs/history.json").read_bytes())
        self.assertEqual(saved[0]["state"], "running")
        self.assertEqual(self.request("/api/jobs/cancel", {"id": "job_999999"})[0], 400)
        cache = self.ok("/api/cache")
        self.assertTrue(cache["jobs"][0]["protected"])
        run = cache["staging_runs"][0]
        self.assertTrue(run["protected"])
        delete = "/api/cache/delete"
        for data in [dict(jobs=[key]), dict(staging_runs=[run["id"]])]:
            self.assertEqual(self.request(delete, data)[0], 400)
        self.ok("/api/jobs/cancel", {"id": key})
        latest = self.wait_for("/api/jobs", lambda jobs: jobs[0]["state"] != "running")[0]
        self.assertEqual(latest["state"], "cancelled")
        self.assertEqual(latest["params"]["seed"], command["params"]["seed"])
        self.assertEqual(self.request(delete, dict(jobs=[key], staging_runs=["../../dataset"]))[0], 400)
        self.assertEqual(self.ok(logs)["lines"], rows)
        cleared = self.ok(delete, dict(jobs=[key], include_outputs=True))
        self.assertEqual(cleared["staging_runs"], [])
        self.assertEqual(self.ok("/api/jobs"), [])
        self.assertEqual(self.request(logs)[0], 400)
        self.assertFalse((self.staging / "ui" / run["id"]).exists())
        self.assertFalse((self.staging / "ui/logs" / (key + ".log")).exists())

    def index_episode(self, folder):
        folder.mkdir(parents=True)
        entry = dict(episode_id="episode_000001", world_id="world_000001",
                     capture_id="capture_000001", route_id="route_000001")
        (folder / "index.jsonl").write_text(json.dumps(entry))
        return entry["episode_id"]

    def test_replay_selects_only_listed_datasets(self):
        dataset_id = "captures/cap_000001"
        episode = self.index_episode(self.staging / dataset_id)
        self.assertIn(dict(id=dataset_id, indexed=True), self.ok("/api/datasets"))
        self.assertEqual(self.ok("/api/episodes"), [])
        rows = self.ok("/api/episodes?" + urlencode(dict(dataset_id=dataset_id)))
        self.assertEqual([row["id"] for row in rows], [episode])
        query = urlencode(dict(kind="episode", id=episode, index=0, dataset_id="../" + dataset_id))
        for endpoint in ("/api/episodes", "/api/episode", "/api/frame"):
            self.assertEqual(self.request(endpoint + "?" + query)[0], 400)

    def test_online_credentials_never_returned(self):
        episode = self.index_episode(self.dataset)
        secret = "temporary-key-420"
        params = dict(mode="online", episode_id=episode, model="vision", api_key=secret,
                      api_url="http://127.0.0.1:8888/v1/chat/completions")
        command = dict(command_id="api_eval", params=params)
        preview = self.ok("/api/commands/preview", command)
        completed = subprocess.CompletedProcess([], 0, json.dumps(dict(ending="stop", echo=secret)), secret)
        with patch("dev_ui.runner.subprocess.Popen", return_value=completed):
            job = self.ok("/api/jobs/start", command)
        jobs = self.wait_for("/api/jobs", lambda rows: rows[0]["state"] != "running")
        self.assertEqual(jobs[0]["state"], "succeeded")
        self.assertEqual(jobs[0]["receipt"]["ending"], "stop")
        logs = self.ok("/api/jobs/logs?" + urlencode(dict(id=job["id"])))
        responses = json.dumps([preview, job, jobs, logs, self.ok("/api/job"), self.ok("/api/cache")])
        self.assertNotIn(secret, responses)
        self.assertNotIn('"api_key"', responses)
        # Release the Windows workspace lock before inspecting every file on disk.
        self.server.shutdown()
        self.server.server_close()
        for path in self.staging.rglob("*"):
            if path.is_file():
                self.assertNotIn(secret.encode(), path.read_bytes())
        with Server(0, self.dataset, self.staging, self.server.runs) as reopened:
            self.assertEqual(reopened.runner.list(), jobs)
            self.assertEqual(reopened.runner.logs(job["id"]), logs)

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
