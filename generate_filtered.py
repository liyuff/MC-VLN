"""Compatibility entry point for the reviewed MC-VLN template library."""

import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent / "mcvln" / "world_generation"))
    from generation.cli import main as cli

    # WorldSpec loads the reviewed list in both the CLI and Python API.
    sys.argv.insert(1, "generate")
    cli()


if __name__ == "__main__":
    main()
