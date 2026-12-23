import tempfile
import unittest
import zipfile
from pathlib import Path

import nbtlib
from nbtlib import Compound, File, Int, Long, String

from .backend import MineStudioBackend
from .config import CaptureConfig


class WorldSnapshotTest(unittest.TestCase):
    def test_only_project_snapshot_gets_missing_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            world = Path(directory) / "world"
            world.mkdir()
            path = world / "level.dat"
            flat = Compound(generator=Compound(type=String("minecraft:flat")))
            for name, expected_count in (("mc_template_42", 3), ("custom", 1)):
                with self.subTest(world=name):
                    settings = Compound(seed=Long(42), dimensions=Compound({"minecraft:overworld": flat}))
                    File({"Data": Compound(DataVersion=Int(2586), LevelName=String(name),
                                           WorldGenSettings=settings)}, gzipped=True).save(path)
                    original = path.read_bytes()
                    backend = MineStudioBackend(CaptureConfig.from_map_dir(directory))
                    try:
                        with zipfile.ZipFile(backend._prepare_world_archive()) as archive:
                            snapshot = archive.read("saves/mcvln_world/level.dat")
                    finally:
                        backend.close()
                    self.assertEqual(path.read_bytes(), original)
                    copy = Path(directory) / "snapshot.dat"
                    copy.write_bytes(snapshot)
                    dimensions = nbtlib.load(copy)["Data"]["WorldGenSettings"]["dimensions"]
                    self.assertEqual(len(dimensions), expected_count)
                    self.assertEqual(dimensions["minecraft:overworld"], flat)
                    if expected_count == 3:
                        self.assertEqual(dimensions["minecraft:the_nether"]["generator"]["seed"], 42)
                        self.assertEqual(dimensions["minecraft:the_end"]["generator"]["settings"], "minecraft:end")
                    else:
                        self.assertEqual(snapshot, original)
