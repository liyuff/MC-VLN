"""采集后端、控制器和记录器共用的数据类型。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class Pose:
    """玩家脚部世界坐标；yaw/pitch 单位为度，采用 Minecraft 约定。"""

    x: float
    y: float
    z: float
    yaw: float
    pitch: float

    @property
    def position(self) -> Tuple[float, float, float]:
        return self.x, self.y, self.z

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)


@dataclass(frozen=True)
class Observation:
    """同一次环境推进返回的原始 RGB 和真实位姿。

    sim_step 从每条路线正式采集的初始观测 0 开始，不含加载与预热步骤。
    executed_action 是产生本观测的实际环境动作；初始观测为 None。
    game_tick 仅在后端明确提供时填写，不从墙钟时间推测。
    """

    rgb: Any
    pose: Pose
    sim_step: int
    game_tick: Optional[int] = None
    terminated: bool = False
    truncated: bool = False
    executed_action: Optional[Dict[str, Any]] = None
    # Current scoreboard phases keyed by dynamic obstacle ID, supplied by the backend.
    dynamic_phases: Optional[Dict[str, int]] = None
