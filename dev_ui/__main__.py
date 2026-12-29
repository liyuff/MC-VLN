"""Start the loopback-only MC-VLN development UI."""
import argparse
import errno
from pathlib import Path

from .server import Server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="Local port, or 0 to choose a free port")
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--staging", type=Path, help="Map workspace, default <dataset>/.staging")
    parser.add_argument("--runs", type=Path, default=Path("api_runs"))
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be in 0..65535")
    try:
        server = Server(args.port, args.dataset, args.staging or args.dataset / ".staging", args.runs)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError as exc:
        in_use = exc.errno in (errno.EADDRINUSE, 10048) or getattr(exc, "winerror", None) == 10048
        parser.error(f"{exc} (try --port 0)" if in_use else str(exc))
    with server:
        print(f"MC-VLN  http://127.0.0.1:{server.server_port}/   [Ctrl+C to stop]", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
