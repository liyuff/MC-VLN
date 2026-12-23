"""Run the standalone generator from the repository root."""

import sys
from pathlib import Path


def main():
    # The standalone generation package also runs inside world_generation/.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from generation.cli import main as run

    run()


if __name__ == "__main__":
    main()
