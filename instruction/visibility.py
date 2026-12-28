"""Geometric visibility estimates, not a guarantee of visual recognition.

The capture backend teleports to path_world XYZ (no half-block offset).
Minecraft pitch is positive down, yaw zero looks toward +Z, and the FOV
is vertical. Standing eye height and voxel-shaped occluders approximate
the replay. Thin objects, jump motion and camera bobbing can differ in RGB.
"""

from collections import OrderedDict
from math import atan2, cos, degrees, floor, hypot, inf, isfinite, radians, sin, tan

import numpy as np

from world_generation.clearance import blocked_approaches
from .config import VISIBILITY_DEFAULTS
from .events import build_scene_context
from .paired import PAIRED_TEMPLATES, paired_parts


# Per planning batch. Never retain grids or observations in a process-wide cache.
_RATIO_CACHE_LIMIT = 8192


def _clear(grid, eye, target):
    """Traverse every intervening voxel, stopping before the target block."""
    cell = list(map(floor, eye))
    goal = list(map(floor, target))
    delta = [b - a for a, b in zip(eye, target)]
    step = [1 if d > 0 else -1 for d in delta]
    stride = [abs(1 / d) if d else inf for d in delta]
    crossing = [(c + (d > 0) - x) / d if d else inf
                for c, d, x in zip(cell, delta, eye)]
    # Both endpoints are inside this convex grid. Step along all tied axes
    # together at edges to avoid counting voxels touched only at a corner.
    while cell != goal:
        t = min(crossing)
        if t > 0 and grid[tuple(cell)]:
            return False
        for axis in range(3):
            if crossing[axis] <= t + 1e-12:
                cell[axis] += step[axis]
                crossing[axis] += stride[axis]
    return True


def _facades(grid, lo, hi):
    """Sample the first occupied blocks seen from each cardinal direction."""
    block = grid[tuple(slice(a, b) for a, b in zip(lo, hi))]
    for axis in (0, 2):
        for high in (False, True):
            view = np.flip(block, axis) if high else block
            rows, cols = np.nonzero(view.any(axis=axis))
            if not len(rows):
                continue
            # A fixed stride through flattened indices can repeatedly select the
            # same height. Choose an occupied sample near each tile's center.
            if len(rows) <= 12:
                indices = np.arange(len(rows))
            else:
                height, width = (rows, cols) if axis == 0 else (cols, rows)
                yy = 3 * (height + 0.5) / view.shape[1]
                xx = 4 * (width + 0.5) / view.shape[2 if axis == 0 else 0]
                tiles = yy.astype(int) * 4 + xx.astype(int)
                distance = (yy % 1 - 0.5) ** 2 + (xx % 1 - 0.5) ** 2
                order = np.lexsort((distance, tiles))
                indices = order[np.r_[True, np.diff(tiles[order]) != 0]]
            a, b = rows[indices], cols[indices]
            depth = view.argmax(axis=axis)[a, b]
            if high:
                depth = view.shape[axis] - 1 - depth
            points = np.column_stack((depth, a, b) if axis == 0 else (a, b, depth))
            points = points + lo + 0.5
            points[:, axis] += 0.499 if high else -0.499
            yield axis, high, points.tolist()


