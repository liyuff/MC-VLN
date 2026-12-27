"""A narrow JSON API for trusted local workspaces. Never serve a directory."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import shlex
import sys
from urllib.parse import parse_qs, urlsplit

from . import batches, replay
from .jobs import Jobs, PROJECT


STATIC = Path(__file__).parent / "static"
ASSETS = {"/": ("index.html", "text/html"), "/logo.svg": ("logo.svg", "image/svg+xml"),
          "/ui.css": ("ui.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/map.js": ("map.js", "text/javascript")}


def _display_path(path):
    return (path.relative_to(PROJECT) if path.is_relative_to(PROJECT) else path).as_posix()


def _json(value):
    # Preserve the exact value of large integer seeds in the browser.
    def safe(obj):
        if isinstance(obj, dict):
            return {k: safe(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [safe(v) for v in obj]
        if isinstance(obj, int) and abs(obj) >= 2**53:
            return str(obj)
        return obj
    return json.dumps(safe(value), ensure_ascii=False, allow_nan=False).encode()


class Server(ThreadingHTTPServer):
    def __init__(self, port: int, dataset: Path, staging: Path, runs: Path):
        self.dataset, self.staging, self.runs = (p.resolve() for p in (dataset, staging, runs))
        self.jobs = Jobs(self.staging)
        super().__init__(("127.0.0.1", port), Handler)

    def get(self, endpoint, key):
        if endpoint == "/api/info":
            return dict(dataset=_display_path(self.dataset), staging=_display_path(self.staging),
                        runs=_display_path(self.runs), python=sys.executable,
                        missing=[m for m in ("numpy", "nbtlib") if not importlib.util.find_spec(m)])
        if endpoint == "/api/job":
            return self.jobs.status()
        if endpoint == "/api/batches":
            return batches.list_batches(self.staging)
        if endpoint == "/api/batch":
            result = batches.batch(self.staging, key)
            if result["status"] == "ready":
                # Export a command only. The local server never starts Minecraft.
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
        if endpoint == "/api/episodes":
            return replay.episodes(self.dataset)
        if endpoint == "/api/episode":
            return replay.episode(self.dataset, key)
        if endpoint == "/api/runs":
            return replay.runs(self.runs)
        if endpoint == "/api/run":
            result = replay.run(self.runs, key)
            try:
                result.update(replay.reference(self.dataset, result["episode_id"]))
            except (OSError, ValueError, KeyError):
                result["reference_missing"] = True
            return result
        raise FileNotFoundError("接口不存在")


class Handler(BaseHTTPRequestHandler):
    server: Server

    def _send(self, status, body, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; style-src 'self' 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def _request(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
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
            if url.path == "/api/plan":
                return jobs.plan(data)
            if url.path == "/api/generate":
                return jobs.start(data)
            if url.path == "/api/verify":
                return jobs.verify(data["id"])
            raise FileNotFoundError("接口不存在")
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            return self._send(200, (STATIC / name).read_bytes(), mime + "; charset=utf-8")
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/frame":
            kind = params["kind"]
            root = self.server.dataset if kind == "episode" else self.server.runs
            image = replay.image_path(root, kind, params["id"], int(params["index"]))
            return self._send(200, image.read_bytes(), "image/png" if kind == "episode" else "image/jpeg")
        return self.server.get(url.path, params.get("id", ""))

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
        if int(code) >= 400:
            super().log_request(code, size)
