"""Build the single XYZ voxel grid consumed by both disk exporters."""

import numpy as np

from frontage import DOOR_PATHS, FRONTAGES, local_paving
from obstacles import gap_offsets, obstacle_blocks

from .geometry import layout_chunk_bounds, rotate_pos
from .rotator import read_template, rotated_blocks, world_entity
from .ground import GRASS, SOIL, decorate, environment_for


class VoxelCanvas:
    def __init__(self, spec, buildings, roads):
        first, last = layout_chunk_bounds(buildings, roads, spec.border_margin)
        ox, oz = (v * 16 for v in first)
        width, depth = ((hi - lo + 1) * 16 for lo, hi in zip(first, last))
        top = max(b["bbox"]["max"][1] for b in buildings)
        height = max(32, ((top + 16) // 16) * 16)
        if height > 256:
            raise ValueError("building exceeds Minecraft world height")
        self.origin = [ox, 0, oz]
        self.grid = np.zeros((width, height, depth), dtype=np.uint16)
        self.palette = []
        self._indices = {}
        self.entities = {}
        self.surface_y = y = spec.surface_y
        self.index("minecraft:air")
        self.grid[:, 0, :] = self.index("minecraft:bedrock")
        self.grid[:, 1:y, :] = self.index("minecraft:dirt")
        self.environment = environment_for(spec, buildings)
        self.ground = SOIL.get(self.environment, GRASS)
        self.natural_decor = None
        self.grid[:, y, :] = self.index(self.ground)
        road = self.index(spec.road_block)
        for segment in roads["segments"]:
            if "cells_xz" in segment:
                for x, z in segment["cells_xz"]:
                    self.grid[x-ox, y, z-oz] = road
                continue
            box = segment["bbox_xz"]
            x, z = box["min"]
            xx, zz = box["max"]
            self.grid[x-ox:xx-ox+1, y, z-oz:zz-oz+1] = road

    def index(self, state):
        if state not in self._indices:
            index = len(self.palette)
            if index > 65535:
                raise ValueError("voxel palette exceeds uint16")
            self._indices[state] = index
            self.palette.append(state)
        return self._indices[state]

    def paste(self, building, root, safe_lava):
        x0, y0, z0 = building["origin"]
        # Preserve the road or ground already on the canvas at reviewed positions.
        paving = {}
        if "approach_inset" in building:
            tid = building["template_id"]
            size = (DOOR_PATHS.get(tid) or FRONTAGES[tid]).size
            paving = {rotate_pos(pos, size, building["rotation"]): state
                      for pos, state in local_paving(tid)}
        if list(map(int, root["size"])) != (building["size"] if building["rotation"] % 180 == 0
                                            else building["size"][::-1]):
            raise ValueError(f"template size mismatch: {building['template_id']}")
        for (x, y, z), state, entity in rotated_blocks(root, building["palette_index"],
                                                       building["rotation"], safe_lava):
            if (x, y, z) in paving:
                if state != paving.pop((x, y, z)) or entity is not None:
                    raise ValueError(f"{tid}: unexpected entrance paving at {(x, y, z)}")
                continue
            wx, wy, wz = pos = (x0 + x, y0 + y, z0 + z)
            self.grid[wx-self.origin[0], wy, wz-self.origin[2]] = self.index(state)
            if entity is None:
                self.entities.pop(pos, None)
            else:
                self.entities[pos] = world_entity(entity, pos)
        if paving:
            raise ValueError(f"{tid}: missing entrance paving blocks")


def build_canvas(spec, buildings, roads, records):
    canvas = VoxelCanvas(spec, buildings, roads)
    paths = {r["template_id"]: r["structure_path"] for r in records}
    for b in buildings:
        root = read_template(spec.library / paths[b["template_id"]])
        canvas.paste(b, root, spec.safe_lava)
    # Keep decoration palette indices stable when obstacles are toggled.
    if canvas.environment != "legacy":
        decorate(canvas, spec, buildings, roads)
    ox, _, oz = canvas.origin
    for ob in roads.get("obstacles", []):
        gap = gap_offsets(ob)
        for (x, y, z), state in obstacle_blocks(ob):
            expected = "minecraft:air"
            if gap:
                # Only excavate untouched road, verge and dirt. Never cut through a building.
                side = z - ob["center"][2] if ob["axis"] == "x" else x - ob["center"][0]
                expected = "minecraft:dirt" if y < spec.surface_y else (
                    canvas.ground if abs(side) > 1 else spec.road_block)
            if canvas.palette[canvas.grid[x - ox, y, z - oz]] != expected:
                raise ValueError(f"{ob['obstacle_id']}: cannot overwrite an existing block")
            canvas.grid[x - ox, y, z - oz] = canvas.index(state)
    return canvas
