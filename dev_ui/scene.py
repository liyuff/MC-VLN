"""Build a compact, self-contained surface mesh from an MC-VLN XYZ world."""
from io import BytesIO
from pathlib import Path
from threading import Lock
from zipfile import BadZipFile, ZipFile
import struct

from . import batches, replay


# These map colors are independent of the Minecraft resource pack.
_DYES = {
    "light_blue": "65bce4", "light_gray": "b7b9ba", "white": "f6f3e8",
    "orange": "ee8837", "magenta": "bf5fb7", "yellow": "f8c441", "lime": "96c44a",
    "pink": "eb96a9", "gray": "555965", "cyan": "298fa2", "purple": "8553b5",
    "blue": "4859ae", "brown": "875436", "green": "587c36", "red": "b74437",
    "black": "31333f",
}
_WOOD = {
    "dark_oak": "6d4a32", "acacia": "c9794b", "oak": "c59b63", "spruce": "906641",
    "birch": "ebd6a2", "jungle": "be8968", "crimson": "91435e", "warped": "3d9281",
}
_FLOWERS = {
    "cornflower": "7082ee", "poppy": "f4473b", "azure_bluet": "fffaed", "allium": "e082ef",
    "blue_orchid": "57cff7", "oxeye_daisy": "fffcd6", "dandelion": "ffd03e",
    "tall_grass": "7bb548", "grass": "7cb84e", "fern": "4e9b50", "wheat": "e5c464",
    "sunflower": "ffb527", "lilac": "d186cb", "rose_bush": "c83b3e",
}


def _material(state):
    """Return sRGB color, fragment pattern and simplified block shape."""
    name = state.split("[", 1)[0].split(":")[-1]
    shape = 0
    if name.endswith("_slab") and "type=double" not in state:
        shape = 2 if "type=top" in state else 1
    elif name.endswith("_stairs"):
        shape = 2 if "half=top" in state else 1
    elif name.endswith(("_fence", "_wall")) or name in {"chain", "iron_bars"}:
        shape = 3
    elif name.endswith("_door"):
        shape = 4 if "facing=north" in state or "facing=south" in state else 5
    elif name in {"snow", "lily_pad"} or name.endswith("_carpet"):
        shape = 6
    dye = next((v for k, v in _DYES.items() if name.startswith(k + "_")), None)
    if name in _FLOWERS:
        return _FLOWERS[name], 8, 7
    if name == "grass_block":
        return "88be53", 1, shape
    if name.endswith("_leaves") or name in {"cactus", "bamboo", "lily_pad", "vine"}:
        return "4d9b47" if "spruce" not in name else "3d845f", 2, shape
    if "glass" in name or "ice" in name:
        return dye or "a3dfea", 5, shape
    if name in {"water", "bubble_column"}:
        return "4caaea", 6, shape
    if name in {"lava", "magma_block"}:
        return "ff7d21", 6, shape
    if any(v in name for v in ("torch", "lantern", "glowstone", "campfire")):
        return "ffe599", 7, 3 if "torch" in name else shape
    if dye and any(v in name for v in ("concrete", "wool", "carpet", "terracotta", "bed")):
        return dye, 0, shape
    if "snow" in name or "quartz" in name:
        return "f2f5ef", 9, shape
    if "sand" in name or "end_stone" in name:
        return "f4dea5" if "red" not in name else "d0834a", 0, shape
    if "dirt" in name or name in {"farmland", "podzol", "soul_sand"}:
        return "996d4d", 0, shape
    if name in {"bricks", "brick_slab", "brick_stairs", "brick_wall"}:
        return "b86d57", 4, shape
    if "prismarine" in name:
        return "408078" if "dark" in name else "6ebdb0", 4, shape
    if "blackstone" in name or "obsidian" in name:
        return "4b4955", 4, shape
    if "moss" in name:
        return "849675", 4, shape
    if "brick" in name:
        return "999d9b", 4, shape
    if "gold" in name or name in {"hay_block", "bell"}:
        return "efbc43", 3, shape
    if "iron" in name or name == "smooth_stone":
        return "d1d1c8" if "iron" in name else "c4c2b8", 9, shape
    if "pumpkin" in name:
        return "ec8f37", 3, shape
    if name == "melon":
        return "99af36", 3, shape
    for wood, color in _WOOD.items():
        if wood in name:
            return color, 10 if "_log" in name or "_wood" in name else 3, shape
    if name in {"chest", "barrel", "bookshelf", "composter", "ladder"}:
        return "ac774b", 3, shape
    return "989da4", 0, shape


