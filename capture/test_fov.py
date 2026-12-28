"""Capture FOV and live evaluation must use the same vertical camera angle."""

from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from .__main__ import _parser
from .backend import MineStudioBackend
from .config import CaptureConfig


class CameraFovTest(unittest.TestCase):
    def test_capture_camera_agreement_and_ablation(self):
        from .runner import _check_camera

        inst = dict(landmark_planning=dict(mode="voxel", vertical_fov=100))
        _check_camera(CaptureConfig("."), {"fov": 100.0}, inst)
        _check_camera(CaptureConfig("."), {}, inst)
        for bad in (70, None, "100", True):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Backend FOV"):
                _check_camera(CaptureConfig("."), {"fov": bad}, inst)
        with self.assertWarnsRegex(UserWarning, "landmark_quality"):
            _check_camera(CaptureConfig(".", fov=70), {"fov": 70}, inst)
        with self.assertRaisesRegex(ValueError, "actual FOV"):
            _check_camera(CaptureConfig(".", fov=70), {}, inst)

    def test_default_and_invalid(self):
        self.assertEqual(CaptureConfig(".").fov, 100.0)
        for value in (True, None, "80", float("nan"), float("inf"), 0, -10, 180):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "fov"):
                CaptureConfig(".", fov=value)

    def test_cli_backend_and_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            jar = Path(folder, "engine/build/libs/mcprec-6.13.jar")
            jar.parent.mkdir(parents=True)
            jar.touch()
            spec = Mock()
            modules = {
                "minestudio.utils": Mock(get_mine_studio_dir=lambda: folder),
                "minestudio.simulator.minerl.herobraine.env_specs.human_survival_specs":
                    Mock(HumanSurvival=spec),
            }
            with patch.dict(sys.modules, modules), patch("importlib.metadata.version", return_value="1.1.6"):
                for value in (None, 70, 80, 85, 90, 100):
                    args = ["--map-dir", folder]
                    if value is not None:
                        args.extend(["--fov", str(value)])
                    params = vars(_parser().parse_args(args))
                    params.pop("json_stdout")
                    config = CaptureConfig(**params)
                    expected = 100.0 if value is None else value
                    backend = MineStudioBackend(config)
                    backend._make_environment(Path(folder, "world.zip"))
                    self.assertEqual(spec.call_args.kwargs["fov_range"], [expected, expected])
                    self.assertEqual(config.to_dict()["fov"], expected)
                    self.assertEqual(backend.describe()["fov"], expected)
                    self.assertEqual(spec.call_args.kwargs["resolution"], (640, 360))

                config = CaptureConfig(folder, render_width=854, render_height=480)
                MineStudioBackend(config)._make_environment(Path(folder, "world.zip"))
                self.assertEqual(spec.call_args.kwargs["resolution"], (856, 480))

    def test_unaligned_rgb_width_is_center_cropped(self):
        import numpy as np

        cfg = CaptureConfig(".", render_width=854, render_height=480)
        backend = MineStudioBackend(cfg)
        rgb = np.zeros((480, 856, 3), dtype=np.uint8)
        rgb[:, 1] = 10
        rgb[:, -2] = 20
        raw = dict(pov=rgb, player_pos=dict(x=0, y=5, z=0, yaw=0, pitch=0))
        obs = backend._observation(raw, done=False, executed_action=None)
        rgb.fill(0)
        self.assertEqual(obs.rgb.shape, (480, 854, 3))
        self.assertTrue((obs.rgb[:, 0] == 10).all())
        self.assertTrue((obs.rgb[:, -1] == 20).all())

    def test_live_camera_from_new_and_legacy_recordings(self):
        from api_eval import server
        for settings, backend, expected in (
            ({}, {}, 70), ({}, {"fov": 80}, 80), ({"fov": 85}, {}, 85),
            ({"fov": 100}, {"fov": 100}, 100), ({"fov": 70}, {}, 70),
        ):
            sample = dict(capture={"config": settings, "backend": backend}, world_dir=Path("."),
                          route={"path_world": [[0, 5, 0], [1, 5, 0]]})
            with patch.object(server, "create_backend") as create, ExitStack() as stack:
                server.initial_observation(sample, False, stack)
                self.assertEqual(create.call_args.args[0].fov, expected)
