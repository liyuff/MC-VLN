"""Verified walkable geometry, queried in local (x, z) coordinates."""

from functools import cached_property, wraps
from math import floor

from world_generation.trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE
from world_generation.frontage import checked_frontage
from world_generation.grades import read_pavement
from world_generation.obstacles import gap_offsets, verify_obstacles

from .spatial_index import CELL_SIZE, cells_for_box


def _invalidates_grid(method):
    @wraps(method)
    def mutate(self, *args):
        try:
            return method(self, *args)
        finally:
            # An iterator passed to extend can fail after adding some items.
            self.__dict__.pop("grid", None)
    return mutate


class _FootprintList(list):
    """Keep direct list edits visible to collision queries. Order is irrelevant."""

    append = _invalidates_grid(list.append)
    extend = _invalidates_grid(list.extend)
    insert = _invalidates_grid(list.insert)
    remove = _invalidates_grid(list.remove)
    pop = _invalidates_grid(list.pop)
    clear = _invalidates_grid(list.clear)
    __setitem__ = _invalidates_grid(list.__setitem__)
    __delitem__ = _invalidates_grid(list.__delitem__)
    __iadd__ = _invalidates_grid(list.__iadd__)
    __imul__ = _invalidates_grid(list.__imul__)

    @cached_property
    def grid(self):
        buckets = {}
        for rect in self:
            for cell in cells_for_box(*rect):
                buckets.setdefault(cell, []).append(rect)
        return {cell: tuple(rects) for cell, rects in buckets.items()}


def crossing_rows(site):
    """One centerline point for each road row spanned by one jump or bypass."""
    x, y, z = site["center"]
    for t in gap_offsets(site) or (0,):
        yield (x+t, y, z) if site["axis"] == "x" else (x, y, z+t)


