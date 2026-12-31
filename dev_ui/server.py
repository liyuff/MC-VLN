"""A narrow JSON API for trusted local workspaces. Never serve a directory."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
from urllib.parse import parse_qs, urlsplit

from . import batches, demos, replay
from .commands import Commands, PROJECT, catalog
from .jobs import Jobs
from .cache import Cache
from .export import export_batch
from .scene import SceneCache


STATIC = Path(__file__).parent / "static"
ASSETS = {"/": ("index.html", "text/html"), "/logo.svg": ("logo.svg", "image/svg+xml"),
          "/ui.css": ("ui.css", "text/css"),
          "/studio.css": ("studio.css", "text/css"),
          "/studio.js": ("studio.js", "text/javascript"),
          "/viewer.js": ("viewer.js", "text/javascript"),
          "/review.js": ("review.js", "text/javascript"),
          "/gallery.js": ("gallery.js", "text/javascript"),
          "/mini-map.js": ("mini-map.js", "text/javascript"),
          "/landscape.js": ("landscape.js", "text/javascript"),
          "/voxel-view.js": ("voxel-view.js", "text/javascript"),
          "/commands.js": ("commands.js", "text/javascript"),
          "/console.js": ("console.js", "text/javascript"),
          "/app.js": ("app.js", "text/javascript"), "/map.js": ("map.js", "text/javascript")}


def _display_path(path):
    return (path.relative_to(PROJECT) if path.is_relative_to(PROJECT) else path).as_posix()


def workspace_id(dataset, staging, runs, archive=None):
    """Distinguish local checkouts even when all display paths are relative."""
    paths = (PROJECT, sys.executable, dataset, staging, runs) + ((archive,) if archive else ())
    key = [os.path.normcase(os.path.abspath(path)) for path in paths]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def _preview_path(route):
    """Use capture's lateral targets without starting a simulator or changing the reference."""
    try:
        from capture.gates import gate_targets
        from capture.obstacles import motion_targets
        path = route["path_world"]
        if not path:
            return None
        targets, _ = motion_targets(path, route.get("obstacles", []))
        for key in ("interactions", "dynamic_obstacles"):
            targets, _ = gate_targets(targets, route.get(key, []))
        return targets
    except (ImportError, AttributeError, IndexError, KeyError, TypeError, ValueError):
        # Older files can still be checked on the original map.
        return None


def _json(value):
    # Preserve the exact value of large integer seeds in the browser.
    def safe(obj):
        if isinstance(obj, dict):
            return {k: (str(v) if (k == "seed" or k.endswith("_seed")) and type(v) is int else safe(v))
                    for k, v in obj.items() if k.lower() not in ("api_key", "mcvln_api_key")}
        if isinstance(obj, list):
            return [safe(v) for v in obj]
        if isinstance(obj, int) and abs(obj) >= 2**53:
            return str(obj)
        return obj
    return json.dumps(safe(value), ensure_ascii=False, allow_nan=False).encode()


class Server(ThreadingHTTPServer):
    # Windows SO_REUSEADDR can bind a second listener to a live workbench port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, port: int, dataset: Path, staging: Path, runs: Path, archive: Path | None = None):
        self.runner = None
        self.scenes = SceneCache()
        self.dataset, self.staging, self.runs = (p.absolute() for p in (dataset, staging, runs))
        self.commands = Commands(self.staging, self.dataset, self.runs)
        self.archive = archive.absolute() if archive else None
        if self.archive:
            if (not batches._plain(self.archive) or self.archive == self.archive.parent or
                    any(p.is_relative_to(self.archive) or self.archive.is_relative_to(p)
                        for p in (self.runs, self.staging, self.dataset))):
                raise ValueError("历史目录需与数据集、暂存区和评测输出目录分开，不能使用根目录或链接")
        super().__init__(("127.0.0.1", port), Handler)
        try:
            # A failed bind must not mark another instance's live job as interrupted.
            self.jobs = Jobs(self.staging, self.commands, exclusive=True)
            self.runner = self.jobs.runner
            self.cache = Cache(self.staging, self.dataset, self.runs, self.runner)
        except Exception:
            super().server_close()
            raise

    def server_close(self):
        super().server_close()
        if self.runner is not None:
            self.runner.close()

    def get(self, endpoint, key, dataset_id="dataset"):
        if endpoint == "/api/commands":
            return catalog()
        if endpoint == "/api/context":
            return self.commands.context()
        if endpoint == "/api/info":
            return dict(dataset=_display_path(self.dataset), staging=_display_path(self.staging),
                        demos=demos.catalog(PROJECT),
                        runs=_display_path(self.runs), python=sys.executable,
                        workspace_id=workspace_id(self.dataset, self.staging, self.runs, self.archive),
                        missing=[m for m in ("numpy", "nbtlib") if not importlib.util.find_spec(m)])
        if endpoint == "/api/job":
            return self.jobs.status()
        if endpoint == "/api/jobs":
            return self.runner.list()
        if endpoint == "/api/cache":
            return self.cache.scan()
        if endpoint == "/api/batches":
            return batches.list_batches(self.staging)
        if endpoint == "/api/batch":
            result = batches.batch(self.staging, key)
            result["preview_paths"] = {r["route_id"]: _preview_path(r) for r in result["routes"]}
            if result["status"] == "ready":
                # Preserve the legacy one-click Bash export for a single route.
                world = self.staging / result["map_dir"]
                args = ["python", "-m", "capture", "--map-dir", _display_path(world),
                        "--routes-path", "routes/routes.json" if result["batch"] == "legacy"
                        else f"routes/{result['batch']}/routes.json",
                        "--instructions-path", (self.staging / key).relative_to(world).as_posix(),
                        "--output-dir", _display_path(self.dataset)]
                if result["return_to_start"]:
                    args.append("--return-to-start")
                if (self.dataset / "index.jsonl").is_file():
                    args.append("--append")
                for row in result["instructions"]:
                    for variant in row["instructions"]:
                        variant["capture_command"] = shlex.join(
                            args + ["--route-id", row["route_id"], "--variant-id", str(variant["variant_id"])])
            return result
        if endpoint == "/api/datasets":
            return self.commands.datasets()
        if endpoint == "/api/episodes":
            return replay.episodes(self.commands.replay_root(dataset_id))
        if endpoint == "/api/episode":
            return replay.episode(self.commands.replay_root(dataset_id), key)
        if endpoint == "/api/runs":
            return replay.runs(self.runs) + replay.archive_runs(self.archive)
        if endpoint == "/api/run":
            root, name = self.run_location(key)
            result = replay.run(root, name)
            if root == self.archive:
                result.update(id=key, archived=True)
                if result.get("reference_source") != "task":
                    result["reference_missing"] = True
                return result
            if result.get("reference_source") == "task":
                return result
            try:
                result.update(replay.reference(self.dataset, result["episode_id"]))
            except (OSError, ValueError, KeyError):
                result["reference_missing"] = True
            return result
        raise FileNotFoundError("接口不存在")

    def run_location(self, key):
        # ':' is not valid in a normal run ID. Archive IDs cannot be used by
        # commands, the cache manager, or any other write endpoint.
        if isinstance(key, str) and key.startswith("history:"):
            return self.archive, replay.archived_trial(self.archive, key.removeprefix("history:"))
        return self.runs, key


