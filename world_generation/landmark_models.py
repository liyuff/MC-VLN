"""Original 1.16.5 street landmarks. Front is +Z. Heights are relative to the surface.

Run from world_generation with 'python landmark_models.py OUTPUT'. Runtime uses
the prebuilt NBT files, not the construction code. No external art or entities.
"""
from collections import Counter
from io import BytesIO
from pathlib import Path
import gzip
import hashlib
import json
import math
import sys
import nbtlib as nb

SNOW = 'snow_block'
ICE = 'packed_ice'
BLUE = 'blue_ice'
LAMP = 'sea_lantern'
DARK = 'polished_blackstone'
BRASS = 'gold_block'
WOOD = 'stripped_spruce_log'
BOARD = 'spruce_planks'
STONE = 'stone_bricks'
SAND = 'smooth_sandstone'
CUT = 'cut_sandstone'
RED = 'red_concrete'
WHITE = 'white_concrete'
INK = 'black_concrete'
ROPE = 'chain[axis=y,waterlogged=false]'
LEAF = 'spruce_leaves[distance=1,persistent=true]'
BASE = 'sandstone'
MODELS = {}


def model(code, style, ref, color, features, *, category='monument', ordinal=True):
    def register(fn):
        key = f'mcvln:local_landmarks/{style}/{code}'
        MODELS[code] = (fn, key, style, ref, color, features, category, ordinal)
        return fn
    return register


def in_circle(r):
    for a in range(-math.ceil(r), math.ceil(r) + 1):
        for b in range(-math.ceil(r), math.ceil(r) + 1):
            if a * a + b * b <= r * r:
                yield (a, b)


class Build:
    def __init__(self, rx, back, front):
        self.rx, self.back, self.front = (rx, back, front)
        self.grid = {}

    def put(self, x, y, z, state):
        if not (-self.rx <= x <= self.rx and 0 <= y <= 45 and (-self.back <= z <= self.front)):
            raise ValueError((x, y, z, state, self.rx, self.back, self.front))
        if state is None:
            self.grid.pop((x, y, z), None)
        else:
            self.grid[x, y, z] = state

    def box(self, x1, y1, z1, x2, y2, z2, state):
        assert x1 <= x2 and y1 <= y2 and (z1 <= z2), (x1, y1, z1, x2, y2, z2)
        for x in range(x1, x2 + 1):
            for y in range(y1, y2 + 1):
                for z in range(z1, z2 + 1):
                    self.put(x, y, z, state)

    def disk(self, x, y, z, r, state, inner=0):
        for i, j in in_circle(r):
            if i * i + j * j >= inner * inner:
                self.put(x + i, y, z + j, state)

    def ball(self, x, y, z, r, state):
        for h in range(-int(r), int(r) + 1):
            self.disk(x, y + h, z, math.sqrt(max(0, r * r - h * h)), state)

    def step(self, x1, y1, z1, x2, y2, z2, state):
        n = max(abs(x2 - x1), abs(y2 - y1), abs(z2 - z1), 1)
        for i in range(n + 1):
            self.put(*(round(a + (b - a) * i / n) for a, b in zip((x1, y1, z1), (x2, y2, z2))), state)

    def forecourt(self, start, paving, edge):
        # The path terminates at the property line. A low, wide threshold sets
        # the plaza apart from the running road. No extra navigation nodes.
        for z in range(start, self.front + 1):
            width = 3 if z == self.front else 4
            for x in range(-width, width + 1):
                material = edge if abs(x) == width or z == self.front else paving
                self.grid.setdefault((x, 0, z), material)
        for x in (-2, 2):
            self.put(x, 0, self.front, LAMP)
        return self

    def prepare(self):
        # Keep two rows clear at player height, including the connector.
        for x in (-1, 0, 1):
            for z in range(self.front - 1, self.front + 1):
                for y in (1, 2):
                    if self.grid.get((x, y, z)) not in (None, 'jigsaw[orientation=south_up]'):
                        raise ValueError(('entrance', x, y, z))
        self.put(0, 1, self.front, 'jigsaw[orientation=south_up]')
        self.size = [2 * self.rx + 1, max((y for x, y, z in self.grid)) + 1, self.back + self.front + 1]
        self.entry = [self.rx, 1, self.size[2] - 1]

    def nbt(self):
        from generation.block_registry import blocks_motion
        from generation.rotator import parse_block_state
        self.prepare()
        palette = sorted(set(self.grid.values()))
        lut = {v: i for i, v in enumerate(palette)}
        states = nb.List[nb.Compound]()
        counts = Counter()
        for state in palette:
            name, props = parse_block_state('minecraft:' + state)
            blocks_motion(name, props)
            obj = nb.Compound(Name=nb.String(name))
            if props:
                obj['Properties'] = nb.Compound({k: nb.String(v) for k, v in sorted(props.items())})
            states.append(obj)
        blocks = nb.List[nb.Compound]()
        for (x, y, z), state in sorted(self.grid.items()):
            pos = [x + self.rx, y, z + self.back]
            name = state.split('[')[0]
            counts['minecraft:' + name] += 1
            b = nb.Compound(pos=nb.List[nb.Int](pos), state=nb.Int(lut[state]))
            if name == 'jigsaw':
                b['nbt'] = nb.Compound(
                    id=nb.String('minecraft:jigsaw'), name=nb.String('minecraft:building_entrance'),
                    target=nb.String('minecraft:empty'), pool=nb.String('minecraft:empty'),
                    final_state=nb.String('minecraft:air'))
            blocks.append(b)
        root = nb.File({'DataVersion': nb.Int(2586), 'size': nb.List[nb.Int](self.size),
                        'palette': states, 'blocks': blocks, 'entities': nb.List[nb.Compound]()})
        stream = BytesIO()
        root.write(stream)
        # A fixed gzip header makes rebuilding independent of path and clock.
        out = BytesIO()
        with gzip.GzipFile(fileobj=out, mode='wb', mtime=0, filename='') as sink:
            sink.write(stream.getvalue())
        return (out.getvalue(), dict(sorted(counts.items())))


