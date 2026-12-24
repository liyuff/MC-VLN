"""Minecraft Java 1.16.5 controller for seeded, world-fixed crossings.

The clock is global to each site. Only draw the mechanism near a player. Relative
orientation is always obtained from the road axis, including for reverse trips.
"""
import gzip
import io
import itertools
import json
import math
import re

import nbtlib as nb

from .dynamic_sites import RADIUS, fixture_commands

PACK = "mcvln_dynamic"
CLOCK = "mcvln_tick"
HITS = "mcvln_hits"


def _pos(site, across=0, height=0, along=0):
    """Positive along is increasing X or increasing Z, regardless of traversal."""
    x, y, z = site["center"]
    if site["axis"] == "x":
        return x + along, y + height, z + across
    return x + across, y + height, z + along


def _xyz(pos):
    return " ".join(f"{p:.4f}" if isinstance(p, float) else str(p) for p in pos)


def _volume(site, start, size):
    # Java dx/dy/dz include the initial block.
    x, y, z = _pos(site, *start)
    w, h, d = size
    if site["axis"] == "x":
        w, d = d, w
    return f"x={x:.4f},y={y:.4f},z={z:.4f},dx={w-1:.4f},dy={h-1:.4f},dz={d-1:.4f}"


def _pillar(site, fn):
    """Four heights. The cap occupies the actual road block when retracted."""
    base = "polished_basalt[axis=y]"
    shaft = "anvil[facing=" + ("north" if site["axis"] == "z" else "east") + "]"
    cap = "chiseled_stone_bricks"
    for h, layers in enumerate(((cap,), (base, cap), (base, base, cap), (base, base, shaft, cap))):
        lines = []
        for dy, mat in enumerate(layers + ("air",) * (3-h), start=-1):
            lo, hi = (_xyz(_pos(site, u, dy)) for u in (-1, 1))
            lines.append(f"fill {lo} {hi} minecraft:{mat}")
        fn(f"h{h}", lines)
    return (("0..3", 1), ("4..7", 2), ("8..51", 3), ("52..55", 2), ("56..59", 1))


def _gate(site, fn):
    """Three-block portcullis. The narrow gate has no overhead beam."""
    links = "east=true,west=true" if site["axis"] == "z" else "north=true,south=true"
    for blocked in range(4):
        clear = 3-blocked
        lo = _xyz(_pos(site, -1))
        hi = _xyz(_pos(site, 1, 2))
        lines = [f"fill {lo} {hi} minecraft:air"]
        if blocked:
            bars = _xyz(_pos(site, -1, clear))
            lines.append(f"fill {bars} {hi} minecraft:iron_bars[{links}]")
        lamp = "soul_torch" if not blocked else "redstone_torch[lit=true]"
        for u in (-2, 2):
            lines.append(f"setblock {_xyz(_pos(site, u, 3))} minecraft:{lamp}")
        fn(f"h{blocked}", lines)
    return (("0..55", 3), ("56..59", 2), ("60..63", 1),
            ("108..111", 1), ("112..115", 2), ("116..131", 3))


def _barrier(site, fn, setup):
    """Track the number of occupied layers, counting up for pillars, down for gates."""
    name = site["id"]
    prefix = f"{PACK}:{name}/"
    now, goal, delay = (f"#{name}_{k} {CLOCK}" for k in ("h", "target", "delay"))
    phase = f"#{name} {CLOCK}"
    occupied = "@a[" + _volume(site, (-1, 0, 0), (3, 4, 1)) + "]"
    phases = (_gate if site["kind"] == "rising_gate" else _pillar)(site, fn)
    heights = range(1 + max(h for _, h in phases))
    fn("paint", [f"execute if score {now} matches {h} run function {prefix}h{h}" for h in heights])
    setup.extend([f"scoreboard players operation {now} = {goal}",
                  f"execute if entity {occupied} run scoreboard players set {now} 0",
                  f"scoreboard players set {delay} 0", f"function {prefix}paint"])
    fn("raise", [f"scoreboard players add {now} 1", f"scoreboard players set {delay} 4",
                 f"function {prefix}paint"])
    fn("lower", [f"scoreboard players operation {now} = {goal}", f"scoreboard players set {delay} 0",
                 f"function {prefix}paint"])
    # A held crossing extends the safe interval. Resume one level at a time
    # without shifting the simulation clock of any obstacle.
    lines = [f"scoreboard players set {goal} 0"]
    for ticks, height in phases:
        lines.append(f"execute if score {phase} matches {ticks} run scoreboard players set {goal} {height}")
    return lines + [
        f"execute unless score #{name}_active {CLOCK} matches 1 run function {prefix}init",
        f"execute if score {delay} matches 1.. run scoreboard players remove {delay} 1",
        f"execute if score {now} > {goal} run function {prefix}lower",
        f"execute if score {now} < {goal} if score {delay} matches 0 unless entity {occupied} "
        f"run function {prefix}raise",
    ]


