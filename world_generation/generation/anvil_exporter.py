"""Minecraft Java 1.16.5 Anvil writer and on-disk region decoder."""

import gzip
import io
import struct
import zlib
from collections import defaultdict

import numpy as np
from nbtlib import Byte, Compound, File, Float, Int, IntArray, List, Long, LongArray, String

from obstacles import gap_offsets
from utils.nbt import NBTBuffer
from .block_registry import blocks_motion
from .ground import GRASS
from .rotator import FORBIDDEN, format_block_state, parse_block_state

SECTOR = 4096
DATA_VERSION = 2586


def pack_values(values, bits):
    values = np.asarray(values, dtype=np.uint64).ravel()
    stride = 64 // bits
    padded = np.zeros(((values.size + stride - 1) // stride) * stride, dtype=np.uint64)
    padded[:values.size] = values
    shifts = np.arange(stride, dtype=np.uint64) * bits
    words = np.bitwise_or.reduce(padded.reshape(-1, stride) << shifts, axis=1)
    return LongArray(words.view(np.int64))


def unpack_values(words, count, bits):
    stride = 64 // bits
    if len(words) != (count + stride - 1) // stride:
        raise ValueError("invalid packed long array length")
    unsigned = np.asarray(words, dtype=np.int64).view(np.uint64)
    shifts = np.arange(stride, dtype=np.uint64) * bits
    return ((unsigned[:, None] >> shifts) & ((1 << bits) - 1)).ravel()[:count]


def _bytes(root):
    stream = io.BytesIO()
    File(root).write(stream)
    return stream.getvalue()


def write_level(path, spec, spawn, ground=GRASS, *, obstacles=()):
    surface = ground.split("[", 1)[0].split(":", 1)[1]
    layers = List[Compound]([Compound(block=String("minecraft:" + name), height=Int(height))
                             for name, height in (("bedrock", 1), ("dirt", spec.surface_y-1), (surface, 1))])
    settings = Compound(biome=String("minecraft:plains"), layers=layers, lakes=Byte(0), features=Byte(0),
                        structures=Compound(structures=Compound()))
    overworld = Compound(type=String("minecraft:overworld"),
                         generator=Compound(type=String("minecraft:flat"), settings=settings))
    rules = Compound({k: String("false") for k in ("doDaylightCycle", "doWeatherCycle", "doMobSpawning",
                                                    "doFireTick", "mobGriefing", "doPatrolSpawning",
                                                    "doTraderSpawning")})
    rules["randomTickSpeed"] = String("0")
    # The jump and mixed pools may draw only solid obstacles.
    if any(gap_offsets(ob) for ob in obstacles):
        rules["fallDamage"] = String("false")
        rules["fireDamage"] = String("false")
    data = Compound(
        DataVersion=Int(DATA_VERSION), version=Int(19133), LevelName=String(f"mc_template_{spec.seed}"),
        Version=Compound(Id=Int(DATA_VERSION), Name=String("1.16.5"), Snapshot=Byte(0)),
        initialized=Byte(1), SpawnX=Int(spawn[0]), SpawnY=Int(spawn[1]), SpawnZ=Int(spawn[2]),
        SpawnAngle=Float(0), GameType=Int(1), Difficulty=Int(0), DifficultyLocked=Byte(0),
        hardcore=Byte(0), allowCommands=Byte(1), Time=Long(6000), DayTime=Long(6000),
        clearWeatherTime=Int(1000000), rainTime=Int(0), raining=Byte(0), thunderTime=Int(0),
        thundering=Byte(0), GameRules=rules, WorldGenSettings=Compound(
            seed=Long(spec.seed), generate_features=Byte(0), bonus_chest=Byte(0),
            dimensions=Compound({"minecraft:overworld": overworld})))
    path.write_bytes(gzip.compress(_bytes({"Data": data}), mtime=0))


def _palette_tag(state):
    name, props = parse_block_state(state)
    tag = Compound(Name=String(name))
    if props:
        tag["Properties"] = Compound({k: String(v) for k, v in props.items()})
    return tag


def _heightmap(mask):
    # Input is XYZ, serialized columns run along X first.
    heights = mask.shape[1] - mask[:, ::-1, :].argmax(axis=1)
    return pack_values(np.where(mask.any(axis=1), heights, 0).T, 9)


def _chunk(grid, cx, cz, tags, motion, entities):
    sections = List[Compound]()
    for y in range(0, grid.shape[1], 16):
        section = grid[:, y:y+16, :]
        if not section.any():
            continue
        palette, inverse = np.unique(section.transpose(1, 2, 0).ravel(), return_inverse=True)
        if len(palette) > 256:
            raise ValueError(f"section palette exceeds 256 at {(cx, y // 16, cz)}")
        sections.append(Compound(Y=Byte(y // 16), Palette=List[Compound]([tags[i] for i in palette]),
                                 BlockStates=pack_values(inverse, max(4, (len(palette)-1).bit_length()))))
    level = Compound(xPos=Int(cx), zPos=Int(cz), Status=String("full"), LastUpdate=Long(0),
                     InhabitedTime=Long(0), isLightOn=Byte(0), Biomes=IntArray(np.ones(1024, dtype=np.int32)),
                     Sections=sections, Entities=List[Compound](), TileEntities=List[Compound](entities),
                     TileTicks=List[Compound](), LiquidTicks=List[Compound](),
                     Structures=Compound(Starts=Compound(), References=Compound()),
                     Heightmaps=Compound(WORLD_SURFACE=_heightmap(grid != 0), MOTION_BLOCKING=_heightmap(motion[grid])))
    return zlib.compress(_bytes(dict(DataVersion=Int(DATA_VERSION), Level=level)))


def write_world(world, canvas, spec, spawn, *, obstacles=()):
    region = world / "region"
    region.mkdir(parents=True)
    write_level(world / "level.dat", spec, spawn, canvas.ground, obstacles=obstacles)
    tags = [_palette_tag(state) for state in canvas.palette]
    motion = np.array([blocks_motion(*parse_block_state(state)) for state in canvas.palette])
    entities = defaultdict(list)
    for (x, _, z), tag in sorted(canvas.entities.items()):
        entities[x // 16, z // 16].append(tag)
    groups = defaultdict(list)
    for x in range(0, canvas.grid.shape[0], 16):
        for z in range(0, canvas.grid.shape[2], 16):
            cx, cz = (canvas.origin[0]+x)//16, (canvas.origin[2]+z)//16
            groups[cx >> 5, cz >> 5].append((cx, cz, x, z))
    for (rx, rz), chunks in sorted(groups.items()):
        with (region / f"r.{rx}.{rz}.mca").open("wb") as stream:
            locations = bytearray(SECTOR)
            stream.write(bytes(SECTOR * 2))
            for cx, cz, x, z in chunks:
                data = _chunk(canvas.grid[x:x+16, :, z:z+16], cx, cz, tags, motion, entities[cx, cz])
                length = len(data) + 5
                sectors = (length + SECTOR - 1) // SECTOR
                location = (stream.tell() // SECTOR << 8) | sectors
                struct.pack_into(">I", locations, ((cx & 31) + 32 * (cz & 31)) * 4, location)
                stream.write(struct.pack(">IB", len(data) + 1, 2))
                stream.write(data)
                stream.write(bytes(sectors * SECTOR - length))
            stream.seek(0)
            stream.write(locations)


def decode_region_blocks(path, palette_ids, height):
    """Yield ((cx, cz), XYZ grid) using the caller's canonical state IDs."""
    _, rx, rz = path.stem.split(".")
    data = path.read_bytes()
    if len(data) < 2 * SECTOR or len(data) % SECTOR:
        raise ValueError(f"{path.name}: invalid region length")
    occupied = {0, 1}
    for idx, (location,) in enumerate(struct.iter_unpack(">I", data[:SECTOR])):
        if not location:
            continue
        offset, sectors = location >> 8, location & 255
        span = range(offset, offset + sectors)
        if not sectors or (offset + sectors)*SECTOR > len(data) or occupied.intersection(span):
            raise ValueError(f"{path.name}: invalid sector allocation at slot {idx}")
        occupied.update(span)
        start = offset * SECTOR
        length, mode = struct.unpack_from(">IB", data, start)
        if mode != 2 or not 1 < length <= sectors * SECTOR - 4:
            raise ValueError(f"{path.name}: invalid chunk payload at slot {idx}")
        payload = NBTBuffer(zlib.decompress(data[start+5:start+4+length]))
        root = File.parse(payload)
        if payload.read() or root["DataVersion"] != DATA_VERSION:
            raise ValueError(f"{path.name}: invalid chunk NBT/version")
        level = root["Level"]
        cx, cz = int(rx)*32 + idx%32, int(rz)*32 + idx//32
        if level["xPos"] != cx or level["zPos"] != cz or level["Status"] != "full":
            raise ValueError(f"invalid chunk coordinates/status at {(cx, cz)}")
        grid = np.zeros((16, height, 16), dtype=np.uint16)
        seen = set()
        for section in level["Sections"]:
            y = int(section["Y"]) * 16
            if y in seen or not 0 <= y < height:
                raise ValueError(f"invalid section at {(cx, y, cz)}")
            seen.add(y)
            states = [format_block_state(p["Name"], p.get("Properties", {})) for p in section["Palette"]]
            if not 1 <= len(states) <= 256 or any(s not in palette_ids for s in states):
                raise ValueError(f"unknown block state or invalid palette at {(cx, y, cz)}")
            indices = unpack_values(section["BlockStates"], 4096, max(4, (len(states)-1).bit_length()))
            if indices.max() >= len(states):
                raise ValueError(f"invalid palette index at {(cx, y, cz)}")
            mapped = np.asarray([palette_ids[s] for s in states], dtype=np.uint16)[indices]
            grid[:, y:y+16, :] = mapped.reshape(16, 16, 16).transpose(2, 0, 1)
        for te in level["TileEntities"]:
            if (te["x"] // 16 != cx or te["z"] // 16 != cz or not 0 <= te["y"] < height
                    or str(te["id"]) in FORBIDDEN or "LootTable" in te or "LootTableSeed" in te):
                raise ValueError(f"invalid TileEntity in chunk {(cx, cz)}")
        yield (cx, cz), grid
