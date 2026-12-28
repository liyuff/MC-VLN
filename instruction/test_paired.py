"""Component visibility is simultaneous and uses the original occupied grid."""
from io import BytesIO
import unittest

import numpy as np

from .visibility import VisibilityIndex


def paired_scene(template, span, *, rotate=False, version=2, hide_stream=False, glass=False):
    grid = np.zeros((48, 22, 48), dtype=np.uint16)
    grid[:, 0, :] = 1
    if "waterfall" in template:
        grid[10:10+span, 1:9, 29] = 1
        grid[10:10+span, 0, 26:29] = 2  # Common pool cannot certify two streams.
        grid[14:17, 2:8, 28] = 2
        if not hide_stream:
            grid[24:27, 2:8, 28] = 2
        if glass:
            grid[14:17, 2:8, 27] = grid[24:27, 2:8, 27] = 3
    else:
        grid[11:18, 1:12, 25:30] = 1
        grid[10+span-8:10+span-1, 1:12, 25:30] = 1
    low, high = [10, 0, 24], [9+span, 13, 30]
    if rotate:
        low.reverse()
        high.reverse()
        grid = grid.transpose(2, 1, 0)
    data = BytesIO()
    np.savez(data, grid=grid, origin=[0, 0, 0], surface_y=0,
             block_names=["minecraft:air", "minecraft:stone", "minecraft:water",
                          "minecraft:light_blue_stained_glass"])
    data.seek(0)
    b = dict(instance_id="pair", template_id=template, bbox=dict(min=low, max=high))
    return VisibilityIndex({"buildings": [b]}, data, feature_version=version,
                           cache_ratios=True, landmark_max_distance=64)


class PairedFeatures(unittest.TestCase):
    def test_near_tower_alone_never_confirms_the_pair(self):
        for name, span in (("mcvln:chinese/gate_tower/savanna_double_gate_tower", 23),
                           ("mcvln:road_structure/city_gate/taiga_twin_tower_city_gate", 21),
                           ("mcvln:industrial/power_plant/taiga_twin_tower_power_plant", 25)):
            for rotated in (True, False):
                old = paired_scene(name, span, rotate=rotated, version=1)
                new = paired_scene(name, span, rotate=rotated)
                front, side = ([21, 1, 8], 0), ([4, 1, 27], -90)
                if rotated:
                    front, side = ([8, 1, 21], -90), ([27, 1, 4], 0)
                self.assertGreaterEqual(old.visible_ratio("pair", *side), .25)
                self.assertEqual(new.measure("pair", *side), (0., None))
                self.assertGreaterEqual(new.visible_ratio("pair", *front), .25)

    def test_water_below_a_missing_stream_is_insufficient(self):
        name = "mcvln:nature/waterfall_rockery/taiga_split_waterfall_rockery"
        point = [20, 1, 10]
        self.assertGreaterEqual(paired_scene(name, 21).visible_ratio("pair", point, 0), .25)
        one = paired_scene(name, 21, hide_stream=True)
        self.assertEqual(one.visible_ratio("pair", point, 0), 0.)
        self.assertGreaterEqual(paired_scene(name, 21, version=1, hide_stream=True)
                                .visible_ratio("pair", point, 0), .25)

    def test_coloured_cascade_face_counts_only_over_its_own_stream(self):
        name = "mcvln:nature/waterfall_rockery/taiga_split_waterfall_rockery"
        for rotated in (False, True):
            front = ([10, 1, 20], -90) if rotated else ([20, 1, 10], 0)
            both = paired_scene(name, 21, rotate=rotated, glass=True)
            one = paired_scene(name, 21, rotate=rotated, glass=True, hide_stream=True)
            self.assertGreaterEqual(both.visible_ratio("pair", *front), .25)
            self.assertEqual(one.visible_ratio("pair", *front), 0.)

    def test_geometry_mismatch_and_unknown_version(self):
        name = "mcvln:chinese/gate_tower/savanna_double_gate_tower"
        self.assertEqual(paired_scene(name, 21).visible_ratio("pair", [21, 1, 8], 0), 0.)
        with self.assertRaisesRegex(ValueError, "feature_version"):
            paired_scene(name, 23, version=True)
