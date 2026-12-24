"""逐帧写入 RGB、真实位姿和实际动作，不缓存整条轨迹。

观测 frame_t 执行 action_t 后得到 frame_{t+1}。完整轨迹包含 T 条动作
和 T+1 条观测，不为初始观测插入占位动作。输出目录必须尚不存在。
图像只接受 RGB 的 uint8 数组或 RGB PIL 图像，Pillow 在保存时才导入。
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Mapping, Optional, TextIO, Union

from .models import Observation


__all__ = ["EpisodeRecorder"]


def _json_value(value: Any) -> Any:
    """支持环境动作中的 numpy 数组/标量，同时保持导入阶段轻量。"""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "tolist"):
        return _json_value(value.tolist())
    if hasattr(value, "item"):
        return _json_value(value.item())
    raise TypeError("Unsupported JSON value: " + type(value).__name__)


def _json_text(value: Any, *, indent: Optional[int] = None) -> str:
    return json.dumps(_json_value(value), ensure_ascii=False, allow_nan=False, indent=indent) + "\n"


def _atomic_json(path: Path, value: Any) -> None:
    text = _json_text(value, indent=2)
    temporary = None
    try:
        with NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=str(path.parent),
            prefix="." + path.name + ".", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class EpisodeRecorder:
    """一条路线的流式记录器。

    metadata 保存独立副本；status、计数和文件路径等保留字段由记录器
    填写。正常调用 start -> append 多次 -> finish -> close；也支持 with。
    未调用 finish 就离开上下文或 close，会将本次采集记为 aborted。
    同一状态重复 finish 是幂等的，第一次保存的 reason/alignment 保留。
    """

    def __init__(self, output_dir: Union[str, Path], metadata: Mapping[str, Any]) -> None:
        # 先序列化元信息，避免不支持的数据类型导致创建半成品目录。
        self.metadata: Dict[str, Any] = json.loads(_json_text(deepcopy(metadata)))
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.capture_path = self.output_dir / "capture.json"
        self.num_frames = 0
        self.num_actions = 0
        self._closed = False
        self._finished = False
        self._status: Optional[str] = None
        self._failure: Optional[str] = None
        self._states: Optional[TextIO] = None
        self._actions: Optional[TextIO] = None
        self.output_dir.mkdir(parents=True, exist_ok=False)
        try:
            (self.output_dir / "frames").mkdir()
            self._states = (self.output_dir / "states.jsonl").open("x", encoding="utf-8", newline="\n")
            self._actions = (self.output_dir / "actions.jsonl").open("x", encoding="utf-8", newline="\n")
            _atomic_json(self.capture_path, self._summary("recording", None, None))
        except BaseException:
            self._close_streams()
            raise

    def _summary(self, status: str, reason: Optional[str], alignment: Any) -> Dict[str, Any]:
        return {
            **deepcopy(self.metadata),
            "schema_version": 1,
            "status": status,
            "reason": reason,
            "num_frames": self.num_frames,
            "num_actions": self.num_actions,
            "frames_dir": "frames",
            "states_path": "states.jsonl",
            "actions_path": "actions.jsonl",
            "transition_convention": "frame_t -- action_t --> frame_t+1",
            "alignment_path": "alignment.json" if alignment is not None else None,
        }

    def _ensure_writable(self) -> None:
        if self._closed or self._finished:
            raise RuntimeError("The episode recorder is already closed or finalized.")
        if self._failure is not None:
            raise RuntimeError("The episode recorder has failed: " + self._failure)

    @staticmethod
    def _save_rgb(rgb: Any, destination: Path) -> None:
        try:
            from PIL import Image
        except ImportError as error:
            raise ImportError("Saving capture frames requires Pillow.") from error
        if isinstance(rgb, Image.Image):
            if rgb.mode != "RGB":
                raise ValueError("A PIL frame must have mode RGB.")
            image = rgb
        else:
            shape = getattr(rgb, "shape", ())
            dtype = getattr(getattr(rgb, "dtype", None), "name", None)
            if len(shape) != 3 or shape[2] != 3 or shape[0] < 1 or shape[1] < 1 or dtype != "uint8":
                raise ValueError("A frame must be an HxWx3 uint8 RGB array.")
            image = Image.fromarray(rgb)
        temporary = None
        try:
            with NamedTemporaryFile(dir=str(destination.parent), prefix=".frame.", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
            image.save(temporary, format="PNG")
            os.replace(str(temporary), str(destination))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _record(
        self, observation: Observation, progress: Mapping[str, Any],
        action: Optional[Mapping[str, Any]], repeat: int,
    ) -> int:
        frame_id = self.num_frames
        if observation.sim_step != frame_id:
            raise ValueError("Observation sim_step must equal the next frame_id: {}.".format(frame_id))
        image_path = "frames/{:06d}.png".format(frame_id)
        state = {
            "frame_id": frame_id,
            "image_path": image_path,
            "pose": observation.pose.to_dict(),
            "sim_step": observation.sim_step,
            "game_tick": observation.game_tick,
            "terminated": observation.terminated,
            "truncated": observation.truncated,
            "progress": progress,
        }
        if getattr(observation, "dynamic_phases", None) is not None:
            state["dynamic_phases"] = observation.dynamic_phases
        # JSON 转换先完成，避免写完图片后才发现进度或动作不能序列化。
        state_text = _json_text(state)
        action_text = None
        if action is not None:
            action_text = _json_text({
                "step_id": self.num_actions,
                "from_frame_id": frame_id - 1,
                "to_frame_id": frame_id,
                "action": action,
                "repeat": repeat,
            })
        assert self._states is not None and self._actions is not None
        states_offset, actions_offset = self._states.tell(), self._actions.tell()
        frame_path = self.output_dir / image_path
        try:
            self._save_rgb(observation.rgb, frame_path)
            self._states.write(state_text)
            if action_text is not None:
                self._actions.write(action_text)
            self._states.flush()
            self._actions.flush()
        except BaseException:
            # 仅回退本次尚未提交的写入；之前已提交的观测和动作保持不变。
            for stream, offset in ((self._states, states_offset), (self._actions, actions_offset)):
                try:
                    stream.seek(offset)
                    stream.truncate()
                    stream.flush()
                except (OSError, ValueError):
                    pass
            frame_path.unlink(missing_ok=True)
            raise
        self.num_frames += 1
        if action_text is not None:
            self.num_actions += 1
        return frame_id

    def start(self, observation: Observation, progress: Mapping[str, Any]) -> int:
        """保存初始化完成后的首个观测；没有虚构的初始动作。"""
        self._ensure_writable()
        try:
            if self.num_frames:
                raise RuntimeError("start() may only be called once.")
            if observation.executed_action is not None:
                raise ValueError("The initial observation must have executed_action=None.")
            return self._record(observation, progress, None, 1)
        except BaseException as error:
            self._failure = "{}: {}".format(type(error).__name__, error)
            raise

    def append(
        self, action: Mapping[str, Any], observation: Observation,
        progress: Mapping[str, Any], *, repeat: int = 1,
    ) -> int:
        """保存 action_t 与执行后的观测，返回新 frame_id。

        repeat 表示此动作对应的环境 step 调用次数，当前采集器固定为 1；
        它不是 Minecraft 游戏 tick 数。game_tick 仅保存后端明确提供的值。
        """
        self._ensure_writable()
        try:
            if not self.num_frames:
                raise RuntimeError("Call start() before appending transitions.")
            if not isinstance(repeat, int) or isinstance(repeat, bool) or repeat < 1:
                raise ValueError("repeat must be a positive integer.")
            if observation.executed_action is None:
                raise ValueError("A step observation must include its executed_action.")
            if _json_value(action) != _json_value(observation.executed_action):
                raise ValueError("The recorded action must equal the backend's executed_action.")
            return self._record(observation, progress, action, repeat)
        except BaseException as error:
            self._failure = "{}: {}".format(type(error).__name__, error)
            raise

    def finish(
        self, status: str = "completed", reason: Optional[str] = None, alignment: Any = None,
    ) -> Path:
        """原子保存最终元信息；状态由运行器根据实际退出原因决定。"""
        if self._finished:
            if status != self._status:
                raise RuntimeError("The episode has already been finalized as " + str(self._status))
            return self.capture_path
        if self._closed:
            raise RuntimeError("The episode recorder is closed.")
        if not isinstance(status, str) or not status or status == "recording":
            raise ValueError("finish() requires a final status.")
        if status == "completed" and (
            self._failure is not None or not self.num_frames or self.num_frames != self.num_actions + 1
        ):
            raise RuntimeError("An incomplete or failed recording cannot be marked completed.")
        for stream in (self._states, self._actions):
            if stream is not None:
                stream.flush()
        if alignment is not None:
            _atomic_json(self.output_dir / "alignment.json", alignment)
        _atomic_json(self.capture_path, self._summary(status, reason or self._failure, alignment))
        self._finished, self._status = True, status
        return self.capture_path

    def _close_streams(self) -> None:
        try:
            if self._states is not None:
                self._states.close()
        finally:
            if self._actions is not None:
                self._actions.close()
            self._closed = True

    def close(self) -> None:
        """关闭流；未经显式 finish 的采集记为 aborted。"""
        if self._closed:
            return
        try:
            if not self._finished:
                self.finish("aborted", self._failure or "Recorder closed before finish().")
        finally:
            self._close_streams()

    def __enter__(self) -> EpisodeRecorder:
        self._ensure_writable()
        return self

    def __exit__(self, error_type: Any, error: Any, traceback: Any) -> bool:
        if error is not None and not self._finished:
            self._failure = "{}: {}".format(error_type.__name__, error)
        try:
            self.close()
        except BaseException:
            if error is None:
                raise
            # 不用保存/关闭时的次级错误遮盖采集过程中最初的异常。
        return False
