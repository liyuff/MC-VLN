"""Build the single XYZ voxel grid consumed by both disk exporters."""

import numpy as np

from obstacles import obstacle_blocks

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
            if segment["axis"] == "diag":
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
        # Leave the canvas road and grass in place under this template's
        # original 3 x 6 approach. Never filter by material across a building.
        paving = {}
        if "approach_inset" in building:
            for u in range(9, 12):
                for v in range(15, 21):
                    pos = rotate_pos((u, 0, v), building["size"], building["rotation"])
                    paving[pos] = "minecraft:stone_bricks" if (u, v) == (10, 20) else "minecraft:stone"
        if list(map(int, root["size"])) != (building["size"] if building["rotation"] % 180 == 0
                                            else building["size"][::-1]):
            raise ValueError(f"template size mismatch: {building['template_id']}")
        for (x, y, z), state, entity in rotated_blocks(root, building["palette_index"],
                                                       building["rotation"], safe_lava):
            if (x, y, z) in paving:
                if state != paving.pop((x, y, z)) or entity is not None:
                    raise ValueError("unexpected granary paving block")
                continue
            wx, wy, wz = pos = (x0 + x, y0 + y, z0 + z)
            self.grid[wx-self.origin[0], wy, wz-self.origin[2]] = self.index(state)
            if entity is None:
                self.entities.pop(pos, None)
            else:
                self.entities[pos] = world_entity(entity, pos)
        if paving:
            raise ValueError("missing granary paving blocks")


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
        for (x, y, z), state in obstacle_blocks(ob):
            if canvas.grid[x - ox, y, z - oz]:
                raise ValueError(f"{ob['obstacle_id']}: cannot overwrite an existing block")
            canvas.grid[x - ox, y, z - oz] = canvas.index(state)
    return canvas
