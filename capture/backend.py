"""MineStudio 1.1.6 的真实世界加载与逐步观测适配器。

不使用 MinecraftSim 的未消费 **kwargs。1.1.6 的 HumanSurvival
支持 load_filename，并将它写入 AgentStart/LoadWorldFile；mcprec-6.13
的 EnvServer 把该值交给 ReplaySender.loadWorldFromZip。因此这里先制作
私有世界副本和符合该引擎布局的 ZIP，再通过这一真实接口加载。

导入本模块、构造配置或后端均不导入 MineStudio，也不启动游戏。
"""

from __future__ import annotations

import copy
import importlib
import importlib.metadata
import math
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Protocol, Tuple
from xml.sax.saxutils import escape

from .config import CaptureConfig
from .models import Observation, Pose


__all__ = [
    "CaptureBackend",
    "CaptureBackendError",
    "MineStudioBackend",
    "create_backend",
]


class CaptureBackendError(RuntimeError):
    """世界加载、运行依赖或环境观测无法满足采集接口。"""


def _complete_generated_dimensions(level_path: Path) -> None:
    """Restore vanilla dimensions omitted by the project's 1.16.5 flat-world exporter."""
    import nbtlib
    from nbtlib import Compound, String

    level = nbtlib.load(level_path)
    data = level.get("Data", {})
    settings = data.get("WorldGenSettings", {})
    dimensions = settings.get("dimensions", {})
    overworld = dimensions.get("minecraft:overworld", {})
    if not (
        data.get("DataVersion") == 2586
        and str(data.get("LevelName", "")).startswith("mc_template_")
        and set(dimensions) == {"minecraft:overworld"}
        and overworld.get("generator", {}).get("type") == "minecraft:flat"
    ):
        return

    seed = settings["seed"]
    nether = Compound(type=String("minecraft:multi_noise"), preset=String("minecraft:nether"), seed=seed)
    end = Compound(type=String("minecraft:the_end"), seed=seed)
    for dimension, noise_settings, biome_source in (
        ("minecraft:the_nether", "minecraft:nether", nether),
        ("minecraft:the_end", "minecraft:end", end),
    ):
        dimensions[dimension] = Compound(type=String(dimension), generator=Compound(
            type=String("minecraft:noise"), settings=String(noise_settings),
            biome_source=biome_source, seed=seed,
        ))
    level.save()


class CaptureBackend(Protocol):
    """特殊启动器通过 backend_factory 提供的最小接口。"""

    def reset_route(
        self, route: Mapping[str, Any], *, initial_yaw: float, initial_pitch: float
    ) -> Observation:
        ...

    def step(self, action: Mapping[str, Any]) -> Observation:
        ...

    def describe(self) -> Dict[str, Any]:
        ...

    def close(self) -> None:
        ...


