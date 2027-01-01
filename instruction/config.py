"""Instruction 生成模块的配置。

默认目录关系::

    map_dir/
    ├── manifest.json
    └── routes/batch_XXXXXX/
        ├── routes.json
        └── instructions/instructions.json

map_dir 相对构造配置时的工作目录解析。显式传入的其他相对路径
统一相对 map_dir 解析；默认模板使用本文件同目录的 templates.json。

默认选取最近的完整路线批次，兼容旧版目录。构造配置时不读取路线内容或创建输出目录。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from os import PathLike
from pathlib import Path
from secrets import randbits
from typing import Any, Dict, Optional, Union

from common.camera_defaults import DEFAULT_VERTICAL_FOV
from common.route_batches import route_inputs


__all__ = ["InstructionConfig", "WORDING_SETS"]

WORDING_SETS = ("classic", "expanded")

PathInput = Union[str, PathLike[str]]

GRANULARITIES = ("anchor", "natural")


def resolve_granularity(value: str) -> str:
    """New requests use two modes. Old commands still select the second mode."""
    if value == "decision":
        return "natural"
    if value not in GRANULARITIES:
        raise ValueError("granularity must be anchor or natural")
    return value


VISIBILITY_DEFAULTS = dict(landmark_max_distance=24, visibility_lookahead=16,
                           visibility_sample_step=1, min_visible_ratio=0.25,
                           min_visible_distance=3, width=640, height=360, pitch=0.0,
                           vertical_fov=DEFAULT_VERTICAL_FOV)

# Probability at eligible decisions and minimum road comparisons per route.
ROAD_PRESETS = {"easy": (0.0, 0), "medium": (0.3, 1), "hard": (0.7, 2)}
ROAD_DEFAULTS = dict(instruction_difficulty=None, road_relation_probability=None,
                     min_road_relation_decisions=None, road_min_distance_gap=3.0,
                     road_max_landmark_distance=12.0)


def _resolve_path(
    value: Optional[PathInput], base_dir: Path, default: PathInput
) -> Path:
    """展开默认值与用户目录，并返回绝对路径；路径不要求已经存在。"""
    path = Path(default if value is None else value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


@dataclass
class InstructionConfig:
    """单批指令生成配置。

    路径字段在构造后统一保存为绝对 Path 对象。

    seed=None 时生成一次 32 位非负整数，并保存在当前实例中。
    显式指定的种子（包括 0）保持不变。每条路线和每个 variant 的
    独立随机状态由后续语言生成模块根据这个基础种子派生。

    num_variants 是每条路线生成的英文版本数，默认 1，版本从 0 编号。
    granularity 默认为 anchor，每个锚点区间一句。natural 按路形和上下文组织指令。
    combine_probability 仅控制缺少区间信息的旧数据中相邻事件的组合概率。
    instruction_difficulty 省略时沿用原有措辞。指定难度时可分别覆盖空间关系概率与最低次数。
    """

    map_dir: PathInput
    routes_path: Optional[PathInput] = None
    manifest_path: Optional[PathInput] = None
    templates_path: Optional[PathInput] = None
    output_dir: Optional[PathInput] = None
    seed: Optional[int] = None
    num_variants: int = 1
    combine_probability: float = 0.5
    return_to_start: bool = False
    obstacle_hint: str = "off"
    hint_probability: float = 0.5
    granularity: str = "anchor"
    landmark_mode: str = "auto"
    visibility: Optional[Dict[str, Any]] = None
    instruction_difficulty: Optional[str] = None
    road_relation_probability: Optional[float] = None
    min_road_relation_decisions: Optional[int] = None
    road_min_distance_gap: float = ROAD_DEFAULTS["road_min_distance_gap"]
    road_max_landmark_distance: float = ROAD_DEFAULTS["road_max_landmark_distance"]
    interaction_hint: str = "explicit"
    ordinal_mode: Optional[str] = None  # Inherit the world plan unless explicitly checked.
    road_choice_version: int = 2  # v1 is for replaying batches saved before main-road filtering.
    spur_turn_version: int = 2  # v1 predates destination paths and uses the junction shape.
    connector_turn_version: int = 2  # v1 replay keeps the old unsplit entrance edges.
    variant_version: int = 2  # v1 replay allows repeated final text without a retry.
    feature_version: int = 2  # v1 replay checks the building as a whole.
    wording_set: str = "classic"
    wording_version: int = 2  # Only v1 replay renders grade cues from archived paths.
    count_prompt_version: int = 2  # v1 replay announces the ordinal at the target only.
    endpoint_version: int = 2  # v1 predates entrance and walkway boundary cues.

    def __post_init__(self) -> None:
        if type(self.count_prompt_version) is not int or self.count_prompt_version not in (1, 2):
            raise ValueError("invalid count_prompt_version")
        if type(self.wording_version) is not int or self.wording_version not in (1, 2):
            raise ValueError("invalid wording_version")
        if self.wording_set not in WORDING_SETS:
            raise ValueError(f"wording_set must be one of {WORDING_SETS}")
        map_dir = Path(self.map_dir).expanduser().resolve()
        self.map_dir = map_dir
        self.routes_path, instructions = route_inputs(map_dir, self.routes_path)
        self.manifest_path = _resolve_path(
            self.manifest_path, map_dir, "manifest.json"
        )
        self.templates_path = _resolve_path(
            self.templates_path,
            map_dir,
            Path(__file__).resolve().with_name("templates.json"),
        )
        self.output_dir = _resolve_path(self.output_dir, map_dir, instructions)

        if self.seed is None:
            self.seed = randbits(32)
        if self.obstacle_hint not in ("off", "on", "mixed"):
            raise ValueError("obstacle_hint must be off, on or mixed")
        if self.interaction_hint not in ("explicit", "partial", "off", "mixed"):
            raise ValueError("interaction_hint must be explicit, partial, off or mixed")
        if type(self.hint_probability) not in (int, float) or not 0 <= self.hint_probability <= 1:
            raise ValueError("hint_probability must be between 0 and 1")
        self.granularity = resolve_granularity(self.granularity)
        if self.ordinal_mode not in (None, "off", "on"):
            raise ValueError("ordinal_mode must be on or off")
        if self.landmark_mode not in ("auto", "voxel", "semantic", "legacy"):
            raise ValueError("invalid landmark_mode")
        self._resolve_road_options()
        if self.visibility is not None and not isinstance(self.visibility, dict):
            raise ValueError("visibility must be a dictionary")
        v = self.visibility = {**VISIBILITY_DEFAULTS, **(self.visibility or {})}
        if (v.keys() != VISIBILITY_DEFAULTS.keys()
                or any(type(x) not in (int, float) or not isfinite(x) for x in v.values())
                or any(type(v[k]) is not int or v[k] < 1 for k in ("width", "height", "visibility_sample_step"))
                or min(v["landmark_max_distance"], v["visibility_lookahead"], v["min_visible_distance"]) <= 0
                or not 0 < v["min_visible_ratio"] <= 1 or not -90 <= v["pitch"] <= 90
                or not 0 < v["vertical_fov"] < 180):
            raise ValueError("invalid visibility settings")

    def _resolve_road_options(self) -> None:
        if type(self.endpoint_version) is not int or self.endpoint_version not in (1, 2):
            raise ValueError("unsupported endpoint_version")
        if type(self.feature_version) is not int or self.feature_version not in (1, 2):
            raise ValueError("unsupported feature_version")
        if type(self.variant_version) is not int or self.variant_version not in (1, 2):
            raise ValueError("unsupported variant_version")
        if type(self.connector_turn_version) is not int or self.connector_turn_version not in (1, 2):
            raise ValueError("unsupported connector_turn_version")
        if type(self.spur_turn_version) is not int or self.spur_turn_version not in (1, 2):
            raise ValueError("unsupported spur_turn_version")
        if type(self.road_choice_version) is not int or self.road_choice_version not in (1, 2):
            raise ValueError("unsupported road_choice_version")
        if self.instruction_difficulty is None and (
                self.road_relation_probability is not None or self.min_road_relation_decisions is not None):
            self.instruction_difficulty = "easy"
        if self.instruction_difficulty is not None:
            if not isinstance(self.instruction_difficulty, str) or self.instruction_difficulty not in ROAD_PRESETS:
                raise ValueError("instruction_difficulty must be easy, medium or hard")
            probability, minimum = ROAD_PRESETS[self.instruction_difficulty]
            if self.road_relation_probability is None:
                self.road_relation_probability = probability
            if self.min_road_relation_decisions is None:
                self.min_road_relation_decisions = minimum
            p, n = self.road_relation_probability, self.min_road_relation_decisions
            if type(p) not in (int, float) or not 0 <= p <= 1:
                raise ValueError("road_relation_probability must be between 0 and 1")
            if type(n) is not int or n < 0:
                raise ValueError("min_road_relation_decisions must be a nonnegative integer")
        gap, distance = self.road_min_distance_gap, self.road_max_landmark_distance
        if type(gap) not in (int, float) or not isfinite(gap) or gap < 0:
            raise ValueError("road_min_distance_gap must be finite and nonnegative")
        if type(distance) not in (int, float) or not isfinite(distance) or distance <= 0:
            raise ValueError("road_max_landmark_distance must be finite and positive")

    @classmethod
    def from_map_dir(
        cls, map_dir: PathInput, **kwargs: Any
    ) -> InstructionConfig:
        """从地图目录构造配置，其余参数与直接构造相同。

        示例::

            config = InstructionConfig.from_map_dir(
                "dataset/.staging/maps/map_42",
                num_variants=3,
                seed=42,
            )

        本方法只建立路径约定，不读取 manifest.json 或路线文件。
        """
        return cls(map_dir=map_dir, **kwargs)

    @property
    def output_path(self) -> Path:
        """往返指令单独保存，保留已有单程指令。"""
        output_dir = self.output_dir
        if output_dir is None:
            output_dir = Path(self.map_dir) / "instructions"
        return Path(output_dir) / ("return_to_start.json" if self.return_to_start else "instructions.json")

    def to_dict(self) -> Dict[str, Any]:
        """返回可直接写入 JSON 的生效配置。

        保存绝对路径与实际种子，可用 InstructionConfig(**data) 恢复。
        output_path 由 output_dir 推导，不重复加入构造参数。
        """
        return {
            "map_dir": str(self.map_dir),
            "routes_path": str(self.routes_path),
            "manifest_path": str(self.manifest_path),
            "templates_path": str(self.templates_path),
            "output_dir": str(self.output_dir),
            "seed": self.seed,
            "num_variants": self.num_variants,
            "combine_probability": self.combine_probability,
            "granularity": self.granularity,
            "landmark_mode": self.landmark_mode,
            **({"ordinal_mode": self.ordinal_mode} if self.ordinal_mode is not None else {}),
            "visibility": dict(self.visibility),
            "spur_turn_version": self.spur_turn_version,
            "endpoint_version": self.endpoint_version,
            "connector_turn_version": self.connector_turn_version,
            "variant_version": self.variant_version,
            "feature_version": self.feature_version,
            **({"wording_set": self.wording_set} if self.wording_set != "classic" else {}),
            **({"wording_version": self.wording_version}
               if self.wording_set == "expanded" and self.wording_version != 1 else {}),
            **({"road_choice_version": self.road_choice_version} if self.instruction_difficulty else {}),
            **{key: getattr(self, key) for key, default in ROAD_DEFAULTS.items()
               if self.instruction_difficulty is not None or getattr(self, key) != default},
            **({"return_to_start": True} if self.return_to_start else {}),
            **({"obstacle_hint": self.obstacle_hint, "hint_probability": self.hint_probability}
               if self.obstacle_hint != "off" or self.hint_probability != 0.5 else {}),
            **({"interaction_hint": self.interaction_hint} if self.interaction_hint != "explicit" else {}),
        }
