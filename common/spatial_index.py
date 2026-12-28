"""Conservative XZ lookups. Callers still check exact distances and geometry."""

from collections import defaultdict
from math import floor, isfinite


CELL_SIZE = 16


def cells_for_box(x0, z0, x1, z1, radius=0.0, *, cell_size=CELL_SIZE, occupied=None):
    """Cover an inclusive rectangle, optionally restricted to occupied cells."""
    left, right = floor((x0 - radius) / cell_size), floor((x1 + radius) / cell_size)
    top, bottom = floor((z0 - radius) / cell_size), floor((z1 + radius) / cell_size)
    # A large radius or a long diagonal can cover mostly empty space.
    if occupied is not None and (right - left + 1) * (bottom - top + 1) > len(occupied):
        for cx, cz in occupied:
            if left <= cx <= right and top <= cz <= bottom:
                yield cx, cz
        return
    for cx in range(left, right + 1):
        for cz in range(top, bottom + 1):
            if occupied is None or (cx, cz) in occupied:
                yield cx, cz


class SpatialGrid:
    """Index a snapshot of rectangles by ID, without requiring world bounds."""

    def __init__(self, boxes, cell_size=CELL_SIZE):
        if not isfinite(cell_size) or cell_size <= 0:
            raise ValueError("cell_size must be finite and positive")
        self.cell_size = cell_size
        buckets = defaultdict(list)
        for key, box in boxes.items():
            for cell in self.cells_for_box(*box):
                buckets[cell].append(key)
        self._buckets = dict(buckets)

    def cells_for_box(self, x0, z0, x1, z1, radius=0.0, *, occupied=None):
        return cells_for_box(x0, z0, x1, z1, radius, cell_size=self.cell_size, occupied=occupied)

    def near_box(self, x0, z0, x1, z1, radius=0.0) -> list[str]:
        """Return unique candidate IDs in the same order as a sorted full scan."""
        found = set()
        for cell in self.cells_for_box(x0, z0, x1, z1, radius, occupied=self._buckets):
            found.update(self._buckets[cell])
        return sorted(found)

    def near_point(self, x, z, radius=0.0) -> list[str]:
        return self.near_box(x, z, x, z, radius)
