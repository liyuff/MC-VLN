"""Short form of python -m world_generation generate."""

import sys
from world_generation.__main__ import main as world_main


def main():
    sys.argv.insert(1, "generate")
    world_main()


if __name__ == "__main__":
    main()