class MineStudioBackend:
    """使用 HumanSurvival 的 env 动作空间采集一张地图。

    每条路线重新加载同一个私有世界快照，在 path_world[0] 初始化玩家，
    然后执行 warmup_steps 个空动作。正式 step() 只执行环境动作，不能
    发送聊天命令；传送仅存在于 reset_route()。每次 reset_route 返回的
    sim_step 为 0，初始化命令和预热不计入采集轨迹。

    该实现针对 MineStudio==1.1.6 及其 mcprec-6.13 引擎接口。不同版本或
    远程 Minecraft 启动器应通过 CaptureConfig.backend_factory 接入。
    """

    TARGET_VERSION = "1.1.6"
    WORLD_NAME = "mcvln_world"

    def __init__(self, config: CaptureConfig) -> None:
        self.config = config
        self._env: Any = None
        self._temporary: Optional[tempfile.TemporaryDirectory] = None
        self._world_archive: Optional[Path] = None
        self._version: Optional[str] = None
        self._sim_step = 0
        self._route_active = False
        self._closed = False

    def _prepare_world_archive(self) -> Path:
        """复制源存档后打包；不修改运行中的世界或源 world/。"""
        source = Path(self.config.world_dir)
        if not (source / "level.dat").is_file():
            raise CaptureBackendError(
                "world_dir must contain a Minecraft Java world save with level.dat: "
                + str(source)
            )

        temporary = tempfile.TemporaryDirectory(prefix="mcvln_capture_")
        self._temporary = temporary
        root = Path(temporary.name)
        snapshot = root / "snapshot"
        # Follow symlinks while copying so the working world cannot write back
        # through a symlink to source files. A source session.lock is not reused.
        shutil.copytree(
            source, snapshot, symlinks=False,
            ignore=shutil.ignore_patterns("session.lock"),
        )
        _complete_generated_dimensions(snapshot / "level.dat")
        archive_path = root / "world.zip"
        prefix = "saves/" + self.WORLD_NAME + "/"
        with zipfile.ZipFile(
            archive_path, "w", compression=zipfile.ZIP_DEFLATED,
            compresslevel=1, strict_timestamps=False,
        ) as archive:
            # mcprec-6.13 reads listZip(path).get(0).split("/")[2]. Keep
            # the leading './' on THIS FIRST entry: ZipFile.write normalizes
            # it away, so use writestr. Extraction still yields saves/world/.
            archive.writestr("./" + prefix, b"")
            for path in sorted(snapshot.rglob("*")):
                if path.is_file():
                    archive.write(path, prefix + path.relative_to(snapshot).as_posix())
        self._world_archive = archive_path
        return archive_path

    def _make_environment(self, archive_path: Path) -> Any:
        """使用已核实的 1.1.6 API；此处才加载游戏依赖。"""
        try:
            self._version = importlib.metadata.version("minestudio")
        except importlib.metadata.PackageNotFoundError as exc:
            raise CaptureBackendError(
                "MineStudio is not installed. Install minestudio==1.1.6 in the "
                "capture environment, or set backend_factory for your launcher."
            ) from exc
        if self._version != self.TARGET_VERSION:
            raise CaptureBackendError(
                "The built-in backend targets minestudio==1.1.6; found "
                + self._version + ". Use that version or provide backend_factory."
            )
        try:
            from minestudio.utils import get_mine_studio_dir
            from minestudio.simulator.minerl.herobraine.env_specs.human_survival_specs import (
                HumanSurvival,
            )
        except ImportError as exc:
            raise CaptureBackendError(
                "Could not import the MineStudio 1.1.6 runtime: " + str(exc)
            ) from exc

        engine = Path(get_mine_studio_dir()) / "engine/build/libs/mcprec-6.13.jar"
        if not engine.is_file():
            raise CaptureBackendError(
                "MineStudio's mcprec-6.13 engine is missing: " + str(engine)
                + ". Complete MineStudio engine setup before batch capture."
            )

        # load_filename is consumed by HumanSurvival.create_agent_start().
        # Its XML handler inserts the path literally, hence escape XML text.
        # Keep RGB scanlines aligned for MineStudio's native readback.
        # A width of 854 crashes the renderer. Drop padding in _observation.
        render_width = (self.config.render_width + 3) // 4 * 4
        spec = HumanSurvival(
            load_filename=escape(str(archive_path)),
            resolution=(render_width, self.config.render_height),
            fov_range=[self.config.fov, self.config.fov],
            gamma_range=[2.0, 2.0],
            guiscale_range=[1, 1],
            cursor_size_range=[16, 16],
            inventory={},
        )
        # HumanSurvival(..., frameskip=1) would be silently ignored by EnvSpec
        # in 1.1.6. One backend step means one env.step call, not inferred ticks.
        env = spec.make()
        try:
            env.seed(int(self.config.seed))
        except BaseException:
            env.close()
            raise
        return env

    def _ensure_environment(self) -> None:
        if self._closed:
            raise CaptureBackendError("This backend has been closed.")
        if self._env is not None:
            return
        try:
            archive_path = self._prepare_world_archive()
            self._env = self._make_environment(archive_path)
        except BaseException:
            if self._temporary is not None:
                self._temporary.cleanup()
                self._temporary = None
            self._world_archive = None
            raise

    @staticmethod
    def _unpack_step(result: Any) -> Tuple[Mapping[str, Any], bool, Mapping[str, Any]]:
        """低层 _SingleAgentEnv.step/execute_cmd 均返回四元组。"""
        if not isinstance(result, tuple) or len(result) != 4:
            raise CaptureBackendError(
                "Expected MineStudio's low-level (obs, reward, done, info) result."
            )
        raw, _reward, done, info = result
        if not isinstance(raw, Mapping) or not isinstance(info, Mapping):
            raise CaptureBackendError("MineStudio returned invalid observation/info mappings.")
        # _MultiAgentEnv may return observation_space.sample() on socket errors.
        # Those frames must never be treated as captured RGB or real poses.
        if "error" in info:
            raise CaptureBackendError("MineStudio reported an execution error: " + str(info["error"]))
        return raw, bool(done), info

    @staticmethod
    def _pose(raw: Mapping[str, Any]) -> Pose:
        """读取 raw obs 的实际值，不用请求的位置/动作补出位姿。"""
        try:
            values = raw["player_pos"]
            pose = Pose(**{
                key: float(values[key]) for key in ("x", "y", "z", "yaw", "pitch")
            })
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise CaptureBackendError(
                "MineStudio raw obs.player_pos must provide x, y, z, yaw and pitch."
            ) from exc
        if not all(math.isfinite(value) for value in pose.to_dict().values()):
            raise CaptureBackendError("MineStudio returned a non-finite player pose.")
        return pose

    @staticmethod
    def _command_number(value: float) -> str:
        # Minecraft centers integer-looking absolute X/Z coordinates on blocks.
        # Always keep a decimal point and never emit exponent notation.
        text = format(value, ".10f").rstrip("0")
        return text + "0" if text.endswith(".") else text

    def _observation(
        self, raw: Mapping[str, Any], *, done: bool,
        executed_action: Optional[Dict[str, Any]],
    ) -> Observation:
        try:
            # The low-level POVObservation already decodes RGB at resolution;
            # copy because a later environment step must not change this frame.
            pixels = raw["pov"]
            width = self.config.render_width
            if width % 4:
                left = (pixels.shape[1] - width) // 2
                pixels = pixels[:, left:left + width]
            rgb = pixels.copy()
        except (KeyError, AttributeError) as exc:
            raise CaptureBackendError("MineStudio raw obs must include the RGB pov array.") from exc
        return Observation(
            rgb=rgb,
            pose=self._pose(raw),
            sim_step=self._sim_step,
            game_tick=None,
            # MineRL exposes one legacy done flag and no truncation reason.
            # Preserve it as terminated; do not invent a time-limit flag.
            terminated=done,
            truncated=False,
            executed_action=copy.deepcopy(executed_action),
        )

    def reset_route(
        self, route: Mapping[str, Any], *, initial_yaw: float, initial_pitch: float
    ) -> Observation:
        """重新加载世界快照，定位到路线起点，返回正式采集的第 0 帧。"""
        self._ensure_environment()
        self._route_active = False
        try:
            start = route["path_world"][0]
            x, y, z = (float(value) for value in start)
            yaw, pitch = float(initial_yaw), float(initial_pitch)
            if not all(math.isfinite(value) for value in (x, y, z, yaw, pitch)):
                raise ValueError("initial pose must be finite")
        except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
            raise CaptureBackendError("Route must provide a starting XYZ in path_world[0].") from exc

        # EnvSpec.reset reconstructs LoadWorldAgentStart with the same archive.
        # The engine loads its own extracted copy; source world/ stays untouched.
        self._env.reset()
        commands = [
            "/time set " + str(self.config.time_of_day),
            "/weather " + self.config.weather,
            "/gamerule doDaylightCycle false",
            "/gamerule doWeatherCycle false",
            "/gamerule doMobSpawning false",
            "/tp @p " + " ".join(self._command_number(value) for value in (x, y, z, yaw, pitch)),
        ]
        for command in commands:
            raw, done, _info = self._unpack_step(self._env.execute_cmd(command))
            if done:
                raise CaptureBackendError("The environment ended during initialization: " + command)
        for _ in range(self.config.warmup_steps):
            raw, done, _info = self._unpack_step(self._env.step(self._env.action_space.no_op()))
            if done:
                raise CaptureBackendError("The environment ended during route warmup.")
        self._sim_step = 0
        observation = self._observation(raw, done=False, executed_action=None)
        pose = observation.pose
        horizontal_error = math.hypot(pose.x - x, pose.z - z)
        height_error = abs(pose.y - y)
        yaw_error = abs((pose.yaw - yaw + 180.0) % 360.0 - 180.0)
        pitch_error = abs(pose.pitch - pitch)
        if (
            horizontal_error > self.config.arrival_radius
            or height_error > self.config.height_tolerance
            or yaw_error > 1e-3
            or pitch_error > 1e-3
        ):
            raise CaptureBackendError(
                "The route initialization command did not establish the requested pose "
                "(XZ error={:.6g}, Y error={:.6g}, yaw error={:.6g}, pitch error={:.6g}). "
                "Check command permissions in the loaded save and whether world/chunks "
                "finished loading. The observation contains the actual engine pose."
                .format(horizontal_error, height_error, yaw_error, pitch_error)
            )
        self._route_active = True
        return observation

    def step(self, action: Mapping[str, Any]) -> Observation:
        """执行一个完整 env 动作，返回产生于该动作之后的 RGB 和位姿。"""
        if self._closed:
            raise CaptureBackendError("This backend has been closed.")
        if not self._route_active or self._env is None:
            raise CaptureBackendError("Call reset_route before taking capture steps.")
        if action.get("chat", ""):
            raise CaptureBackendError("Chat/teleport commands are only allowed during route initialization.")
        # Filling all omitted controls with no-op avoids carrying a held key
        # from the previous action. Keep the actual full action in the trace.
        executed = copy.deepcopy(dict(self._env.action_space.no_op()))
        unknown = set(action) - set(executed)
        if unknown:
            raise CaptureBackendError("Unknown env action controls: " + ", ".join(sorted(map(str, unknown))))
        executed.update(copy.deepcopy(dict(action)))
        try:
            raw, done, _info = self._unpack_step(self._env.step(copy.deepcopy(executed)))
            self._sim_step += 1
            observation = self._observation(raw, done=done, executed_action=executed)
        except BaseException:
            # After an interrupted or unreadable transition, a fresh reset is
            # needed. Continuing would hide an unrecorded environment step.
            self._route_active = False
            raise
        if done:
            self._route_active = False
        return observation

    def describe(self) -> Dict[str, Any]:
        """可直接存入采集清单的后端设置；不触发依赖导入或启动。"""
        return {
            "name": "MineStudioBackend",
            "target_minestudio_version": self.TARGET_VERSION,
            "minestudio_version": self._version,
            "engine": "mcprec-6.13",
            "world_source": str(self.config.world_dir),
            "world_loader": "HumanSurvival(load_filename=private_world_zip)",
            "world_archive_first_entry": "./saves/" + self.WORLD_NAME + "/",
            "world_copy_policy": "private snapshot; reload for each route; never overwrite source",
            "action_type": "env",
            "rgb_source": "raw_obs.pov",
            "pose_source": "raw_obs.player_pos.{x,y,z,yaw,pitch}",
            "render_size": [self.config.render_width, self.config.render_height],
            "fov": self.config.fov,
            "gamma": 2.0,
            "seed": self.config.seed,
            "warmup_steps": self.config.warmup_steps,
            "time_of_day": self.config.time_of_day,
            "weather": self.config.weather,
            "gamerules": {
                "doDaylightCycle": False,
                "doWeatherCycle": False,
                "doMobSpawning": False,
            },
            "sim_step_unit": "one env.step call; initialization and warmup excluded",
            "ticks_per_step": None,
            "game_tick_source": None,
            "legacy_done_mapping": "terminated=done; truncated=False; no reason provided by MineRL",
        }

    def close(self) -> None:
        """关闭游戏后清理私有快照；可重复调用。"""
        if self._closed:
            return
        self._closed = True
        self._route_active = False
        env, self._env = self._env, None
        try:
            if env is not None:
                env.close()
        finally:
            if self._temporary is not None:
                self._temporary.cleanup()
                self._temporary = None
            self._world_archive = None


def create_backend(config: CaptureConfig) -> CaptureBackend:
    """创建内置后端，或调用 module:callable(config) 自定义工厂。"""
    if not config.backend_factory:
        return MineStudioBackend(config)
    source = config.backend_factory
    module_name, separator, attribute = source.partition(":")
    if not separator or not module_name or not attribute or ":" in attribute:
        raise CaptureBackendError("backend_factory must use module:callable syntax.")
    try:
        factory: Any = importlib.import_module(module_name)
        for part in attribute.split("."):
            factory = getattr(factory, part)
        if not callable(factory):
            raise TypeError("factory is not callable")
        backend = factory(config)
    except Exception as exc:
        raise CaptureBackendError("Could not create backend from " + source + ": " + str(exc)) from exc
    missing = [name for name in ("reset_route", "step", "describe", "close") if not callable(getattr(backend, name, None))]
    if missing:
        raise CaptureBackendError("Custom backend is missing methods: " + ", ".join(missing))
    return backend