@model('snowman', 'snowy', 'the snowman', 'white',
       ['black top hat', 'orange nose', 'red scarf', 'branch arms'], category='statue')
def snowman():
    a = Build(9, 5, 14)
    a.ball(0, 3, 0, 3.9, SNOW)
    a.ball(0, 8, 0, 3.12, SNOW)
    a.ball(0, 13, 0, 3.2, SNOW)
    a.box(-2, 12, 2, 2, 14, 3, SNOW)
    a.box(-1, 15, 2, 1, 15, 3, SNOW)
    for y, z in [(3, 4), (6, 3), (8, 3)]:
        a.put(0, y, z, 'coal_block')
    for s in (-1, 1):
        a.box(s, 14, 3, s, 14, 3, INK)
        a.put(2 * s, 13, 3, 'pink_concrete')
        a.step(3 * s, 8, 0, 7 * s, 11, 0, 'dark_oak_log[axis=x]')
        for x, y in [(4, 8), (5, 9), (7, 10), (8, 12)]:
            a.put(x * s, y, 0, 'dark_oak_log[axis=x]')
        a.step(6 * s, 10, 0, 6 * s, 12, 0, 'dark_oak_log')
        a.step(7 * s, 11, 0, 8 * s, 11, 0, 'dark_oak_log[axis=x]')
        a.step(7 * s, 11, 0, 8 * s, 12, -1, 'dark_oak_log')
    a.box(0, 13, 3, 0, 13, 4, 'orange_concrete')
    a.put(0, 13, 5, 'orange_wool')
    a.disk(0, 10, 0, 3.22, RED)
    a.disk(0, 11, 0, 2.62, 'red_wool')
    a.box(-2, 7, 3, -1, 10, 3, RED)
    a.box(-2, 7, 3, -1, 7, 3, 'yellow_wool')
    a.box(-2, 6, 3, -1, 6, 3, 'red_wool')
    a.disk(0, 16, 0, 4.05, 'black_wool')
    a.disk(0, 17, 0, 2.82, RED)
    a.put(0, 17, 3, BRASS)
    for y in [18, 19]:
        a.disk(0, y, 0, 2.82, INK)
    return a.forecourt(3, 'polished_diorite', ICE)


@model('ice_arch', 'snowy', 'the blue ice arch', 'blue',
       ['pointed ice arch', 'crystal pillars', 'hanging icicles'], category='archway')
