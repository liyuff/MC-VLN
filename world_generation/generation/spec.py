"""Validated map request shared by the CLI and Python callers."""

import argparse
import json
import random
import secrets
from dataclasses import dataclass, field, fields
from pathlib import Path

from catalog import DEFAULT_REVIEW
from utils.config import DATASET_ROOT, DEFAULT_OUTPUT
from obstacles import MODES, DEFAULT_NODE_GAP, DEFAULT_SPACING, validate_settings
from trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE
from .block_registry import blocks_motion
from .ground import SOIL
from .interactions import KINDS, REMOTE, SIDES, parse_types
from dynamic_types import parse_dynamic
from .rotator import FORBIDDEN, format_block_state, parse_block_state

MIN_BORDER_MARGIN = 4
DEFAULT_SELECTION = DEFAULT_REVIEW
STYLES = ("desert", "plains", "snowy", "taiga")
THEMES = ("single_style", "frontier_abandoned", "landmark_expedition")
MAX_DIAGONAL_ROADS = 12
TOPOLOGIES = ("plaza_grid", "multi_cluster")
DISTRICT_LAYOUTS = ("rural_west", "rural_east", "rural_north", "rural_south", "rural_center", "urban_center")


def canonical_style(name):
    """Keep the legacy input spelling out of the set of sampled world styles."""
    return "plains" if name == "savanna" else name


