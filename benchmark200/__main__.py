"""Command line entry point for the fixed MC-VLN benchmark."""

from argparse import ArgumentParser
from pathlib import Path

from .batch200 import dispatch, plans


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("plan", "Validate the fixed allocation and export plan.json"),
        ("sample", "Generate one offline example without recording"),
        ("run", "Start or resume generation and measured recording"),
        ("audit", "Recheck accepted recordings and regenerate the report"),
    ):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("--output", required=True, type=Path, help="Directory outside the repository")
        if name == "sample":
            cmd.add_argument("--task", required=True, metavar="ID", choices=[t["id"] for t in plans()])
            cmd.add_argument("--seed", required=True, type=int)
        if name in {"run", "audit"}:
            cmd.add_argument(
                "--runtime-root", required=True, type=Path, help="Directory containing qa_runtime"
            )
        if name == "run":
            cmd.add_argument("--smoke", action="store_true", help="Run two separate development seeds")
    args = parser.parse_args()
    try:
        return 0 if dispatch(args) else 1
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