class Handler(BaseHTTPRequestHandler):
    server: Server

    def _headers(self, status, size, mime, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        if mime == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="MC-VLN.zip"')
        self.send_header("Content-Length", str(size))
        for name, value in extra:
            self.send_header(name, value)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; style-src 'self' 'unsafe-inline'")
        self.end_headers()

    def _send(self, status, body, mime="application/json"):
        self._headers(status, len(body), mime)
        self.wfile.write(body)

    def _demo(self, name, kind):
        path = demos.asset(PROJECT, name, kind)
        if kind == "jpg":
            return self._send(200, path.read_bytes(), "image/jpeg")
        value = self.headers.get("Range")
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            try:
                start, end = demos.byte_range(value, size)
            except ValueError:
                return self._headers(416, 0, "video/mp4", [("Content-Range", f"bytes */{size}")])
            extra = [("Accept-Ranges", "bytes")]
            if value:
                extra.append(("Content-Range", f"bytes {start}-{end}/{size}"))
            remaining = end - start + 1
            self._headers(206 if value else 200, remaining, "video/mp4", extra)
            stream.seek(start)
            while remaining:
                data = stream.read(min(remaining, 256 * 1024))
                if not data:
                    break
                self.wfile.write(data)
                remaining -= len(data)

    def _request(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        if (host not in (f"127.0.0.1:{port}", f"localhost:{port}")
                or self.headers.get("Origin") not in (None, f"http://{host}")):
            raise PermissionError("仅允许本机访问")
        url = urlsplit(self.path)
        if self.command == "POST":
            if (self.headers.get("Origin") != f"http://{host}"
                    or self.headers.get_content_type() != "application/json"):
                raise PermissionError("请从本地工作台提交")
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 16384:
                raise ValueError("请求长度无效")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("请求参数格式无效")
            jobs = self.server.jobs
            if url.path in ("/api/commands/preview", "/api/jobs/start"):
                if set(data) != {"command_id", "params"}:
                    raise ValueError("请提交命令编号和结构化参数")
                if url.path == "/api/commands/preview":
                    return jobs.preview(data["command_id"], data["params"])
                return self.server.commands.start(self.server.runner, data["command_id"], data["params"])
            if url.path == "/api/jobs/cancel":
                return self.server.runner.cancel(data["id"])
            if url.path == "/api/cache/delete":
                return self.server.cache.delete(data)
            if url.path == "/api/plan":
                return jobs.plan(data)
            if url.path == "/api/generate":
                return jobs.start(data)
            if url.path == "/api/verify":
                return jobs.verify(data["id"])
            raise FileNotFoundError("接口不存在")
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            return self._send(200, replay._child(STATIC, name).read_bytes(), mime + "; charset=utf-8")
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/demo":
            return self._demo(params["id"], params["kind"])
        if url.path == "/api/scene":
            blob = self.server.scenes.get(self.server.staging, params["id"])
            return self._send(200, blob, "application/octet-stream")
        if url.path == "/api/export":
            blob = export_batch(self.server.staging, params["id"])
            return self._send(200, blob, "application/zip")
        if url.path == "/api/jobs/logs":
            return self.server.runner.logs(params["id"], int(params.get("after", "0")))
        dataset_id = params.get("dataset_id", "dataset")
        if url.path == "/api/frame":
            kind = params["kind"]
            root, key = ((self.server.commands.replay_root(dataset_id), params["id"]) if kind == "episode"
                         else self.server.run_location(params["id"]))
            image = replay.image_path(root, kind, key, int(params["index"]))
            return self._send(200, image.read_bytes(), "image/png" if kind == "episode" else "image/jpeg")
        return self.server.get(url.path, params.get("id", ""), dataset_id)

    def _handle(self):
        try:
            result = self._request()
            if result is not None:
                self._send(200, _json(result))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            status = 403 if isinstance(exc, PermissionError) else 404 if isinstance(exc, FileNotFoundError) else 400
            self._send(status, _json({"error": str(exc)}))

    do_GET = do_POST = _handle

    def log_request(self, code="-", size="-"):
        # Do not log query strings, request bodies, or untrusted request text.
        if int(code) >= 400:
            self.log_message("HTTP %s", code)