@dataclass
class WorldSpec:
    output_dir: Path | None = None
    library: Path = DEFAULT_OUTPUT
    seed: int | None = None
    topology: str = "plaza_grid"
    theme: str = "single_style"
    style: str | None = None
    building_count: int = 60
    quota: dict = field(default_factory=dict)
    surface_y: int = 4
    road_block: str = "minecraft:smooth_stone"
    border_margin: int = MIN_BORDER_MARGIN
    safe_lava: bool = False
    overwrite: bool = False
    district_layout: str = "auto"
    obstacle_mode: str = "none"
    obstacle_density: float = 1.0
    obstacle_min_spacing: int = DEFAULT_SPACING
    obstacle_min_anchor_distance: int = DEFAULT_NODE_GAP
    building_gap: int = 4
    road_geometry: str = "orthogonal"
    template_selection: Path | None = None
    all_templates: bool = False
    max_diagonal_roads: int = MAX_DIAGONAL_ROADS
    template_reuse: float | None = None
    interaction_types: tuple[str, ...] = ()
    button_side: str = "random"
    interaction_mode: str | None = None
    max_trigger_distance: int = DEFAULT_MAX_TRIGGER_DISTANCE
    environment: str = "auto"
    dynamic_types: tuple[str, ...] = ()
    ordinal_mode: str = "off"
    ordinal_template: str | None = None
    ordinal_count: int | None = None
    block_layout: str = "regular"
    terrain: str = "flat"
    landmark_set: str = "classic"
    junction_mode: str = "standard"
    bridge_mode: str = "off"

    def __post_init__(self):
        self.style = canonical_style(self.style)
        self.dynamic_types = parse_dynamic(self.dynamic_types)
        if self.environment not in ("auto", "legacy", *SOIL):
            raise ValueError("invalid environment")
        if self.interaction_mode not in (None, "on", "off"):
            raise ValueError("interaction_mode must be on or off")
        if self.interaction_mode == "off":
            self.interaction_types = ()
            self.button_side = "random"
        else:
            self.interaction_types = parse_types(self.interaction_types)
            if self.interaction_mode == "on" and not self.interaction_types:
                self.interaction_types = KINDS
        if not set(REMOTE).isdisjoint(self.interaction_types):
            if type(self.max_trigger_distance) is not int or self.max_trigger_distance < MIN_TRIGGER_DISTANCE:
                raise ValueError(f"max_trigger_distance must be an integer >= {MIN_TRIGGER_DISTANCE}")
        if self.button_side not in SIDES:
            raise ValueError("invalid button_side")
        if self.button_side != "random" and "button" not in self.interaction_types:
            raise ValueError("button_side requires button in interaction_types")
        validate_settings(self.obstacle_mode, self.obstacle_density,
                          self.obstacle_min_spacing, self.obstacle_min_anchor_distance)
        self.library = Path(self.library).resolve()
        if type(self.all_templates) is not bool:
            raise ValueError("all_templates must be a boolean")
        if self.template_selection is not None:
            if self.all_templates:
                raise ValueError("template_selection and all_templates are mutually exclusive")
            self.template_selection = Path(self.template_selection).expanduser().resolve()
        elif not self.all_templates and self.library == DEFAULT_OUTPUT.resolve():
            # An external library has its own IDs and cannot inherit this project's selection.
            self.template_selection = DEFAULT_SELECTION
        if self.ordinal_mode not in ("on", "off"):
            raise ValueError("ordinal_mode must be on or off")
        if self.ordinal_mode == "off":
            if self.ordinal_template is not None or self.ordinal_count is not None:
                raise ValueError("ordinal_template and ordinal_count require ordinal_mode=on")
        elif self.template_selection is None:
            raise ValueError("ordinal_mode=on requires a reviewed template selection with names")
        if self.ordinal_template is not None and (
                not isinstance(self.ordinal_template, str) or not self.ordinal_template.strip()):
            raise ValueError("ordinal_template must be a template ID or a reviewed name")
        if self.seed is None:
            self.seed = secrets.randbits(63)
        for key, low, high in (("seed", -(2**63), 2**63 - 1), ("building_count", 1, 60),
                               ("surface_y", 4, 200), ("border_margin", MIN_BORDER_MARGIN, None),
                               ("building_gap", 4, None), ("max_diagonal_roads", 1, MAX_DIAGONAL_ROADS)):
            value = getattr(self, key)
            if type(value) is not int or value < low or (high is not None and value > high):
                raise ValueError(f"invalid {key}: {value!r}")
        if self.theme == "mixed_style":
            raise ValueError("mixed_style is no longer supported; choose one style or omit theme")
        for key, options in (("style", (*STYLES, None)), ("topology", (*TOPOLOGIES, "auto")),
                             ("theme", (*THEMES, "auto")), ("district_layout", (*DISTRICT_LAYOUTS, "auto"))):
            if getattr(self, key) not in options:
                raise ValueError(f"invalid {key}: {getattr(self, key)!r}")
        if self.road_geometry not in ("orthogonal", "diagonal"):
            raise ValueError("invalid road_geometry")
        if self.road_geometry == "diagonal" and self.topology != "plaza_grid":
            raise ValueError("diagonal roads require plaza_grid")
        if self.template_reuse is not None and (
                self.theme != "single_style" or type(self.template_reuse) not in (int, float)
                or not 0 <= self.template_reuse <= 1):
            raise ValueError("template_reuse requires single_style and a ratio from 0 to 1")
        if self.district_layout == "auto":
            # Keep district selection independent of template sampling and placement retries.
            self.district_layout = random.Random(f"district:{self.seed}").choice(DISTRICT_LAYOUTS)
        if not isinstance(self.quota, dict) or not all(
            isinstance(k, str) and type(v) is int and v >= 0 for k, v in self.quota.items()
        ):
            raise ValueError("quota must map keywords to nonnegative integers")
        self.quota = dict(sorted(self.quota.items()))
        if "savanna" in self.quota:
            self.quota["plains"] = self.quota.get("plains", 0) + self.quota.pop("savanna")
            self.quota = dict(sorted(self.quota.items()))
        self.building_count = max(self.building_count, sum(self.quota.values()))
        if self.ordinal_mode == "on" and (
                self.building_count < 2 or (self.ordinal_count is not None and (
                    type(self.ordinal_count) is not int or not 2 <= self.ordinal_count <= self.building_count))):
            raise ValueError("ordinal_count must be between 2 and building_count")
        if self.building_count > 60:
            raise ValueError("quota exceeds the 60-building limit")
        if self.block_layout not in ("regular", "irregular", "ring"):
            raise ValueError("invalid block_layout")
        if self.block_layout != "regular" and (self.topology != "plaza_grid" or self.building_count < 26):
            raise ValueError(f"{self.block_layout} blocks require plaza_grid with at least 26 buildings")
        if self.terrain not in ("flat", "gentle", "rolling"):
            raise ValueError("invalid terrain")
        if self.landmark_set not in ("classic", "expanded"):
            raise ValueError("invalid landmark_set")
        if self.junction_mode not in ("standard", "y"):
            raise ValueError("invalid junction_mode")
        if self.junction_mode == "y" and (self.topology != "plaza_grid" or self.max_diagonal_roads < 2):
            raise ValueError("Y junctions require plaza_grid and at least two diagonal links")
        if self.bridge_mode not in ("off", "stream"):
            raise ValueError("invalid bridge_mode")
        if type(self.safe_lava) is not bool or type(self.overwrite) is not bool:
            raise ValueError("safe_lava and overwrite must be booleans")
        if self.safe_lava and self.obstacle_mode in ("lava", "gaps"):
            raise ValueError("safe_lava cannot be combined with a lava trench. Use pit for a dry gap.")
        name, props = parse_block_state(self.road_block)
        if (not blocks_motion(name, props) or name in FORBIDDEN or
                name in {"minecraft:water", "minecraft:lava", "minecraft:bubble_column",
                         "minecraft:seagrass", "minecraft:tall_seagrass", "minecraft:kelp", "minecraft:kelp_plant"}):
            raise ValueError(f"invalid road_block for a 1.16.5 road: {name}")
        self.road_block = format_block_state(name, props)
        if self.output_dir is None:
            self.output_dir = DATASET_ROOT / ".staging" / "maps" / f"map_{self.seed}"
        else:
            self.output_dir = Path(self.output_dir).expanduser().absolute()