def ice_arch():
    a = Build(9, 4, 10)
    for s in [-1, 1]:
        for x, h in [(4, 9), (5, 10), (6, 11), (7, 8), (8, 5)]:
            for z in range(-2, 3):
                top = h - (abs(z) == 2)
                a.box(s * x, 1, z, s * x, top, z, BLUE if abs(z) == 2 or x == 4 else ICE)
                a.put(s * x, top + 1, z, SNOW)
        for x, y in [(3, 7), (2, 8), (1, 9), (0, 10)]:
            a.box(s * x, y, -2, s * x, y + 2, 2, BLUE)
            a.box(s * x, y + 1, -1, s * x, y + 2, 1, ICE)
            a.box(s * x, y + 3, -2, s * x, y + 3, 2, SNOW)
            a.put(s * x, y, 3, ICE)
        for x, h, z in [(8, 6, 2), (6, 9, 3), (7, 12, -1), (5, 7, 3), (8, 7, -2), (5, 14, -2)]:
            a.box(s * x, 1, z, s * x, h, z, ICE)
            a.put(s * x, h, z, BLUE)
        for x, h in [(3, 6), (2, 7), (0, 8)]:
            a.box(s * x, h, 2, s * x, h + 1, 2, 'light_blue_stained_glass')
        for z in (-3, 3):
            a.box(s * 5, 1, z, s * 5, 2, z, BLUE)
            a.put(s * 5, 3, z, LAMP)
            a.put(s * 5, 4, z, BLUE)
    a.put(0, 11, 3, LAMP)
    a.box(0, 10, 3, 0, 10, 3, BLUE)
    return a.forecourt(-4, 'polished_diorite', BLUE)


@model('holiday_tree', 'snowy', 'the Christmas tree', 'green',
       ['star on top', 'colored ornaments', 'snowy evergreen', 'wrapped gifts'], category='tree')
def holiday_tree():
    a = Build(7, 7, 13)
    a.box(-1, 1, -1, 1, 14, 1, 'spruce_log')
    for index, (y, r) in enumerate([(4, 6), (7, 5), (10, 4), (12, 3), (14, 2)]):
        for rise in range(4):
            rr = max(1, r + 0.3 - rise * 0.74)
            a.disk(0, y + rise, 0, rr, LEAF)
        for k in range(12):
            u = (k + index * 0.56) * math.tau / 12
            x, z = (round(math.cos(u) * r), round(math.sin(u) * r))
            a.put(x, y, z, LEAF)
            if (k + index) % 3:
                ornaments = ('red_concrete', 'yellow_concrete', 'light_blue_concrete',
                             'magenta_wool', BRASS, 'red_wool')
                a.put(x, y - 1, z, ornaments[(k + index * 2) % len(ornaments)])
            else:
                a.put(x, y - 1, z, 'shroomlight')
            if (x, y + 1, z) not in a.grid:
                a.put(x, y + 1, z, 'snow[layers=2]')
        for i in range(-r, r + 1):
            z = round(math.sqrt(r * r - i * i))
            if abs(i) % 2 == 0:
                a.put(i, y + (0 if abs(i) < r / 2 else 1), z, 'yellow_wool')
    for i in [-2, -1, 0, 1, 2]:
        a.put(i, 19, 0, BRASS)
        a.put(0, 19, i, BRASS)
        a.put(0, 19 + i, 0, BRASS)
    for s in [-1, 1]:
        a.put(s, 18, 0, 'yellow_concrete')
        a.put(0, 18, s, 'yellow_concrete')
    gifts = [(-4, 3, 'red_wool', 'yellow_wool'), (4, 2, 'blue_wool', 'white_wool'),
             (0, 4, 'purple_wool', 'orange_wool'), (-3, -3, 'green_concrete', 'red_wool')]
    for x, z, c, k in gifts:
        a.box(x - 1, 1, z - 1, x + 1, 2, z + 1, c)
        a.box(x, 1, z - 1, x, 2, z + 1, k)
        a.box(x - 1, 2, z, x + 1, 2, z, k)
        a.put(x, 3, z, k)
    return a.forecourt(4, 'spruce_planks', 'dark_oak_planks')


@model('step_pyramid', 'desert', 'the sandstone pyramid', 'sandstone',
       ['stepped square pyramid', 'gold capstone', 'dark doorway'], category='pyramid')
