"""读取 Minecraft 原生结构 NBT。"""

import gzip
from io import BytesIO
from numbers import Integral
from typing import BinaryIO
from zlib import error as ZlibError

import nbtlib


class NBTBuffer(BytesIO):
    # nbtlib 会把读不满的数值解释为 0，包括表示 Compound 结束的标签。
    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0:
            return super().read()
        data = super().read(size)
        if len(data) != size:
            raise ValueError(f"NBT 数据长度无效或不完整，字节位置 {self.tell()}")
        return data


def read_root(stream: BinaryIO) -> nbtlib.File:
    try:
        raw = gzip.decompress(stream.read())
        payload = NBTBuffer(raw)
        root = nbtlib.File.parse(payload)
        if payload.tell() != len(raw):
            raise ValueError("NBT 根标签之后存在多余字节")
        return root
    except (ValueError, OSError, EOFError, KeyError, TypeError, ZlibError, RecursionError) as exc:
        raise ValueError(f"无法解码 gzip/NBT: {exc}") from exc


def _integer(value) -> bool:
    return isinstance(value, Integral) and not isinstance(value, bool)


def _xyz(value, field: str) -> tuple[int, int, int]:
    if (not isinstance(value, (nbtlib.List, nbtlib.IntArray)) or len(value) != 3
            or not all(_integer(axis) for axis in value)):
        raise ValueError(f"{field}: 需要三个整数 [x, y, z]")
    x, y, z = value
    return int(x), int(y), int(z)


def structure_size(root: nbtlib.File) -> tuple[int, int, int]:
    size = _xyz(root.get("size"), "size")
    if min(size) <= 0:
        raise ValueError("size: 每个维度都必须为正整数")
    return size


def _palette_states(value, field: str) -> list:
    if not isinstance(value, nbtlib.List):
        raise ValueError(f"{field}: 需要调色板列表")
    for index, tag in enumerate(value):
        if not isinstance(tag, nbtlib.Compound):
            raise ValueError(f"{field}[{index}]: 需要方块状态 Compound")
        name = tag.get("Name")
        if not isinstance(name, nbtlib.String) or not name:
            raise ValueError(f"{field}[{index}].Name: 需要非空的方块 ID 字符串")
        props = tag.get("Properties")
        if props is not None and not isinstance(props, nbtlib.Compound):
            raise ValueError(f"{field}[{index}].Properties: 需要 Compound")
    return value


def structure_palettes(root: nbtlib.File) -> list:
    if ("palette" in root) == ("palettes" in root):
        raise ValueError("palette/palettes: 必须且只能提供其中一个字段")
    if "palette" in root:
        return [_palette_states(root["palette"], "palette")]
    variants = root["palettes"]
    if not isinstance(variants, nbtlib.List) or not variants:
        raise ValueError("palettes: 需要非空的调色板列表")
    return [_palette_states(value, f"palettes[{i}]") for i, value in enumerate(variants)]


def final_grid(root, size, palettes) -> dict:
    blocks = root.get("blocks")
    if not isinstance(blocks, nbtlib.List):
        raise ValueError("blocks: 需要方块列表")
    shortest = min(range(len(palettes)), key=lambda i: len(palettes[i]))
    limit = len(palettes[shortest])
    grid = {}
    for i, block in enumerate(blocks):
        if not isinstance(block, nbtlib.Compound):
            raise ValueError(f"blocks[{i}]: 需要方块 Compound")
        pos = _xyz(block.get("pos"), f"blocks[{i}].pos")
        if any(axis < 0 or axis >= bound for axis, bound in zip(pos, size)):
            raise ValueError(f"blocks[{i}].pos: 坐标 {pos} 超出尺寸 {size}")
        state = block.get("state")
        if not _integer(state) or not 0 <= state < limit:
            raise ValueError(f"blocks[{i}].state: 期望整数索引，得到 {state!r}，"
                             f"调色板 {shortest} 含 {limit} 个状态")
        grid[pos] = i
    return grid