def add_generate_args(parser):
    opts = parser.add_argument_group("世界生成参数")
    opts.add_argument("--ordinal-mode", choices=("on", "off"), default=argparse.SUPPRESS,
                      help="建筑序数开关，默认 off。on 排除普通房屋，并沿同一街道布置同模板建筑")
    opts.add_argument("--ordinal-template", default=argparse.SUPPRESS,
                      help="可选，指定重复的模板 ID 或英文名称，如 windmill")
    opts.add_argument("--ordinal-count", type=int, default=argparse.SUPPRESS,
                      help="可选，指定指令必须出现的序号，如 4 表示第四个。至少为 2")
    opts.add_argument("--environment", choices=("auto", "legacy", *SOIL), default=argparse.SUPPRESS,
                      help="地表和自然装饰默认跟随建筑风格，savanna 单独选砂土草丛，legacy 恢复旧草地")
    opts.add_argument("--seed", type=int, default=argparse.SUPPRESS,
                      help="世界种子，省略时每次随机生成，实际值写入 manifest.json")
    opts.add_argument("--topology", choices=(*TOPOLOGIES, "auto"), default=argparse.SUPPRESS,
                      help="默认 plaza_grid（网格），可选 multi_cluster（多聚落）或 auto（按种子选择）")
    opts.add_argument("--block-layout", choices=("regular", "irregular", "ring"), default=argparse.SUPPRESS,
                      help="irregular 错开部分路口并改变街区宽度，ring 使用环路和连接道路，需至少 26 栋建筑")
    opts.add_argument("--terrain", choices=("flat", "gentle", "rolling"), default=argparse.SUPPRESS,
                      help="flat 保留平地，gentle 使用缓坡，rolling 沿路形成起伏")
    opts.add_argument("--landmark-set", choices=("classic", "expanded"), default=argparse.SUPPRESS,
                      help="classic 保留原版，expanded 加入扩展地标")
    opts.add_argument("--junction-mode", choices=("standard", "y"), default=argparse.SUPPRESS,
                      help="y 增加左右各 45 度的 Y 形分叉")
    opts.add_argument("--bridge-mode", choices=("off", "stream"), default=argparse.SUPPRESS,
                      help="stream 增加跨水桥梁，默认关闭")
    opts.add_argument("--theme", choices=(*THEMES, "auto"), default=argparse.SUPPRESS,
                      help="选择普通、废弃建筑或地标模式，所有模式均使用单一建筑风格")
    opts.add_argument("--style", type=canonical_style, choices=STYLES, default=argparse.SUPPRESS,
                      help="平原（plains）、沙漠、雪地或针叶林。平原合并原平原和热带草原模板，省略时按种子和配额选择")
    selection = opts.add_mutually_exclusive_group()
    selection.add_argument("--template-selection", type=Path, default=argparse.SUPPRESS,
                           help="指定含 keep 和可选 names 的 JSON 清单，内置模板库默认使用 recognizable.json")
    selection.add_argument("--all-templates", action="store_true", default=argparse.SUPPRESS,
                           help="使用当前库的全部可用模板及其原名，不读取自定义名称清单")
    opts.add_argument("--road-geometry", choices=("orthogonal", "diagonal"), default=argparse.SUPPRESS,
                      help="道路布局，默认 orthogonal，diagonal 在 plaza_grid 中加入 45 度连接道路")
    opts.add_argument("--max-diagonal-roads", type=int, default=argparse.SUPPRESS,
                      help=f"斜路模式每张地图的斜路上限，1 到 {MAX_DIAGONAL_ROADS}，默认 {MAX_DIAGONAL_ROADS}")
    opts.add_argument("--border-margin", type=int, default=argparse.SUPPRESS,
                      help=f"建筑与道路外侧的最小留白，默认及下限为 {MIN_BORDER_MARGIN} 格，向外对齐到 16 格区块")
    opts.add_argument("--building-gap", type=int, default=argparse.SUPPRESS,
                      help="主体建筑占地边界之间的最小间距，默认及下限为 4 格")
    opts.add_argument("--template-reuse", type=float, default=argparse.SUPPRESS,
                      help="单风格地图的建筑模板目标复用比例。省略则沿用原始抽样方式")
    opts.add_argument("--obstacle-mode", choices=MODES, default=argparse.SUPPRESS,
                      help="默认 none。bypass 侧绕，jump 抽取实体路障、深坑或岩浆沟，mixed 交替抽取绕行和跳跃。pit 仅深坑，lava 仅岩浆沟，gaps 两种沟坑交替")
    opts.add_argument("--dynamic-types", default=argparse.SUPPRESS,
                      help="逗号分隔的动态障碍，每种放置一次，默认不启用")
    opts.add_argument("--interaction-mode", choices=("on", "off"), default=argparse.SUPPRESS,
                      help="道路交互总开关。on 启用木门、按钮和远程触发门，off 忽略类型和按钮方向")
    opts.add_argument("--interaction-types", default=argparse.SUPPRESS,
                      help="逗号分隔 wooden_door、pressure_plate、button、lever。远程门从压力板和拉杆中随机选一种")
    opts.add_argument("--max-trigger-distance", type=int, default=argparse.SUPPRESS,
                      help=f"路沿压力板或拉杆距铁门的纵向上限，按道路格数计算，至少 {MIN_TRIGGER_DISTANCE}，默认 {DEFAULT_MAX_TRIGGER_DISTANCE}")
    opts.add_argument("--button-side", choices=SIDES, default=argparse.SUPPRESS,
                      help="按钮相对接近方向的位置，默认 random，左右两侧都可选")
    opts.add_argument("--obstacle-density", type=float, default=argparse.SUPPRESS,
                      help="适格候选道路的放置比例，取值 (0, 1]，默认 1")
    opts.add_argument("--obstacle-min-spacing", type=int, default=argparse.SUPPRESS,
                      help="障碍中心之间的最小格数，默认 20，至少 15")
    opts.add_argument("--obstacle-min-anchor-distance", type=int, default=argparse.SUPPRESS,
                      help="障碍中心与任一道路节点的最小格数，默认 11，至少 9")
    opts.add_argument("--district-layout", choices=("auto", *DISTRICT_LAYOUTS), default=argparse.SUPPRESS,
                      help="城乡相对位置，默认按种子随机选择")
    for name in ("library", "output-dir", "spec", "building-count", "quota", "surface-y", "road-block"):
        kind = int if name in {"building-count", "surface-y"} else str
        opts.add_argument("--" + name, type=kind, default=argparse.SUPPRESS)
    for name in ("safe-lava", "overwrite", "json-stdout"):
        opts.add_argument("--" + name, action="store_true", default=argparse.SUPPRESS)


def from_args(args):
    spec_fields = {f.name for f in fields(WorldSpec)}
    options = {k: v for k, v in vars(args).items() if k in spec_fields or k == "spec"}
    path = options.pop("spec", None)
    data = json.loads(Path(path).read_text(encoding="utf-8-sig")) if path else {}
    if not isinstance(data, dict):
        raise ValueError("spec must be a JSON object")
    if "quota" in options:
        options["quota"] = json.loads(options["quota"])
    if "all_templates" in options:
        data.pop("template_selection", None)
    if "template_selection" in options:
        data.pop("all_templates", None)
    data.update(options)
    unknown = data.keys() - spec_fields
    if unknown:
        raise ValueError(f"unknown spec fields: {sorted(unknown)}")
    return WorldSpec(**data)