def step_pyramid():
    a = Build(11, 11, 15)
    for y in range(1, 13):
        r = 12 - y
        mat = BASE if y % 3 == 1 else CUT if y % 3 == 2 else SAND
        a.box(-r, y, -r, r, y, r, mat)
    a.box(-1, 11, -1, 1, 11, 1, 'gold_block')
    a.put(0, 12, 0, 'gold_block')
    for y in range(1, 5):
        z = 12 - y
        a.box(-2, y, z - 1, 2, y, z, CUT)
        a.box(-1, y, z - 1, 1, y, z, 'polished_blackstone')
        if y < 4:
            a.box(-1, y, 4, 1, y, 11, None)
    a.box(-2, 4, 9, 2, 4, 11, 'chiseled_sandstone')
    for s in (-1, 1):
        a.box(s * 2, 1, 10, s * 2, 3, 11, 'chiseled_sandstone')
        a.put(s * 2, 3, 11, 'gold_block')
    return a.forecourt(9, CUT, 'red_sandstone')


@model('draw_well', 'desert', 'the well', 'sandstone',
       ['round stone well', 'bucket on a rope', 'wooden roof'], category='well')
def draw_well():
    a = Build(6, 5, 8)
    a.disk(0, 0, 0, 4.4, SAND)
    a.disk(0, 1, 0, 3.8, 'chiseled_sandstone')
    a.disk(0, 1, 0, 2.75, 'water[level=0]')
    a.disk(0, 2, 0, 3.9, 'sandstone_slab[type=bottom,waterlogged=false]', 2.8)
    for s in [-1, 1]:
        a.box(3 * s, 1, 0, 3 * s, 8, 0, 'dark_oak_log')
        a.box(3 * s, 3, 0, 3 * s, 3, 0, 'stripped_dark_oak_log')
        for z in [-1, 1]:
            a.put(s * 3, 7, z, WOOD)
            a.put(s * 3, 8, z * 2, WOOD)
        a.put(s * 3, 7, 2, 'lantern[hanging=true,waterlogged=false]')
    a.box(-4, 7, 0, 4, 7, 0, 'stripped_dark_oak_log[axis=x]')
    a.box(-4, 6, 0, -4, 7, 0, BOARD)
    a.put(-5, 6, 0, 'oak_log[axis=x]')
    a.box(0, 5, 0, 0, 6, 0, ROPE)
    a.put(0, 4, 0, 'cauldron[level=3]')
    for z in range(-3, 4):
        y = 10 - (abs(z) + 1) // 2
        a.box(-4, y, z, 4, y, z, 'acacia_planks')
        for x in [-4, 4]:
            a.put(x, y, z, 'dark_oak_planks')
    return a.forecourt(3, CUT, 'smooth_sandstone')


@model('striped_bazaar', 'desert', 'the red-and-white market stall', 'red',
       ['red and white striped canopy', 'fruit stall', 'produce crates'], category='market')
def striped_bazaar():
    a = Build(8, 6, 9)
    for x in (-6, 6):
        for z in (-4, 4):
            a.box(x, 1, z, x, 8, z, 'dark_oak_log')
            a.put(x, 9, z, 'gold_block')
    for x in range(-7, 8):
        mat = 'red_wool' if (x + 1) // 2 % 2 == 0 else 'white_wool'
        for z in range(-5, 6):
            y = 10 - round(abs(z) * 0.66) + int(abs(x) >= 6)
            a.put(x, y, z, mat)
            if z in (-5, 5) or abs(x) == 7:
                a.put(x, y - 1, z, mat)
                if (x + 1) % 3:
                    a.put(x, y - 2, z, mat)
    a.box(-6, 1, -4, 6, 4, -4, 'orange_terracotta')
    a.box(-5, 5, -4, 5, 5, -4, BOARD)
    for x in (-5, 0, 5):
        a.box(x, 1, 0, x, 1, 4, 'dark_oak_planks')
    a.box(-5, 1, 2, 5, 1, 4, 'spruce_planks')
    a.box(-5, 1, 4, 5, 1, 4, 'barrel[facing=south,open=false]')
    produce = ['melon', 'melon', 'melon', 'pumpkin', 'pumpkin', 'hay_block',
               'hay_block', 'melon', 'pumpkin', 'melon', 'melon']
    for x, m in zip(range(-5, 6), produce):
        a.put(x, 2, 3, m)
        if x % 3 == 0:
            a.put(x, 3, 3, m)
    for x in (-5, 5):
        a.put(x, 6, 4, ROPE)
        a.put(x, 5, 4, 'lantern[hanging=true,waterlogged=false]')
    for x in (-6, 6):
        a.box(x, 1, -4, x, 3, 2, 'red_terracotta')
    return a.forecourt(4, BOARD, 'red_terracotta')


