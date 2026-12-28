"""Visibility geometry for authored landmarks with paired visual features."""

# The split is along the longer horizontal axis after world rotation.
# Values are the authored span and the outer span of each tower. Leave
# bridges and central buildings out of the two independent tower tests.
_TOWERS = {
    "mcvln:chinese/gate_tower/savanna_double_gate_tower": (23, 11),
    "mcvln:road_structure/city_gate/taiga_twin_tower_city_gate": (21, 9),
    "mcvln:industrial/power_plant/taiga_twin_tower_power_plant": (25, 12),
}
_FALLS = "mcvln:nature/waterfall_rockery/taiga_split_waterfall_rockery"
_CABLE_CARS = "mcvln:local_landmarks/snowy/ski_gondolas"
PAIRED_TEMPLATES = frozenset(_TOWERS) | {_FALLS, _CABLE_CARS}


def _cabin_parts(grid, solid, names, lo, hi, facades):
    """Locate the two car bodies after rotation, excluding the shared cable and pylons."""
    import numpy as np

    # The coloured bodies are 7 x 5 x 5, five blocks above the base.
    # Ignore the yellow lights at the top of the structure.
    a, b = lo.copy(), hi.copy()
    a[1] += 5
    b[1] = a[1] + 5
    if b[1] > hi[1]:
        return ()
    region = grid[tuple(slice(i, j) for i, j in zip(a, b))]
    parts = []
    for colour in ("minecraft:red_concrete", "minecraft:yellow_concrete"):
        if colour not in names:
            return ()
        points = np.argwhere(region == names.index(colour))
        if len(points) != 97:
            return ()
        start = points.min(axis=0) + a
        stop = points.max(axis=0) + a + 1
        if tuple(stop - start) not in ((7, 5, 5), (5, 5, 7)):
            return ()
        parts.append((start, stop, list(facades(solid, start, stop))))
    return parts


def paired_parts(template, grid, solid, names, lo, hi, facades):
    """Sample parts independently. Keep the original occlusion grid intact."""
    if template == _CABLE_CARS:
        return _cabin_parts(grid, solid, names, lo, hi, facades)
    axis = 0 if hi[0]-lo[0] > hi[2]-lo[2] else 2
    span, side = _TOWERS.get(template, (21, 10))
    if hi[axis]-lo[axis] != span:
        return ()  # Unknown geometry cannot certify the named pair.
    parts = []
    for offset in (0, span-side):
        a, b = lo.copy(), hi.copy()
        a[axis] += offset
        b[axis] = a[axis] + side
        if template == _FALLS:
            import numpy as np

            # The cascading water sits behind a stepped light-blue glass
            # face. Include the exposed face of each elevated stream, while
            # requiring real water in that half. The common pool is below lo.
            region = grid[tuple(slice(i, j) for i, j in zip(a, b))]
            water = names.index("minecraft:water") if "minecraft:water" in names else -1
            stream = region == water
            glass = "minecraft:light_blue_stained_glass"
            if stream.any() and glass in names:
                columns = stream.any(axis=(1, 2-axis), keepdims=True)
                stream |= columns & (region == names.index(glass))
            points = np.argwhere(stream) + a
            faces = [(None, None, (points + .5).tolist())]
        else:
            faces = list(facades(solid, a, b))
        parts.append((a, b, faces))
    return parts
