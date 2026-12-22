"""Number houses on each side of a straight approach, before choosing wording.

This module orders physical footprints. Visibility is checked by the planner.
"""
from bisect import bisect_left
from collections import defaultdict
from itertools import groupby
from math import hypot

from .relations import _axis, _delta


def ordinal(n):
    words = ("", "first", "second", "third", "fourth", "fifth", "sixth", "seventh",
             "eighth", "ninth", "tenth", "eleventh", "twelfth")
    if 1 <= n < len(words):
        return words[n]
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _runs(points):
    # Keep the original path indices, skipping stationary samples without
    # resetting the count. A turn belongs to the incoming run.
    edges = ((_axis(_delta(points[i - 1], points[i])), i)
             for i in range(1, len(points)) if points[i] != points[i - 1])
    start = 0
    for heading, group in groupby(edges, key=lambda pair: pair[0]):
        indices = [start]
        indices.extend(i for _, i in group)
        if heading:
            yield heading, indices
        start = indices[-1]


def _dot(axis, point):
    return axis[0] * point[0] + axis[1] * point[1]


def _extent(axis, box):
    """Minimum and maximum dot products over an axis-aligned footprint."""
    x0, z0, x1, z1 = box
    dx, dz = axis
    if dx < 0:
        x0, x1 = x1, x0
    if dz < 0:
        z0, z1 = z1, z0
    return x0 * dx + z0 * dz, x1 * dx + z1 * dz


def count_houses(points, houses, frontages, radius):
    """Yield (path index, instance ID, phrase, evidence) for each ranked house.

    Points and frontage nodes are XZ pairs. Houses map IDs to (center, bounds).
    Prefer a street-facing entrance's spur over the center projection. Count
    both sides independently, even if only one clue is spoken.
    """
    for forward, indices in _runs(points):
        # In Minecraft XZ, turning right maps east (+X) to south (+Z).
        # Keep unnormalised projections to compare grid positions exactly.
        right = -forward[1], forward[0]
        street = _dot(right, points[indices[0]])
        reach = radius * hypot(*forward)
        step = _dot(forward, forward)  # One grid step projects to 2 on a diagonal.
        stations = [_dot(forward, points[i]) for i in indices]
        sides = defaultdict(list)
        for bid, (center, bounds) in houses.items():
            if center is None:
                continue
            box = bounds or (*center, *center)
            low, high = _extent(right, box)
            if low <= street <= high or low > street + reach or high < street - reach:
                continue
            side = "right" if low > street else "left"
            lo, hi = _extent(forward, box)
            frontage = frontages.get(bid)
            on_street = (frontage is not None and _dot(right, frontage) == street
                         and lo <= _dot(forward, frontage) <= hi)
            offset = _dot(forward, frontage if on_street else center)
            if not stations[0] < offset <= stations[-1]:
                continue
            pos = bisect_left(stations, offset)
            if offset - stations[pos - 1] <= stations[pos] - offset:
                pos -= 1
            if not pos or abs(stations[pos] - offset) > step / 2:
                pos = None  # Sparse path with no trustworthy pass location.
            sides[side].append((lo, hi, pos, bid, on_street))

        for side, items in sides.items():
            items.sort(key=lambda item: item[0])
            ids, indices_passed = [], []
            for i, (_, hi, pos, bid, on_street) in enumerate(items):
                # Never break a tie by template ID or rank later houses using
                # an uncertain prefix. The opposite side remains independent.
                if pos is None:
                    break
                if i + 1 < len(items):
                    next_lo, _, next_pos, _, _ = items[i + 1]
                    if next_lo <= hi or next_pos == pos:
                        break
                ids.append(bid)
                indices_passed.append(indices[pos])
                phrase = f"the {ordinal(len(ids))} house on your {side}"
                evidence = dict(house_ordinal=len(ids), house_side=side, count_from_index=indices[0],
                                counted_house_ids=list(ids), counted_house_indices=list(indices_passed),
                                house_reference="frontage" if on_street else "center")
                yield indices[pos], bid, phrase, evidence