@model('blue_base_igloo', 'snowy', 'the igloo with a blue base', 'white',
       ['round snow dome', 'blue ice base', 'short entrance tunnel', 'ice windows'], category='hut')
def blue_base_igloo():
    a = Build(7, 7, 16)
    # The entrance projects from a hollow dome, with a row of inset ice windows.
    for h, r in enumerate([7.2, 7.2, 7.1, 6.9, 6.5, 6.1, 5.3, 4.4, 3.1, 1.5], 1):
        a.disk(0, h, 0, r, BLUE if h <= 2 else SNOW, inner=max(0, r - 1.7))
    a.disk(0, 0, 0, 7.2, ICE)
    for side in (-1, 1):
        a.box(6 * side, 3, -1, 6 * side, 4, 1, BLUE)
        a.box(7 * side, 3, 0, 7 * side, 3, 0, BLUE)
        a.box(4 * side, 3, 4, 4 * side, 4, 5, ICE)
    a.box(-1, 1, 4, 1, 3, 9, None)
    for s in [-1, 1]:
        a.box(s * 2, 1, 6, s * 2, 3, 10, SNOW)
        a.box(s * 2, 1, 6, s * 2, 2, 10, BLUE)
        a.put(s, 3, 10, SNOW)
    a.box(-1, 4, 5, 1, 4, 10, SNOW)
    a.box(-1, 0, 6, 1, 0, 11, 'smooth_stone')
    a.box(-2, 1, -4, 2, 1, -3, BOARD)
    a.put(0, 2, -3, 'lantern[hanging=false,waterlogged=false]')
    a.put(0, 9, 0, 'glowstone')
    return a.forecourt(10, 'polished_diorite', BLUE)


@model('ski_gondolas', 'snowy', 'the pair of cable cars', 'red',
       ['red and yellow hanging cabins', 'overhead cables', 'steel towers'], category='transport')
def ski_gondolas():
    a = Build(13, 5, 12)
    # A pair of cabins travels together on the street-side line. The rear line
    # is the return run. Staggering cabins across both ropes hides one on approach.
    for x in (-12, 12):
        a.box(x - 1, 1, -2, x + 1, 2, 2, STONE)
        a.box(x, 3, 0, x, 16, 0, 'polished_andesite')
        for z in (-1, 1):
            a.box(x, 3, z * 2, x, 7, z * 2, 'polished_andesite')
            a.step(x, 7, z * 2, x, 11, 0, 'iron_block')
            a.step(x, 11, 0, x, 15, z * 4, 'iron_block')
        a.box(x - 1, 15, -4, x + 1, 15, 4, DARK)
        a.box(x, 16, -4, x, 16, 4, SNOW)
        a.put(x, 14, 4, 'yellow_concrete')
        a.put(x, 14, -4, 'yellow_concrete')
    for rope, chain in [(-2, -1), (3, 2)]:
        a.box(-12, 14, rope, 12, 14, rope, 'black_concrete')
        a.box(-12, 14, chain, 12, 14, chain, 'chain[axis=x,waterlogged=false]')
    z = 3
    for x, col in [(-4, RED), (4, 'yellow_concrete')]:
        a.box(x - 1, 13, z, x + 1, 13, z, 'gray_concrete')
        a.box(x, 10, z, x, 13, z, DARK)
        a.box(x - 2, 5, z - 1, x + 2, 5, z + 1, DARK)
        a.box(x - 2, 6, z - 2, x + 2, 7, z + 2, col)
        a.box(x - 3, 6, z - 1, x + 3, 7, z + 1, col)
        a.box(x - 2, 8, z - 2, x + 2, 9, z + 2, 'gray_stained_glass')
        a.box(x - 3, 8, z - 1, x + 3, 9, z + 1, 'light_blue_stained_glass')
        a.box(x - 2, 10, z - 2, x + 2, 10, z + 2, col)
        a.box(x - 2, 11, z - 1, x + 2, 11, z + 1, 'white_concrete')
        a.put(x, 11, z, DARK)
        for s in (-1, 1):
            a.box(x + s * 2, 8, z - 2, x + s * 2, 9, z - 2, col)
            a.box(x + s * 2, 8, z + 2, x + s * 2, 9, z + 2, col)
            a.box(x + s * 3, 8, z, x + s * 3, 9, z, col)
            a.box(x, 8, z + s * 2, x, 9, z + s * 2, 'black_concrete')
            a.put(x, 6, z + 2 * s, LAMP)
    return a.forecourt(-2, 'polished_andesite', 'stone_bricks')