class VisibilityIndex:
    """Reuse voxel geometry and physical facade samples across a route batch."""

    def __init__(self, manifest, voxels_path, *, landmark_max_distance=24,
                 visibility_lookahead=16, visibility_sample_step=1, min_visible_ratio=0.25,
                 min_visible_distance=3, width=640, height=360, pitch=0.0,
                 vertical_fov=VISIBILITY_DEFAULTS["vertical_fov"], scene=None, cache_ratios=False,
                 feature_version=1):
        # Old recordings have no feature_version. Keep their measurements reproducible.
        if type(feature_version) is not int or feature_version not in (1, 2):
            raise ValueError("unsupported feature_version")
        if (not all(isfinite(x) and x > 0 for x in (landmark_max_distance, visibility_lookahead,
                                                     min_visible_distance, width, height))
                or type(visibility_sample_step) is not int or visibility_sample_step < 1
                or not 0 < min_visible_ratio <= 1 or not -90 <= pitch <= 90
                or not 0 < vertical_fov < 180):
            raise ValueError("invalid landmark visibility parameters")
        self.max_distance = landmark_max_distance
        self.lookahead = visibility_lookahead
        self.step = visibility_sample_step
        self.min_ratio = min_visible_ratio
        self.min_distance = min_visible_distance
        self.pitch = pitch
        self._ratios = OrderedDict() if cache_ratios else None
        self.width, self.height = int(width), int(height)
        self.tan_v = tan(radians(vertical_fov) / 2)
        self.tan_h = self.tan_v * width / height
        world = manifest.get("world", {})
        bounds = world.get("bounds", {})
        with np.load(voxels_path, allow_pickle=False) as data:
            grid, origin = data["grid"], data["origin"]
            names = data["block_names"].tolist()
            surface = int(data["surface_y"])
            if (grid.ndim != 3 or origin.shape != (3,) or grid.dtype.kind != "u"
                    or grid.max() >= len(names) or bounds.get("min", origin.tolist()) != origin.tolist()
                    or tuple(bounds.get("size", grid.shape)) != grid.shape
                    or world.get("surface_y", surface) != surface):
                raise ValueError("voxel grid does not match manifest")
            self.blocked_approaches = blocked_approaches(manifest, grid, origin, names)
            transparent = {"air", "cave_air", "void_air", "glass", "glass_pane",
                           "grass", "tall_grass", "fern", "water"}
            opaque = [name.split(":")[-1] not in transparent for name in names]
            self.grid = np.asarray(opaque, dtype=bool)[grid]
            self.origin = origin.tolist()
        self.buildings = {}
        self.required_features = {}
        self.paired = {}
        if scene is None:
            scene = build_scene_context(manifest)
        for key, building in scene.buildings.items():
            box = building.get("bbox")
            if not box:
                continue
            lo = np.asarray(box["min"], dtype=int) - origin
            hi = np.asarray(box["max"], dtype=int) + 1 - origin
            floor = surface + 1
            if "terrain" in manifest.get("spec", {}) or "bridge_mode" in manifest.get("spec", {}):
                floor = building["origin"][1] + building["placement_ground_y"]
            lo[1] = max(lo[1], floor - origin[1])  # Never credit the ground.
            if np.any(lo < 0) or np.any(hi > grid.shape) or np.any(lo >= hi):
                continue
            self.buildings[key] = lo, hi, list(_facades(self.grid, lo, hi))
            template = building.get("template_id")
            if feature_version == 2 and template in PAIRED_TEMPLATES:
                self.paired[key] = paired_parts(template, grid, self.grid, names, lo, hi, _facades)
            # In this template only the four clock-hand blocks use gray concrete.
            # Locate them in the placed grid so all rotations share the same check.
            feature = building.get("visual", {}).get("required_marker")
            if ("visual" not in building
                    and building.get("template_id") == "mcvln:transport/train_station/plains_central_clock_train_station"
                    and "clock" in building["building_ref"].casefold()):
                feature = dict(block="minecraft:gray_concrete", count=4)  # archived maps
            if feature:
                region = grid[tuple(slice(a, b) for a, b in zip(lo, hi))]
                marker = names.index(feature["block"]) if feature["block"] in names else -1
                points = np.argwhere(region == marker) + lo
                self.required_features[key] = (points + 0.5).tolist() if len(points) == feature["count"] else []

    def visible_ratio(self, building_id, position, yaw, pitch=None):
        """Fraction of camera-facing samples in range, in frame and unobstructed."""
        cache = self._ratios
        if cache is None:
            return self.measure(building_id, position, yaw, pitch)[0]
        # This index owns one fixed grid and camera. Cache only the scalar, never
        # a mutable pixel box or a route-dependent interval of continuous views.
        key = (building_id, tuple(position), yaw, self.pitch if pitch is None else pitch)
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        ratio = self.measure(*key)[0]
        cache[key] = ratio
        if len(cache) > _RATIO_CACHE_LIMIT:
            cache.popitem(last=False)
        return ratio

    def measure(self, building_id, position, yaw, pitch=None, *, rays=None):
        """Return the visible fraction and half-open pixel bounds of those samples.

        The box covers projected evidence, not the estimated whole building.
        No visible points means no box. Image coordinates start at top left.
        Optional ray counts cover only sampled points in range and in frame.
        """
        if building_id not in self.buildings:
            return 0.0, None
        eye = [v - offset for v, offset in zip(position, self.origin)]
        eye[1] += 1.62
        if not all(0 <= v < limit for v, limit in zip(eye, self.grid.shape)):
            return 0.0, None
        lo, hi, faces = self.buildings[building_id]
        yaw = radians(yaw)
        pitch = radians(self.pitch if pitch is None else pitch)
        sy, cy, sp, cp = sin(yaw), cos(yaw), sin(pitch), cos(pitch)
        def project(x, y, z):
            dx, dy, dz = x - eye[0], y - eye[1], z - eye[2]
            if hypot(dx, dy, dz) > self.max_distance:
                return None
            ahead = dz * cy - dx * sy
            depth = ahead * cp - dy * sp
            # At yaw 0, +X is left. Minecraft pitch increases downwards.
            left = dx * cy + dz * sy
            up = dy * cp + ahead * sp
            if depth <= 0 or abs(left) > depth * self.tan_h or abs(up) > depth * self.tan_v:
                return None
            clear = _clear(self.grid, eye, (x, y, z))
            if rays is not None:
                label = "clear" if clear else "blocked"
                rays[label] = rays.get(label, 0) + 1
            if not clear:
                return None
            u = floor((1 - left / (depth * self.tan_h)) * self.width / 2)
            v = floor((1 - up / (depth * self.tan_v)) * self.height / 2)
            return max(0, min(u, self.width - 1)), max(0, min(v, self.height - 1))

        required = self.required_features.get(building_id)
        if required is not None and (not required or any(project(*p) is None for p in required)):
            return 0.0, None
        ratio, box = self._project_faces(eye, project, lo, hi, faces)
        if ratio and building_id in self.paired:
            # Both components must be visible in the same observation. Never
            # combine the near tower from one frame with the far tower later.
            parts = self.paired[building_id]
            if len(parts) != 2:
                return 0.0, None
            for part in parts:
                fraction, _ = self._project_faces(eye, project, *part)
                ratio = min(ratio, fraction)
                if not ratio:
                    return 0.0, None
        return ratio, box

    def _project_faces(self, eye, project, lo, hi, faces):
        total = visible = 0
        x0, y0, x1, y1 = self.width, self.height, 0, 0
        for axis, high, points in faces:
            if axis is not None and not (eye[axis] >= hi[axis] if high else eye[axis] <= lo[axis]):
                continue
            total += len(points)
            for point in points:
                pixel = project(*point)
                if pixel is not None:
                    visible += 1
                    u, v = pixel
                    x0, y0 = min(x0, u), min(y0, v)
                    x1, y1 = max(x1, u + 1), max(y1, v + 1)
        if not visible:
            return 0.0, None
        return visible / total, [x0, y0, x1, y1]

    def visible_span(self, building_id, path_world, start, end):
        """Latest continuous [first, last] strictly before end, in path indices.

        Lookahead and required exposure are horizontal path distances, not
        sample counts. Each sample faces the next step. Never borrow a view
        from the departure at the decision itself or bridge a missing stretch.
        """
        if not 0 <= start <= end < len(path_world):
            raise ValueError("visibility interval outside path")
        first = last = None
        distance = 0.0
        previous = None
        for i in range(end - 1, start - 1, -1):
            x, _, z = path_world[i]
            nx, _, nz = path_world[i + 1]
            dx, dz = nx - x, nz - z
            length = hypot(dx, dz)
            distance += length
            if distance > self.lookahead:
                break
            if not length:
                continue
            if previous is not None and distance - previous < self.step and i != start:
                continue
            # Contiguous diagonal neighbors are sqrt(2) blocks apart. Exposure
            # uses actual distance, while a missing grid interval breaks the span.
            gap = previous is not None and max(abs(dx), abs(dz)) > self.step
            previous = distance
            yaw = degrees(atan2(-dx, dz))
            seen = self.visible_ratio(building_id, path_world[i], yaw) >= self.min_ratio
            if not seen or gap:
                if first is not None and first_distance - last_distance >= self.min_distance:
                    return [first, last]
                first = last = None
            if seen:
                if last is None:
                    last, last_distance = i, distance
                first, first_distance = i, distance
        if first is not None and first_distance - last_distance >= self.min_distance:
            return [first, last]
        return None