def build_scene(voxels: Path) -> bytes:
    """Write VX01 + face count + 12-byte little-endian instanced quads."""
    try:
        import numpy as np
    except ImportError as exc:
        raise ValueError("预览需要 NumPy，可继续使用路线图") from exc
    try:
        with ZipFile(voxels) as archive:
            if sum(f.file_size for f in archive.infolist()) > 128 * 1024**2:
                raise ValueError("地图过大，请使用路线图")
        with np.load(voxels, allow_pickle=False) as bundle:
            grid, origin, palette = bundle["grid"], bundle["origin"], bundle["palette"]
    except (BadZipFile, EOFError, KeyError) as exc:
        raise ValueError("体素文件不完整") from exc
    if (grid.dtype.kind not in "ui" or origin.dtype.kind not in "ui" or
            palette.ndim != 1 or not 0 < len(palette) <= 65536 or
            not 0 < grid.size <= 32_000_000 or grid.min() < 0 or grid.max() >= len(palette)):
        raise ValueError("地图体素或调色板无效")
    origin = origin.astype(np.int64)
    if grid.ndim != 3 or origin.shape != (3,) or palette[0] != "minecraft:air":
        raise ValueError("Expected an XYZ voxel world with air at palette index 0")
    if np.any(origin < -32768) or np.any(origin + grid.shape > 32768):
        raise ValueError("Voxel scene exceeds the signed 16-bit coordinate range")
    colors, kinds, shapes = zip(*(_material(str(name)) for name in palette))
    colors = np.array([list(bytes.fromhex(rgb)) for rgb in colors], dtype=np.float32)
    kinds = np.asarray(kinds, dtype=np.uint8)
    shapes = np.asarray(shapes, dtype=np.uint8)
    # Partial, transparent and cutout neighbors must not hide the face behind them.
    airy = (shapes != 0) | (kinds == 5)
    airy[0] = True
    open_cell = airy[grid]
    highest = grid.shape[1] - 1 - np.argmax(~open_cell[:, ::-1, :], axis=1)
    # A diagonal sun above the northwest. Each grid step rises two blocks.
    shade = highest.copy()
    for _ in range(16):
        shade[1:, 1:] = np.maximum(shade[1:, 1:], shade[:-1, :-1] - 2)
    visible = grid != 0
    count = 0
    with BytesIO() as stream:
        stream.write(struct.pack("<4sI", b"VX01", 0))
        for face in range(6):
            axis, direction = face // 2, 1 if face % 2 else -1
            neighbor = np.roll(open_cell, -direction, axis=axis)
            edge = [slice(None)] * 3
            edge[axis] = -1 if direction > 0 else 0
            # No underside or vertical walls at the crop boundary of the flat world.
            neighbor[tuple(edge)] = axis == 1 and direction == 1
            x, y, z = np.nonzero(visible & neighbor)
            if count + len(x) > 4_000_000:
                raise ValueError("场景较复杂，请使用路线图")
            indices = grid[x, y, z]
            xyz = np.stack((x, y, z), axis=1) + origin
            lit = np.where(shade[x, z] > y + 1, 0.80, 1.0)
            lit[kinds[indices] == 7] = 1.0
            data = np.empty((len(x), 12), dtype=np.uint8)
            data[:, :6] = xyz.astype("<i2").view(np.uint8)
            data[:, 6] = face
            data[:, 7] = kinds[indices]
            data[:, 8:11] = colors[indices] * lit[:, None]
            data[:, 11] = shapes[indices]
            stream.write(data.tobytes())
            count += len(x)
        stream.seek(4)
        stream.write(struct.pack("<I", count))

        if not count:
            raise ValueError("地图没有可见表面")
        return stream.getvalue()


class SceneCache:
    """Keep only the last world in RAM. No generated mesh is written into a map."""
    def __init__(self):
        self._lock = Lock()
        self._key = self._data = None

    def get(self, root: Path, batch_id: str) -> bytes:
        source = batches._lookup(root.resolve(), batch_id)
        if source.status == "incomplete":
            raise ValueError("生成未完成，请先检查生成报告")
        world = source.world
        with self._lock:
            key = world, replay._version(world, "voxels.npz")
            if key != self._key:
                blob = build_scene(replay._child(world, "voxels.npz"))
                if key[1] != replay._version(world, "voxels.npz"):
                    raise ValueError("地图已经更新，请重新加载")
                self._key, self._data = key, blob
            return self._data