@model('rescue_lodge', 'snowy', 'the red lodge with a white cross', 'red',
       ['white cross', 'red walls', 'steep snowy roof'], category='rescue_lodge')
def rescue_lodge():
    a = Build(9, 7, 14)
    a.box(-7, 0, -5, 7, 0, 7, 'spruce_planks')
    a.box(-7, 1, -5, 7, 7, 5, 'red_terracotta')
    a.box(-6, 1, -4, 6, 6, 4, None)
    for x in (-7, -3, 3, 7):
        for z in (-5, 5):
            a.box(x, 1, z, x, 7, z, WOOD)
    for side in [-1, 1]:
        for z in (-5, 5):
            a.box(-6, 2, z, 6, 4, z, 'light_blue_stained_glass')
            a.box(-3, 1, z, 3, 7, z, RED)
            for x in [-4, 4]:
                a.box(x, 2, z, x, 4, z, WOOD)
            a.box(-2, 1, z, 2, 3, z, WOOD)
            a.box(-1, 1, z, 1, 3, z, None)
        a.box(7 * side, 1, -5, 7 * side, 7, 5, RED)
        a.box(7 * side, 3, -2, 7 * side, 3, 2, WHITE)
        a.box(7 * side, 1, 0, 7 * side, 5, 0, WHITE)
        for z in [-5, 5]:
            a.box(7 * side, 1, z, 7 * side, 7, z, WOOD)
    for ax in range(8):
        for s in (-1, 1):
            x = ax * s
            a.box(x, 7, -5, x, 14 - ax, 5, RED)
            a.box(x, 14 - ax, -6, x, 14 - ax, 6, BOARD)
            a.box(x, 15 - ax, -6, x, 15 - ax, 6, SNOW)
    for s in (-1, 1):
        for z in (-5, 5):
            a.box(-2, 8, z, 2, 8, z, WHITE)
            a.box(0, 6, z, 0, 10, z, WHITE)
        for i in (8, 9):
            a.box(s * i, 14 - i, -6, s * i, 14 - i, 6, BOARD)
            a.box(s * i, 15 - i, -6, s * i, 15 - i, 6, SNOW)
        a.box(3 * s, 1, 6, 3 * s, 4, 6, 'spruce_fence')
        a.put(s * 2, 3, 6, 'lantern[hanging=true,waterlogged=false]')
    a.box(-3, 4, 5, 3, 4, 7, 'dark_oak_planks')
    a.box(-3, 5, 6, 3, 5, 7, 'snow[layers=3]')
    a.box(-6, 7, -3, -5, 13, -2, 'bricks')
    a.box(-6, 14, -3, -5, 14, -2, DARK)
    a.box(-1, 0, 0, 1, 0, 8, 'spruce_planks')
    return a.forecourt(7, BOARD, 'dark_oak_planks')


@model('flower_cactus', 'desert', 'the flowering cactus in a pot', 'green',
       ['large clay pot', 'raised arms', 'pink cactus flowers'], category='cactus')
