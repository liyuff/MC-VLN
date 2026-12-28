"""Order identical buildings on each side of a straight approach.

This module orders physical footprints. Visibility is checked by the planner.
"""
from bisect import bisect_left
from collections import defaultdict
from itertools import groupby
from math import hypot, isfinite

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


def _projection_margin(houses):
    """Conservative extra reach for the independent projections of a diagonal run."""
    size = 0
    for center, bounds in houses.values():
        if center is None or bounds is None:
            continue
        x0, z0, x1, z1 = bounds
        if not (x0 <= center[0] <= x1 and z0 <= center[1] <= z1):
            # An explicit landmark can project onto the run even if its footprint
            # is arbitrarily far along the street. Keep the full scan in that case.
            return None
        size = max(size, x1 - x0, z1 - z0)
    # On a diagonal, combining extrema of x+z and x-z can overshoot the
    # footprint in X by half its depth, or in Z by half its width.
    return size / 2


def _prefixes(points, houses, frontages, radius, *, scene=None):
    """Yield ordered prefixes, independently of spelling and template type.

    Points and frontage nodes are XZ pairs. Houses map IDs to (center, bounds).
    Prefer a street-facing entrance's spur over the center projection. Count
    both sides independently, even if only one clue is spoken.
    """
    if not houses or radius <= 0:
        return
    margin = _projection_margin(houses) if scene is not None and isfinite(radius) else None
    if margin is not None:
        order = {bid: i for i, bid in enumerate(houses)}
    for forward, indices in _runs(points):
        candidates = houses
        if margin is not None:
            x, z = points[indices[0]]
            u, v = points[indices[-1]]
            padding = radius + margin if all(forward) else radius
            nearby = scene.building_grid.near_box(min(x, u), min(z, v), max(x, u), max(z, v), padding)
            # Keep manifest order for the two sides and tied projections.
            candidates = sorted((bid for bid in nearby if bid in houses), key=order.__getitem__)
        # In Minecraft XZ, turning right maps east (+X) to south (+Z).
        # Keep unnormalised projections to compare grid positions exactly.
        right = -forward[1], forward[0]
        street = _dot(right, points[indices[0]])
        reach = radius * hypot(*forward)
        step = _dot(forward, forward)  # One grid step projects to 2 on a diagonal.
        stations = [_dot(forward, points[i]) for i in indices]
        sides = defaultdict(list)
        for bid in candidates:
            center, bounds = houses[bid]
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
                yield (list(ids), list(indices_passed), side, indices[0],
                       "frontage" if on_street else "center")


def count_houses(points, houses, frontages, radius, *, scene=None):
    """Replay the exact evidence and wording of pre-switch house manifests."""
    for ids, steps, side, start, ref in _prefixes(points, houses, frontages, radius, scene=scene):
        phrase = f"the {ordinal(len(ids))} house on your {side}"
        evidence = dict(house_ordinal=len(ids), house_side=side, count_from_index=start,
                        counted_house_ids=ids, counted_house_indices=steps, house_reference=ref)
        yield steps[-1], ids[-1], phrase, evidence


def count_templates(points, scene, radius):
    """A namesake of another design must never be silently skipped while counting."""
    for ids, steps, side, start, ref in _prefixes(points, scene.ordinal_candidates, scene.frontages, radius,
                                                 scene=scene):
        n = len(ids)
        if n < 2 or (scene.ordinal_count is not None and n != scene.ordinal_count):
            continue
        buildings = [scene.buildings[k] for k in ids]
        target = buildings[-1]
        label = target["building_ref"]
        palette = target.get("palette_index", 0)
        if any(b.get("template_id") != scene.ordinal_template
               or b.get("palette_index", 0) != palette
               or b["building_ref"].casefold() != label.casefold()
               or not b.get("navigation", {}).get("can_be_ordinal")
               or not b["navigation"].get("can_be_landmark")
               or b.get("worldgen_tier") == "prop" for b in buildings):
            continue
        noun = label.removeprefix("the ")
        phrase = f"the {ordinal(n)} {noun} on your {side}"
        evidence = dict(building_ordinal=n, ordinal_template_id=scene.ordinal_template,
                        ordinal_name=noun, ordinal_side=side, ordinal_reference=ref,
                        count_from_index=start, counted_building_ids=ids, counted_building_indices=steps)
        yield steps[-1], ids[-1], phrase, evidence
