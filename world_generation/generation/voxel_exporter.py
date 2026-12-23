"""Portable, pickle-free XYZ voxel bundle."""

import numpy as np


def write_voxels(path, canvas):
    np.savez_compressed(path, grid=canvas.grid, origin=np.asarray(canvas.origin, dtype=np.int32),
                        palette=np.asarray(canvas.palette),
                        block_names=np.asarray([s.split("[", 1)[0] for s in canvas.palette]),
                        surface_y=np.int32(canvas.surface_y))