def flower_cactus():
    a = Build(8, 5, 12)
    for y, r in [(1, 3.2), (2, 3.5), (3, 3.8), (4, 4.0), (5, 4.6)]:
        a.disk(0, y, 0, r, 'terracotta' if y != 4 else 'yellow_terracotta')
    a.disk(0, 5, 0, 3.5, 'coarse_dirt')
    a.disk(0, 6, 0, 4.55, 'red_terracotta', 3.53)
    for x, bottom, top in [(0, 6, 16), (5, 10, 13), (-5, 8, 11)]:
        a.box(x - 1, bottom, -1, x + 1, top, 1, 'green_terracotta')
        a.box(x, bottom, 1, x, top, 1, 'green_concrete')
        a.box(x, bottom, -1, x, top, -1, 'green_wool')
        a.box(x - 1, bottom, 0, x - 1, top, 0, 'green_wool')
        a.box(x + 1, bottom, 0, x + 1, top, 0, 'green_concrete')
        a.put(x, top + 1, 0, 'yellow_concrete')
        for u, v in [(1, 0), (-1, 0), (0, 1), (0, -1)]:
            a.put(x + u, top + 1, v, 'magenta_wool')
            a.put(x + u, top + 2, v, 'pink_wool')
            a.put(x + 2 * u, top + 2, 2 * v, 'pink_concrete')
        a.put(x, top + 2, 0, 'yellow_wool')
    a.box(-5, 8, -1, -2, 9, 1, 'green_terracotta')
    a.box(2, 10, -1, 5, 11, 1, 'green_terracotta')
    for s, y in [(-1, 9), (1, 11)]:
        a.step(s * 2, y, 1, s * 5, y, 1, 'green_wool')
    return a.forecourt(3, SAND, 'orange_terracotta')


@model('hourglass', 'desert', 'the giant hourglass', 'brown',
       ['glass bulbs', 'narrow waist', 'falling sand', 'timber frame'], category='hourglass')
def hourglass():
    a = Build(6, 6, 14)
    pane = 'light_blue_stained_glass'
    for y in [1, 17]:
        a.disk(0, y, 0, 6.4, 'dark_oak_planks')
        a.disk(0, y, 0, 5.3, BOARD)
        a.disk(0, y, 0, 4.24, 'chiseled_sandstone')
    for x, z in [(4, 4), (-4, -4), (4, -4), (-4, 4)]:
        a.box(x, 1, z, x, 17, z, WOOD)
        for y in (2, 3, 15, 16):
            a.put(x, y, z, BRASS if y in (3, 15) else 'dark_oak_log')
    for i, r in enumerate((4.3, 4.3, 4.1, 3.6, 3, 2.4, 1.6, 1.1)):
        for y in (2 + i, 16 - i):
            a.disk(0, y, 0, r, pane)
            a.disk(0, y, 0, max(0, r - 1.05), None)
    for h, r in enumerate((3.22, 2.81, 1.84, 0.86)):
        a.disk(0, 2 + h, 0, r, 'yellow_concrete_powder' if h == 0 else 'yellow_terracotta')
    for y, r in [(13, 2.53), (12, 1.92), (11, 1.34), (10, 0.62)]:
        a.disk(0, y, 0, r, 'yellow_terracotta')
    a.box(0, 5, 0, 0, 13, 0, 'yellow_concrete')
    return a.forecourt(5, CUT, 'dark_oak_planks')


@model('camel_monument', 'desert', 'the camel statue', 'brown',
       ['two humps', 'long bent neck', 'stone plinth'], category='statue')
def camel_monument():
    a = Build(11, 4, 11)
    coat = 'brown_terracotta'
    light = 'terracotta'
    muzzle = 'stripped_spruce_wood'
    a.box(-9, 1, -3, 10, 1, 3, 'red_sandstone')
    a.box(-8, 2, -2, 9, 2, 2, 'cut_sandstone')
    for x, z in [(-5, 1), (-4, -1), (2, 1), (3, -1)]:
        a.box(x, 3, z, x, 7, z, light)
        a.box(x, 3, z, x + 1, 3, z, 'dark_oak_wood')
        a.put(x, 5, z, coat)
    a.box(-6, 7, -2, 3, 9, 2, light)
    a.box(-5, 6, -1, 2, 6, 1, coat)
    a.box(-5, 7, -2, 2, 7, 2, coat)
    for x in [-4, 1]:
        a.box(x - 1, 10, -1, x + 1, 11, 1, light)
        a.box(x, 12, -1, x, 12, 1, light)
        a.put(x, 13, 0, coat)
    # A U-shaped saddle cloth spans the gap between the humps.
    a.box(-2, 8, -2, -1, 10, 2, 'red_wool')
    a.box(-2, 8, -2, -1, 8, 2, 'yellow_wool')
    a.box(4, 7, -1, 4, 9, 1, light)
    a.box(5, 8, -1, 5, 10, 1, light)
    a.box(6, 9, -1, 6, 12, 1, light)
    a.box(7, 11, -1, 7, 14, 1, light)
    a.box(6, 13, -1, 8, 14, 1, light)
    a.box(9, 13, -1, 10, 13, 1, muzzle)
    a.box(9, 14, 0, 10, 14, 0, light)
    a.box(6, 15, -1, 6, 15, 1, coat)
    a.put(6, 15, 0, None)
    for z in [-1, 1]:
        a.put(8, 14, z, INK)
        a.put(8, 13, z, 'red_wool')
        a.put(7, 12, z, 'orange_wool')
    a.box(-7, 6, 0, -7, 9, 0, light)
    a.put(-7, 5, 0, 'dark_oak_wood')
    return a.forecourt(3, CUT, 'red_sandstone')