def _swing(tick, period):
    a = 2 * math.pi * tick / period
    theta = .78 * math.cos(a) + .003 * (math.cos(a) - math.cos(3*a))
    return math.sin(theta), math.cos(theta)


def _parts(site, tick):
    """Yield stable part names, head materials, and feet-relative pivot offsets."""
    period = site["period_ticks"]
    if site["kind"] == "minecart":
        yield "cart", None, (4.25 * math.cos(2 * math.pi * tick / period), .0625, 0.)
        return
    sine, cosine = _swing(tick, period)
    for i in range(6):
        r = .28 + i * .57
        # A slight depth offset separates adjacent coplanar faces near vertical.
        mat = "iron_block" if i % 2 else "polished_blackstone"
        yield f"rod{i}", mat, (r*sine, 5-r*cosine, -.04 if i % 2 else 0.)
    u, h = 3.93*sine, 5-3.93*cosine
    for n, (i, j, k) in enumerate(itertools.product((-1, 1), repeat=3)):
        mat = "gold_block" if j > 0 else "polished_blackstone_bricks"
        yield f"bob{n}", mat, (u+i*.3125, h+j*.3125, k*.3125)
    for i, d in enumerate((-1, 1)):
        yield f"cap{i}", "chiseled_polished_blackstone", (u, h, d*.405)


def _pose(site, tick, setup=None):
    """Teleport existing parts, without leaving dropped equipment or trails."""
    name = site["id"]
    lines = []
    for part, mat, (u, h, v) in _parts(site, tick):
        entity = "armor_stand" if mat else "chest_minecart"
        tag = f"dx_{name}_{part}"
        sel = f"@e[type=minecraft:{entity},tag={tag},limit=1]"
        pos = _xyz(_pos(site, u+.5, h-1.747 if mat else h, v+.5))
        if setup is not None:
            nbt = f'Tags:["{tag}"],NoGravity:1b,Invulnerable:1b,Silent:1b'
            if mat:
                nbt += ',Marker:1b,Invisible:1b,DisabledSlots:4144959,ArmorItems:[{},{},{},'
                nbt += '{id:"minecraft:' + mat + '",Count:1b}]'
                if mat == "iron_block":
                    nbt += ",Pose:{Head:[0f,3f,0f]}"
            setup.append(f"execute unless entity {sel} run summon minecraft:{entity} {pos} " + "{" + nbt + "}")
        lines.append(f"tp {sel} {pos} 0 0")
    if site["kind"] == "minecart":
        box = _volume(site, (u, h, 0), (1, 1, 1))
    else:
        # The last cap shares the pendulum head's lateral offset and height.
        box = _volume(site, (u-.125, h-.625, -.215), (1.25, 1.25, 1.43))
    lines.append(f"execute as @a[{box}] at @s run function {PACK}:{name}/contact")
    return lines


