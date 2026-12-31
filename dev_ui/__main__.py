"""Start the loopback-only MC-VLN development UI."""
import argparse
import errno
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path

from .server import Server, workspace_id


def _same_workbench(port, dataset, staging, runs, archive=None):
    """Check the existing loopback listener without a proxy or redirects."""
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/info")
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                return False
            info = json.loads(response.read(65536))
            return isinstance(info, dict) and info.get("workspace_id") == workspace_id(dataset, staging, runs, archive)
    except (HTTPException, OSError, ValueError, RecursionError):
        return False
    finally:
        conn.close()


def _open_browser(url):
    import webbrowser
    try:
        return webbrowser.open(url)
    except (OSError, webbrowser.Error):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="Local port, or 0 to choose a free port")
    parser.add_argument("--open-browser", action="store_true", help="Start or reopen this local workbench")
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--staging", type=Path, help="Map workspace, default <dataset>/.staging")
    parser.add_argument("--runs", type=Path, default=Path("api_runs"))
    parser.add_argument("--archive", type=Path, default=os.environ.get("MCVLN_REPLAY_ARCHIVE") or None,
                        help="Optional read-only root of local experiment folders containing trial/")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be in 0..65535")
    staging = args.staging or args.dataset / ".staging"
    try:
        server = Server(args.port, args.dataset, staging, args.runs, args.archive)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError as exc:
        in_use = exc.errno in (errno.EADDRINUSE, 10048) or getattr(exc, "winerror", None) == 10048
        if in_use and args.open_browser and args.port and _same_workbench(
                args.port, args.dataset, staging, args.runs, args.archive):
            url = f"http://127.0.0.1:{args.port}/"
            print(f"MC-VLN  {url}   [already running]", flush=True)
            if not _open_browser(url):
                parser.error(f"Open {url} in your browser.")
            return
        parser.error(f"{exc} (try --port 0)" if in_use else str(exc))
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"MC-VLN  {url}   [Ctrl+C to stop]", flush=True)
        if args.open_browser and not _open_browser(url):
            print("Open the address above in your browser.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