def catalog_item(code, library):
    """Build one NBT structure and a matching reviewed library record."""
    fn, tid, style, ref, color, features, category, ordinal = MODELS[code]
    obj = fn()
    data, counts = obj.nbt()
    rel = 'structures/' + tid.replace(':', '/') + '.nbt'
    file = library / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    volume = math.prod(obj.size)
    recorded = sum(counts.values())
    # Raw blocks include the replaceable connector, just like the classic index.
    actual = recorded - counts.get('minecraft:air', 0)
    variant = dict(block_count=actual, blocks=counts, void_count=volume-recorded)
    jigsaw = dict(pos=obj.entry, orientation='south_up', name='minecraft:building_entrance',
                   pool='minecraft:empty', target='minecraft:empty', final_state='minecraft:air')
    entrance = dict(pos=obj.entry, door_positions=[], role='street_connection', door_facing=None,
                    outdoor_facing='south', side_connectivity={}, connector_positions=[obj.entry])
    keywords = sorted({code, category, 'custom', 'mcvln', 'normal', style, 'local_landmarks',
                       'special_landmark', 'standalone_landmark'})
    record = dict(template_id=tid, structure_path=rel, category='local_landmarks', subcategory=category,
                  style=style, suitable_environments=[style], abandoned=False, placeable=True,
                  standalone_candidate=True, selection_reasons=['within_48_blocks_per_axis', 'path_use:'+category],
                  allowed_rotations=[0,90,180,270], size=obj.size, volume=volume,
                  recorded_block_count=recorded, overwritten_block_count=0, **variant,
                  doors=[], jigsaws=[jigsaw], entrances=[entrance], entrance_status='street_connected',
                  ground_level_y=1, ground_level_source='street_connector',
                  ground_level_evidence=[dict(pos=obj.entry, feet_y=1, basis='street_connector')],
                  entity_count=0, palette_count=1,
                  palette_variants=[dict(palette_index=0, **variant, navigation_override=None)],
                  name_en=ref[4:], building_ref=ref, worldgen_tier='special_landmark',
                  structure_kind='standalone_landmark', placement_ground_y=1,
                  placement_ground_source='street_connector', placement_verified=False,
                  has_structure_block=False, has_jigsaw=True, has_lava=False,
                  has_water='minecraft:water' in counts, malformed_final_state_count=0, keywords=keywords)
    navigation = dict(ordinary_house=False, can_be_landmark=True, can_be_destination=True,
                      can_be_ordinal=ordinal, entrance_type='street')
    visual = dict(distinctiveness='high', main_color=color, features=features)
    return dict(record=record, structure_sha256=hashlib.sha256(data).hexdigest(), navigation_ref=ref,
                navigation=navigation, visual=visual)


def build_library(library):
    """Write the optional overlay only. No writes to a classic index or review."""
    entries = [catalog_item(code, library) for code in sorted(MODELS)]
    catalog = dict(schema_version=1, minecraft_version='1.16.5', entries=entries)
    (library / 'expanded_landmarks.json').write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return entries


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('usage: python landmark_models.py OUTPUT_LIBRARY')
    built = build_library(Path(sys.argv[1]))
    print(f'Wrote {len(built)} optional landmarks in {sys.argv[1]}')