class NavigationGeometry:
    """Keep only rectangles and recorded obstacle positions, independent of world area."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.interactions = manifest.get("interactions", [])
        self.dynamic_obstacles = manifest.get("dynamic_obstacles", [])
        self.max_trigger_distance = manifest.get("spec", {}).get("max_trigger_distance", DEFAULT_MAX_TRIGGER_DISTANCE)
        world = manifest["world"]
        bounds = world["bounds"]
        low, size = bounds["min"], bounds["size"]
        y = world["feet_y"]
        if (len(low) != 3 or len(size) != 3 or any(type(n) is not int for n in (*low, *size, y))
                or min(size) < 1 or not low[1] < y < low[1] + size[1] - 1
                or ("max" in bounds and bounds["max"] != [a+b-1 for a, b in zip(low, size)])
                or world.get("surface_y", y-1) != y-1):
            raise ValueError("Invalid navigation bounds or feet height")
        ox, _, oz = low
        self.origin = (ox, y, oz)
        self.pavement = read_pavement(manifest)
        self.width, _, self.length = size
        roads = manifest["road_network"]
        segments = roads.get("segments", [])
        by_id = segments if isinstance(segments, dict) else {s.get("segment_id"): s for s in segments}
        buildings = manifest.get("buildings", [])
        self.footprints = _FootprintList()
        for building in buildings.values() if isinstance(buildings, dict) else buildings:
            box = building.get("footprint_xz") or building.get("bbox")
            if box is None and "schema_version" not in manifest:
                continue  # Legacy entrance-only records.
            if not box:
                raise ValueError("Missing building footprint")
            lo, hi = box["min"], box["max"]
            if (len(lo) not in (2, 3) or len(hi) != len(lo)
                    or any(type(v) is not int for v in (*lo, *hi))
                    or lo[0] > hi[0] or lo[-1] > hi[-1]):
                raise ValueError("Invalid building footprint")
            x0, z0, x1, z1 = lo[0]-ox, lo[-1]-oz, hi[0]-ox, hi[-1]-oz
            spur = checked_frontage(building, by_id)
            if spur is None:
                self.footprints.append((x0, z0, x1, z1))
                continue
            # Subtract only the owner's validated entrance. A different
            # footprint at the same coordinates would still block navigation.
            a, b = spur["bbox_xz"]["min"], spur["bbox_xz"]["max"]
            left, top = max(x0, a[0]-ox), max(z0, a[1]-oz)
            right, bottom = min(x1, b[0]-ox), min(z1, b[1]-oz)
            if "cells_xz" in spur:
                # At narrow doors the second lane ends just outside the lot.
                ex, _, ez = spur["centerline"][1]
                if spur["axis"] == "z":
                    left = right = ex - ox
                else:
                    top = bottom = ez - oz
            for rect in ((x0, z0, left-1, z1), (right+1, z0, x1, z1),
                         (left, z0, right, top-1), (left, bottom+1, right, z1)):
                if rect[0] <= rect[2] and rect[1] <= rect[3]:
                    self.footprints.append(rect)

        if roads.get("surface_y", y-1) != y-1:
            raise ValueError("Road and world elevation disagree")
        self.diagonals = {}
        for segment in segments.values() if isinstance(segments, dict) else segments:
            if segment.get("axis") == "diag":
                self.diagonals[segment["segment_id"]] = segment
            if "bbox_xz" not in segment:  # Older segments use centerline and width.
                continue
            box = segment["bbox_xz"]
            (x0, z0), (x1, z1) = box["min"], box["max"]
            if (any(type(v) is not int for v in (x0, z0, x1, z1))
                    or not (ox <= x0 <= x1 < ox + self.width and oz <= z0 <= z1 < oz + self.length)):
                raise ValueError(f"{segment.get('segment_id')}: road outside world bounds")
        self.sites = verify_obstacles(roads)
        self.blocked = set()
        self.centers = set()
        for site in self.sites:
            footprint = {(x-ox, z-oz) for x, _, z in site["blocks"]}
            if not all(self._outdoors(point) for point in footprint):
                raise ValueError("Obstacle outside the world or inside a building")
            rows = {(x-ox, z-oz) for x, _, z in crossing_rows(site)}
            self.centers.update(rows)
            if gap_offsets(site):
                # The masonry includes buried end walls and flush decorative banks.
                # Only the open rows are unsafe to stand on.
                across_x = site["axis"] == "z"
                footprint = {(x+s, z) if across_x else (x, z+s)
                             for x, z in rows for s in (-1, 0, 1)}
            self.blocked.update(footprint)

    def feet_at(self, x, z):
        """Height under the player's feet at an integer world coordinate.

        The game places the body on the corner of four cells. A foot touching
        the higher half of a ramp rests there even when travelling downhill.
        """
        base = self.origin[1]
        if not self.pavement:
            return base
        value = self.pavement.get((x, z))
        if value is None:
            raise ValueError(f"no grade recorded at {(x, z)}")
        value = max(value, self.pavement.get((x-1, z), 0),
                    self.pavement.get((x, z-1), 0), self.pavement.get((x-1, z-1), 0))
        return base + (value/2 if value % 2 else value//2)

    def in_bounds(self, point):
        x, z = point
        return 0 <= x < self.width and 0 <= z < self.length

    def _outdoors(self, point):
        if not self.in_bounds(point):
            return False
        x, z = point
        cell = floor(x / CELL_SIZE), floor(z / CELL_SIZE)
        for a, c, b, d in self.footprints.grid.get(cell, ()):
            if a <= x <= b and c <= z <= d:
                return False
        return True

    @cached_property
    def reference_graph(self):
        """Rebuild physical edges once per verified map, independent of route labels."""
        from .world_context import WorldContext
        return WorldContext(self.manifest, geometry=self).graph()

    def is_clear(self, point):
        """An anchor, approach or bypass must have real space to stand."""
        return point not in self.blocked and self._outdoors(point)

    def allows_step(self, point):
        """Only recorded centerline cells may serve as virtual steps."""
        return point in self.centers or self.is_clear(point)