def _moving(site, fn, setup):
    name = site["id"]
    period = site["period_ticks"]
    prefix = f"{PACK}:{name}/"
    side = f"dx_{name}_positive"
    minus, plus = (_xyz(_pos(site, .5, 0, .5+d)) for d in (-3, 3))
    fn("contact", [f"scoreboard players add @s {HITS} 1",
                   "particle minecraft:crit ~ ~1 ~ 0.3 0.4 0.3 0.12 14",
                   "playsound minecraft:block.anvil.land player @s ~ ~ ~ 0.4 1.4",
                   f"execute if entity @s[tag={side}] run tp @s {plus}",
                   f"execute unless entity @s[tag={side}] run tp @s {minus}"])
    # Only change side when the player's full body has left the crossing.
    near = _volume(site, (-1, 0, -6), (3, 4, 5))
    far = _volume(site, (-1, 0, 2), (3, 4, 5))
    lines = [f"execute unless score #{name}_active {CLOCK} matches 1 run function {prefix}init",
             f"tag @a[{near}] remove {side}", f"tag @a[{far}] add {side}"]
    # cos(t) is symmetric about half a cycle. Share the return trip's poses.
    for tick in range(period//2 + 1):
        fn(f"pose/{tick}", _pose(site, tick, setup if tick == 0 else None))
    for tick in range(period):
        lines.append(f"execute if score #{name} {CLOCK} matches {tick} "
                     f"run function {prefix}pose/{min(tick, period-tick)}")
    return lines


def _controller(site, write):
    name = site["id"]
    kind = site["kind"]
    pillar = kind == "rising_pillar"
    gate = kind == "rising_gate"
    period = site["period_ticks"]
    if (not re.fullmatch(r"dynamic_[0-9]+", name) or site["axis"] not in ("x", "z")
            or kind not in ("rising_pillar", "rising_gate", "pendulum", "minecart")
            or period != (100 if pillar else 132) or not 0 <= site["initial_phase"] < period):
        raise ValueError(f"invalid dynamic crossing: {name}")
    prefix = f"{PACK}:{name}/"

    def fn(path, commands):
        write(f"{name}/{path}", commands)

    setup = list(fixture_commands(site))
    draw = (_barrier if pillar or gate else _moving)(site, fn, setup)
    active = f"#{name}_active {CLOCK}"
    phase = f"#{name} {CLOCK}"
    fn("init", setup + [f"scoreboard players set {active} 1"])
    fn("draw", draw)
    anchor = _xyz(_pos(site, .5, 0, .5))
    scope = f"execute in minecraft:overworld positioned {anchor}"
    # Check all corners, including the outer buffers. Bedrock stays stable
    # regardless of road surface or phase.
    radius = RADIUS[kind]
    ends = (0,) if pillar or gate else (-1, 1)
    loaded = " ".join(f"if block {_xyz(_pos(site, u, -site['center'][1], v))} minecraft:bedrock"
                      for u in (-radius, radius) for v in ends)
    render = f"{scope} if entity @a[distance=..32] {loaded} run function {prefix}draw"
    start_open, start_closed = (60, 8) if pillar else (64, 0) if gate else (0, period // 4)
    for action, tick in (("reset", site["initial_phase"]), ("open", start_open), ("closed", start_closed)):
        fn(action, [f"scoreboard players set {phase} {tick}",
                    f"scoreboard players set {active} 0", render])
    return [f"scoreboard players add {phase} 1",
            f"execute if score {phase} matches {period}.. run scoreboard players set {phase} 0",
            f"{scope} unless entity @a[distance=..32] run scoreboard players set {active} 0", render]


def _files(obstacles):
    files = {}
    if len({s["id"] for s in obstacles}) != len(obstacles):
        raise ValueError("duplicate dynamic obstacle id")

    def save(path, value):
        data = value if isinstance(value, str) else json.dumps(value, indent=2)
        files[path] = (data + "\n").encode("utf-8")

    def write(path, commands):
        save(f"data/{PACK}/functions/{path}.mcfunction", "\n".join(commands))

    save("pack.mcmeta", {"pack": {"pack_format": 6, "description": "MC-VLN dynamic crossings"}})
    for hook in ("load", "tick"):
        save(f"data/minecraft/tags/functions/{hook}.json", {"values": [f"{PACK}:{hook}"]})
    write("load", [f"scoreboard objectives add {name} dummy" for name in (CLOCK, HITS)] +
          [f"function {PACK}:reset"])
    write("reset", [f"scoreboard players set @a {HITS} 0"] +
          [f"function {PACK}:{site['id']}/reset" for site in obstacles])
    write("tick", [command for site in obstacles for command in _controller(site, write)])
    return files


def install(world, obstacles):
    """Install one pack per world. Keep maps without dynamic sites byte-identical."""
    if not obstacles:
        return
    folder = world / "datapacks" / PACK
    for path, contents in _files(obstacles).items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)
    level = world / "level.dat"
    data = nb.load(level)
    packs = data["Data"].setdefault("DataPacks", nb.Compound())
    enabled = packs.setdefault("Enabled", nb.List[nb.String]([nb.String("vanilla")]))
    disabled = packs.setdefault("Disabled", nb.List[nb.String]())
    entry = nb.String(f"file/{PACK}")
    if entry in disabled:
        disabled.remove(entry)
    if entry not in enabled:
        enabled.append(entry)
    stream = io.BytesIO()
    data.write(stream)
    level.write_bytes(gzip.compress(stream.getvalue(), mtime=0))


def verify_pack(world, obstacles):
    """Check each exported function against the manifest and its enabled status."""
    folder = world / "datapacks" / PACK
    packs = nb.load(world / "level.dat")["Data"].get("DataPacks", {})
    entry = f"file/{PACK}"
    if not obstacles:
        if folder.exists() or entry in packs.get("Enabled", ()):
            raise ValueError("unexpected dynamic pack in map without dynamic obstacles")
        return
    if entry not in packs.get("Enabled", ()) or entry in packs.get("Disabled", ()):
        raise ValueError("dynamic pack missing or disabled in level.dat")
    expected = _files(obstacles)
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
    if actual != set(expected):
        raise ValueError("dynamic pack file list differs from manifest")
    for path, contents in expected.items():
        if (folder / path).read_bytes() != contents:
            raise ValueError(f"dynamic pack content differs for {path}")
