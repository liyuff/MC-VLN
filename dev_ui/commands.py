"""Whitelisted MC-VLN commands. Form data never supplies executable names or raw argv."""
from __future__ import annotations

from dataclasses import dataclass, field
from importlib.util import find_spec
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import sys
from typing import Callable

from api_eval.client import _endpoint
from difficulty.profiles import AXES, LEVELS, make_plan
from difficulty.path_levels import memory_options, path_limits, route_options
from difficulty.environment import environment_options
from difficulty.obstacles import obstacle_options
from route_generation.config import RouteConfig
from world_generation.obstacles import GAP_MODES

from . import batches, replay
from .runner import receipt_parser, _clean


PROJECT = Path(__file__).resolve().parents[1]
SEEDS = {"seed": "world", "route_seed": "route", "instruction_seed": "instruction"}

# Keep the registry importable without NumPy, Pillow, nbtlib or MineStudio.
_LEVELS = ["easy", "medium", "hard"]
_STYLES = ["plains", "desert", "snowy", "taiga"]
_GATES = ["wooden_door", "pressure_plate", "button", "lever"]
_DYNAMIC = ["all", "rising_pillar", "rising_gate", "pendulum", "minecart"]


def _field(key, label, kind="text", **options):
    return dict(key=key, label=label, type=kind, **options)


def _choice(key, label, choices, **options):
    return _field(key, label, "select", choices=choices, **options)


def _advanced(*fields):
    return [dict(f, advanced=True) for f in fields]


def _for_modes(modes, *fields):
    return [dict(f, when={"mode": modes}) for f in fields]


def _positive(key, label, **options):
    return _field(key, label, "float", min=0, exclusive_min=True, **options)


def _route_bound(key, label, minimum):
    # Display the CLI default without turning an empty input into an explicit flag.
    return _field(key, label, "int", min=minimum, placeholder=f"默认 {getattr(RouteConfig, key)}")


_MAP = _field("map_dir", "地图", "resource", required=True)
_BATCH = _field("batch_id", "路线批次与指令版本", "resource", required=True)
_RETURN = _field("return_to_start", "原路返回", "bool")
_DIVERSITY = _choice("route_diversity", "路线多样性", ["prefer", "off"])
_GRANULARITY = _choice("granularity", "指令粒度", ["anchor", "natural"])
_VARIANTS = _field("num_variants", "每条路线的指令数", "int", min=1, max=20, default=1)
_VARIANT = _field("variant_id", "语言变体编号", "int", min=0, default=0)
_BYPASS = _choice("bypass_side", "绕行方向", ["left", "right", "either", "random"])
_DYNAMIC_MIN = _field("min_dynamic_obstacles", "最少动态障碍", "int", min=0)
_GATE_LIMITS = [
    _field("min_interactions", "最少交互次数", "int", min=0),
    _field("max_interactions", "最多交互次数", "int", min=0),
    _field("required_interactions", "必经机关", "multi", choices=_GATES),
]
_LAYOUT = [
    _choice("block_layout", "街区布局", ["regular", "irregular", "ring"]),
    _choice("junction_mode", "路口类型", ["standard", "y"]),
    _choice("bridge_mode", "水渠石桥", ["off", "stream"]),
    _choice("landmark_set", "地标库", ["classic", "expanded"]),
]
_TOPOLOGY = _choice("topology", "道路拓扑", ["plaza_grid", "multi_cluster"])
_WORDING = _choice("wording_set", "英文句式", ["classic", "expanded"])
_WORLD_FEATURES = [
    *_LAYOUT,
    _field("dynamic_types", "动态障碍类型", "multi", choices=_DYNAMIC, hint="all 表示全部，请单独选择"),
    _choice("interaction_mode", "交互机关", ["on", "off"]),
    _field("interaction_types", "机关类型", "multi", choices=_GATES),
    _field("max_trigger_distance", "最远触发距离（格）", "int", min=2),
    _choice("button_side", "按钮方位", ["random", "left", "right"]),
    _choice("ordinal_mode", "建筑序数", ["off", "on"]),
    _field("ordinal_template", "指定模板 ID 或英文名称", when={"ordinal_mode": ["on"]}),
    _field("ordinal_count", "指定序号", "int", min=2, max=60, when={"ordinal_mode": ["on"]}),
]
_CUES = [
    _choice("obstacle_hint", "障碍提示", ["on", "off", "mixed"]),
    _choice("interaction_hint", "机关提示", ["explicit", "partial", "off", "mixed"]),
    _field("road_relation_probability", "按建筑选路概率", "float", min=0, max=1),
    _field("min_road_relation_decisions", "最少按建筑选路次数", "int", min=0),
]
_RENDER = [
    _field("gpu_render", "启用 GPU 渲染", "bool"),
    _field("xvfb", "使用 xvfb-run（Linux）", "bool"),
]
_OUTPUT = _choice("output", "输出数据集", ["dataset", "new"], default="dataset",
                  hint="dataset 使用当前数据集，new 新建暂存数据集")
_APPEND = _field("append", "追加到已有数据集", "bool", when={"output": ["dataset"]})

SCHEMAS = {
    "difficulty": dict(title="联合生成", fields=[
        _choice("difficulty", "基础难度", _LEVELS, default="medium"),
        _field("reuse_world", "复用已有地图", "bool", hint="无难度记录的地图请使用路线生成或指令生成"),
        dict(_MAP, when={"reuse_world": [True]}),
        _choice("style", "建筑风格", _STYLES),
        _field("seed", "世界种子", "seed"),
        _field("route_seed", "路线种子", "seed"),
        _field("instruction_seed", "指令种子", "seed"),
        _field("num_routes", "路线条数", "int", min=1, max=100, default=1),
        _VARIANTS,
        *[_choice(axis + "_difficulty", label + "难度", _LEVELS) for axis, label in (
            ("route", "路线"), ("instruction", "指令"), ("environment", "环境"),
            ("obstacle", "障碍"), ("memory", "记忆"))],
        *_advanced(
            _field("max_sampling_attempts", "每条路线最多采样次数", "int", min=1),
            _field("reserve_seeds", "备用世界种子", "seeds", placeholder="可选，如 95305, 95306",
                   hint="仅路线数量不足时按顺序换图。逗号或空格分隔，保留每次尝试。"),
            _DIVERSITY, _GRANULARITY, _WORDING, _TOPOLOGY,
            _choice("require_feature", "去程必经", ["fork", "bridge"],
                    hint="岔路需启用 Y 形路口并选择中等或困难路线。过桥需开启水渠石桥。"),
            _choice("obstacle_mode", "指定沟坑类型", ["pit", "lava", "gaps"]),
            _BYPASS, _DYNAMIC_MIN, *_WORLD_FEATURES, *_GATE_LIMITS, *_CUES,
            _field("min_road_relation_turns", "最少按建筑转弯次数", "int", min=0)),
    ]),
    "world_gen": dict(title="生成地图", fields=[
        _field("seed", "世界种子", "seed"),
        _field("output_name", "地图目录名", "name", hint="只填目录名，留空自动分配"),
        _choice("style", "建筑风格", _STYLES),
        _choice("theme", "主题", ["single_style", "frontier_abandoned", "landmark_expedition", "auto"]),
        _choice("topology", "道路拓扑", ["plaza_grid", "multi_cluster", "auto"]),
        _choice("environment", "地表环境", ["auto", "legacy", *_STYLES, "savanna"]),
        _field("building_count", "建筑数", "int", min=1, max=60),
        _choice("road_geometry", "道路几何", ["orthogonal", "diagonal"]),
        *_advanced(
            _choice("district_layout", "城乡布局", ["auto", "rural_west", "rural_east", "rural_north",
                                                 "rural_south", "rural_center", "urban_center"]),
            _field("building_gap", "建筑间距（格）", "int", min=4),
            _field("border_margin", "边界留白（格）", "int", min=4),
            _field("max_diagonal_roads", "最多斜路数", "int", min=1, max=12),
            _field("template_reuse", "模板复用比例", "float", min=0, max=1),
            _field("all_templates", "使用全部模板和原名", "bool"),
            _choice("obstacle_mode", "障碍类型", ["none", "bypass", "jump", "mixed", "pit", "lava", "gaps"]),
            _positive("obstacle_density", "障碍密度", max=1),
            _field("obstacle_min_spacing", "最小障碍间距（格）", "int", min=15),
            _field("obstacle_min_anchor_distance", "障碍距节点最少格数", "int", min=9),
            _field("safe_lava", "替换危险岩浆", "bool"), *_WORLD_FEATURES),
    ]),
    "world_verify": dict(title="校验地图", fields=[_MAP]),
    "route_gen": dict(title="生成路线", fields=[
        _MAP, _field("num_routes", "路线条数", "int", min=1, max=100),
        _field("seed", "路线种子", "seed"),
        _choice("route_mode", "路线模式", ["normal", "detour"]), _DIVERSITY,
        _route_bound("min_steps", "最少步数", 1),
        _route_bound("max_steps", "最多步数", 1),
        *_advanced(
            _field("min_turn_gap", "最小转弯间隔（格）", "int", min=1),
            _field("max_local_detour", "局部绕行比上限", "float", min=1),
            _route_bound("min_anchors", "最少锚点", 2),
            _route_bound("max_anchors", "最多锚点", 2),
            _field("min_diagonal_segments", "最少斜路段", "int", min=0, max=2),
            _field("max_diagonal_segments", "最多斜路段", "int", min=0, max=2),
            _field("min_obstacles", "最少障碍", "int", min=0),
            _field("max_obstacles", "最多障碍", "int", min=0), _DYNAMIC_MIN,
            _field("required_obstacles", "必经障碍", "multi", choices=["bypass", "jump"]),
            _BYPASS, *_GATE_LIMITS,
            _field("min_landmark_decisions", "最少地标转向次数", "int", min=0),
            _field("min_landmark_dependent_junctions", "最少地标消歧路口数", "int", min=0)),
    ]),
    "instruction_gen": dict(title="生成与复验指令", fields=[
        _choice("mode", "操作", ["generate", "verify"], default="generate"), _MAP, _BATCH, _RETURN,
        *_for_modes(["generate"],
            _field("seed", "指令种子", "seed"), _VARIANTS, _GRANULARITY, _WORDING,
            _choice("instruction_difficulty", "指令难度", _LEVELS),
            *_advanced(
                *_CUES, _field("road_min_distance_gap", "最小道路距离差（格）", "float", min=0),
                _positive("road_max_landmark_distance", "道路距地标上限（格）"),
                _choice("ordinal_mode", "检查地图序数设置", ["off", "on"]),
                _choice("landmark_mode", "地标模式", ["auto", "voxel", "semantic"]),
                _field("hint_probability", "混合障碍提示概率", "float", min=0, max=1),
                _field("combine_probability", "旧版句段合并概率", "float", min=0, max=1),
                _positive("landmark_max_distance", "地标距离上限（格）"),
                _positive("visibility_lookahead", "前视距离（格）"),
                _field("visibility_sample_step", "可见性采样步长", "int", min=1),
                _positive("min_visible_ratio", "最小可见比例", max=1),
                _positive("min_visible_distance", "最短连续可见距离（格）"),
                _field("visibility_width", "可见性画面宽度", "int", min=1),
                _field("visibility_height", "可见性画面高度", "int", min=1),
                _field("visibility_pitch", "相机俯仰角（度）", "float", min=-90, max=90),
                _positive("visibility_vertical_fov", "垂直视场角（度）", max=180, exclusive_max=True))),
    ]),
    "capture": dict(title="实机采集", fields=[
        _MAP, _BATCH, _field("route_ids", "采集路线", "resources", hint="留空采集整个批次"),
        _VARIANT, _RETURN, _OUTPUT, _APPEND, *_RENDER,
        *_advanced(
            _field("seed", "环境种子", "seed"),
            _field("render_width", "画面宽度", "int", min=1),
            _field("render_height", "画面高度", "int", min=1),
            _positive("fov", "垂直视场角（度）", max=180, exclusive_max=True),
            _field("time_of_day", "游戏时间", "int", min=0, max=23999),
            _choice("weather", "天气", ["clear", "rain", "thunder"]),
            _field("initial_pitch", "起始俯仰角（度）", "float", min=-90, max=90),
            _field("warmup_steps", "预热步数", "int", min=1),
            _field("max_steps", "最大步数", "int", min=1),
            _field("max_steps_without_progress", "停滞步数上限", "int", min=1),
            _positive("arrival_radius", "到达半径（格）"), _positive("height_tolerance", "高度容差（格）"),
            _positive("yaw_tolerance", "偏航角容差（度）", max=180),
            _positive("max_yaw_step", "单步偏航上限（度）", max=180),
            _positive("max_pitch_step", "单步俯仰上限（度）", max=180)),
    ]),
    "api_eval": dict(title="模型评测", fields=[
        _choice("mode", "运行方式", ["mock_replay", "mock_sim", "online"], default="mock_replay"),
        _field("episode_id", "采集样本", "resource", required=True),
        _field("output_name", "输出目录名", "name", hint="留空自动分配，已有目录不可覆盖"),
        _field("model", "模型名称", hint="在线评测必填"),
        _choice("eval_mode", "评测模式", ["daily", "benchmark"]),
        *_for_modes(["mock_sim", "online"], _field("max_calls", "最多决策次数", "int", min=1), *_RENDER),
        *_for_modes(["online"],
            _choice("memory", "模型记忆", ["none", "visual", "semantic"]),
            _positive("timeout", "请求超时（秒）", max=600),
            _field("api_url", "视觉模型接口", "url", hint="留空使用服务环境变量 MCVLN_API_URL"),
            _field("api_key", "本次密钥", "password", hint="仅本次使用，留空使用服务端密钥")),
        _field("route_width_blocks", "RAR 路宽（格）", "width", advanced=True, hint="auto 或正数"),
    ]),
    "dataset_tools": dict(title="数据集工具", fields=[
        _choice("mode", "操作", ["verify", "build", "merge"], default="verify"),
        *_for_modes(["verify"], _field("dataset_id", "待核验数据集", "resource", default="dataset", required=True)),
        *_for_modes(["build"], _field("map_dirs", "导入来源地图", "resources", required=True), _VARIANT),
        *_for_modes(["merge"], _field("dataset_ids", "待合并数据集", "resources", required=True)),
        *_for_modes(["build", "merge"], _OUTPUT),
        dict(_APPEND, when={"mode": ["build"], "output": ["dataset"]}),
    ]),
    "unittest": dict(title="单元测试", fields=[
        _field("target", "测试范围", "resource", required=True, default="all_root"),
        _field("verbose", "显示详细用例", "bool"), _field("failfast", "首次失败即停止", "bool"),
        _field("pattern", "用例名称过滤", "pattern", hint="可使用英文、数字、下划线、点、连字符和 *"),
    ]),
}


def catalog():
    return dict(commands=SCHEMAS, python=sys.executable,
                levels={level: {**route_options(level), **path_limits(level, level), **memory_options(level)}
                        for level in LEVELS},
                platform="powershell" if os.name == "nt" else "bash",
                dependencies={m: find_spec(m) is not None for m in ("numpy", "nbtlib", "PIL", "minestudio")},
                xvfb=bool(sys.platform.startswith("linux") and shutil.which("xvfb-run")),
                has_api_url=bool(os.environ.get("MCVLN_API_URL", "").strip()),
                has_api_key=bool(os.environ.get("MCVLN_API_KEY")))


def _value(f, raw):
    kind, key = f["type"], f["key"]
    bad = ValueError(f"{f['label']} ({key}) 参数无效")
    if kind == "bool":
        if type(raw) is not bool:
            raise bad
        return raw
    if kind in ("multi", "resources"):
        if kind == "multi" and isinstance(raw, str):
            raw = raw.split(",")
        if (not isinstance(raw, list) or not all(isinstance(s, str) and s and not s.startswith("-") for s in raw)
                or len(set(raw)) != len(raw) or ("all" in raw and len(raw) != 1)
                or kind == "multi" and not set(raw).issubset(f["choices"])):
            raise bad
        return raw
    if kind == "seeds":
        if isinstance(raw, str):
            raw = re.split(r"[,，\s]+", raw.strip())
        if not isinstance(raw, list) or not raw:
            raise bad
        values = [_value(dict(f, type="seed"), item) for item in raw]
        if len(set(values)) != len(values):
            raise ValueError("备用世界种子不能重复")
        return values
    if kind in ("int", "seed", "float", "width"):
        if kind == "width" and raw == "auto":
            return raw
        if type(raw) not in (str, int, float):
            raise bad
        if kind in ("int", "seed"):
            if not re.fullmatch(r"-?[0-9]{1,19}", str(raw)):
                raise bad
            val = int(raw)
            if not -(2**63) <= val < 2**63:
                raise bad
        else:
            try:
                val = float(raw)
            except (ValueError, OverflowError):
                raise bad from None
            if not math.isfinite(val) or kind == "width" and val <= 0:
                raise bad
        if (val < f.get("min", -math.inf) or val > f.get("max", math.inf)
                or f.get("exclusive_min") and val == f["min"]
                or f.get("exclusive_max") and val == f["max"]):
            raise bad
        return str(val) if kind == "seed" else val
    if not isinstance(raw, str) or not raw.strip() or raw.startswith("-") or raw.strip() != raw:
        raise bad
    if kind == "select" and raw not in f["choices"]:
        raise bad
    if kind == "pattern" and not re.fullmatch(r"[A-Za-z0-9_.*-]+", raw):
        raise bad
    if kind == "name" and (not re.fullmatch(r"[\w][\w.-]{0,99}", raw) or ".." in raw
                           or raw.endswith(".") or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", raw)):
        raise bad
    if kind == "text" and not re.fullmatch(r"[\w][\w:./ '+@-]{0,159}", raw):
        raise bad
    if kind == "url":
        _endpoint(raw)
    return raw


def _validated(command_id, params):
    if not isinstance(command_id, str) or command_id not in SCHEMAS or not isinstance(params, dict):
        raise ValueError("未知命令或请求格式无效")
    fields = {f["key"]: f for f in SCHEMAS[command_id]["fields"]}
    if command_id == "difficulty":
        fields["plan_only"] = dict(key="plan_only", type="bool", label="预览约束")
    if params.keys() - fields.keys():
        raise ValueError("命令包含未注册的参数")
    result = {}
    for key, f in fields.items():
        raw = params.get(key, f.get("default"))
        if f["type"] == "url" and isinstance(raw, str) and not raw.strip():
            raw = ""
        enabled = all(params.get(k, fields[k].get("default", False)) in values
                      for k, values in f.get("when", {}).items())
        if not enabled:
            if key in params and raw not in ("", None, False, []):
                raise ValueError(f"当前模式不可配置 {key}")
            continue
        if raw is None or raw == "" or (raw == [] and f["type"] in ("multi", "resources")):
            if f.get("required") or "default" in f:
                raise ValueError("请填写" + f["label"])
            continue
        result[key] = _value(f, raw)
    defaults = RouteConfig if command_id == "route_gen" else None
    for suffix in ("steps", "anchors", "diagonal_segments", "interactions", "obstacles"):
        lower, upper = "min_" + suffix, "max_" + suffix
        hi = result.get(upper, getattr(defaults, upper, None))
        lo = result.get(lower, getattr(defaults, lower, 0)) or 0
        if hi is not None and hi < max(lo, len(result.get("required_" + suffix, []))):
            if command_id == "route_gen" and suffix in ("steps", "anchors"):
                low = result.get(lower, fields[lower]["placeholder"])
                high = result.get(upper, fields[upper]["placeholder"])
                raise ValueError(f"{fields[lower]['label']}（{low}）不能大于{fields[upper]['label']}（{high}）")
            raise ValueError("上下限或必选项冲突 " + suffix)
    return result


def _options(p):
    args = []
    for key, value in p.items():
        flag = "--" + key.replace("_", "-")
        if type(value) is bool:
            if value:
                args.append(flag)
        elif isinstance(value, list):
            args.extend([flag, ",".join(value)] if key in ("dynamic_types", "interaction_types") else [flag, *value])
        else:
            args.extend((flag, str(value)))
    return args


def _render(argv, env, cwd):
    def quote(value):
        if re.fullmatch(r"[a-zA-Z0-9_./:-]+", value):
            return value
        return "'" + value.replace("'", "''") + "'"
    bash = shlex.join(argv)
    ps = "& " + " ".join(quote(v) for v in argv)
    if "MINESTUDIO_GPU_RENDER" in env:
        bash = "MINESTUDIO_GPU_RENDER=1 " + bash
        ps = ("& { $previous = $env:MINESTUDIO_GPU_RENDER; try { $env:MINESTUDIO_GPU_RENDER = '1'; "
              + ps + " } finally { $env:MINESTUDIO_GPU_RENDER = $previous } }")
    if "MCVLN_API_URL" in env:
        # The user's terminal may contain credentials for a different endpoint.
        # Never redirect those credentials silently or persist a changed URL.
        url = env["MCVLN_API_URL"]
        message = "Configure MCVLN_API_URL and matching credentials in this terminal first."
        bash = ('if [ "${MCVLN_API_URL-}" = ' + shlex.quote(url) + " ]; then " + bash
                + "; else echo " + shlex.quote(message) + " >&2; false; fi")
        ps = ("if ($env:MCVLN_API_URL -ceq '" + url.replace("'", "''") + "') { " + ps
              + " } else { throw '" + message + "' }")
    if cwd != PROJECT:
        bash = "(cd world_generation && " + bash + ")"
        ps = "Push-Location world_generation; try { " + ps + " } finally { Pop-Location }"
    return ps, bash


def _test_targets():
    targets = {"all_root": ("全部主模块", PROJECT, ["discover", "-s", ".", "-t", "."]),
               "world_generation": ("地图生成测试", PROJECT/"world_generation",
                                    ["discover", "-s", "generation/tests", "-t", "."])}
    for current, dirs, files in os.walk(PROJECT):
        folder = Path(current)
        dirs[:] = sorted(d for d in dirs if d.isidentifier() and d not in
                         {"__pycache__", "dataset", "api_runs", "venv", "node_modules", "templates"}
                         and batches._plain(folder/d))
        for name in sorted(files):
            file = folder/name
            if not re.fullmatch(r"test_\w+\.py", name) or not batches._plain(file):
                continue
            path = file.relative_to(PROJECT)
            module = path.parts[0]
            base = PROJECT/"world_generation" if module == "world_generation" else PROJECT
            if module not in targets and len(path.parts) > 1:
                targets[module] = (module, PROJECT, ["discover", "-s", module, "-t", "."])
            targets[path.as_posix()] = (path.as_posix(), base, [".".join(file.relative_to(base).with_suffix("").parts)])
    return targets


def _world_lock(options):
    """Recover the inputs of make_plan from the effective on-disk WorldSpec."""
    if "terrain" in options:
        raise ValueError("旧地形地图可检查路线、重新生成指令或复验原批次")
    if options.get("road_geometry") not in ("orthogonal", "diagonal"):
        raise ValueError("地图缺少有效的路网几何记录")
    env = next(l for l in LEVELS if all(options[k] == v for k, v in environment_options(l).items()))
    mode = options["obstacle_mode"] if options["obstacle_mode"] in GAP_MODES else None
    # An explicit gap mode also exists on easy worlds, without the density fields.
    obstacle_fields = {k: v for k, v in options.items() if k.startswith("obstacle_")}
    obstacle = next(l for l in LEVELS if obstacle_options(l, mode=mode)[0] == obstacle_fields)
    fields = {k: options[k] for k in ("style", "ordinal_template", "ordinal_count", "max_trigger_distance",
                                      "button_side") if k in options}
    for item in (_TOPOLOGY, *_LAYOUT):
        key = item["key"]
        fields[key] = options.get(key, item["choices"][0])
    fields.update(seed=str(options["seed"]), environment_difficulty=env, obstacle_difficulty=obstacle,
                  ordinal_mode=options.get("ordinal_mode", "off"),
                  interaction_mode="on" if options.get("interaction_types") else "off")
    if mode:
        fields["obstacle_mode"] = mode
    for key in ("dynamic_types", "interaction_types"):
        if key in options:
            fields[key] = options[key].split(",")
    # Check recovered values against the same constraints as a newly submitted form.
    return {f["key"]: _value(f, fields[f["key"]]) for f in SCHEMAS["difficulty"]["fields"]
            if f["key"] in fields}


def _plan(p, lock=None):
    from world_generation.dynamic_types import parse_dynamic
    if lock is not None:
        if p.get("reserve_seeds"):
            raise ValueError("复用地图时不能指定备用世界种子")
        locked = _world_lock(lock)
        for key in ("seed", "style", "environment_difficulty", "obstacle_difficulty", "obstacle_mode",
                    "dynamic_types", "ordinal_mode", "ordinal_template", "ordinal_count", "interaction_mode",
                    "interaction_types", "max_trigger_distance", "button_side", "topology",
                    *(item["key"] for item in _LAYOUT)):
            val = p.get(key)
            if key == "dynamic_types" and val == ["all"]:
                val = list(parse_dynamic("all"))
            if key in p and val != locked.get(key):
                raise ValueError(f"复用地图时不能更改 {key}")
        p.update(locked)
        if "route_difficulty" not in p:
            if lock.get("topology") == "multi_cluster":
                p["route_difficulty"] = "easy" if p.get("difficulty") == "easy" else "medium"
            else:
                p["route_difficulty"] = ("easy" if lock["road_geometry"] == "orthogonal" else
                                         "hard" if p.get("difficulty") == "hard" else "medium")
    args = {k: int(v) if k in SEEDS else v for k, v in p.items()
            if k not in ("map_dir", "reuse_world", "plan_only", "reserve_seeds")}
    if "dynamic_types" in args:
        args["dynamic_types"] = ",".join(args["dynamic_types"])
    overrides = {a: args.pop(a+"_difficulty") for a in AXES if a+"_difficulty" in args}
    plan = make_plan(overrides=overrides, **args)
    if lock is not None and plan["world"] != {"ordinal_mode": "off", **lock}:
        raise ValueError("当前路线难度改变道路几何或世界参数，请使用匹配的难度或新建地图")
    reserves = p.get("reserve_seeds")
    if reserves:
        if str(plan["world"]["seed"]) in reserves:
            raise ValueError("备用世界种子不能与主种子相同")
        plan["reserve_seeds"] = reserves
    for key, section in SEEDS.items():
        # Leave inherited seeds unspecified so each reserve uses its own world seed.
        if not reserves or key == "seed" or key in p:
            p[key] = str(plan[section]["seed"])
    return _clean(plan)


@dataclass
class Command:
    argv: list[str]
    cwd: Path
    env: dict = field(repr=False)
    params: dict
    powershell: str
    bash: str
    targets: list[Path]
    outputs: list[Path]
    finish: Callable
    plan: dict | None = None
    batch_id: str | None = None

    @property
    def command(self):
        return self.powershell if os.name == "nt" else self.bash


def _tree(path, *, dataset=False):
    """Reject nested links before handing a data tree to a CLI that follows files."""
    if not batches._plain(path):
        raise ValueError("输入路径包含链接")
    stack = [path] if path.is_dir() else []
    while stack:
        with os.scandir(stack.pop()) as it:
            for entry in it:
                if dataset and entry.name == ".staging":
                    continue
                if entry.is_symlink() or (os.name == "nt" and
                        entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError("输入目录包含链接或目录联接")
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)


def _numbered(base, prefix, suffix="", reserved=()):
    if not batches._plain(base):
        raise ValueError("输出目录不能包含链接")
    names = [p.name for p in base.iterdir()] if base.is_dir() else []
    names += [Path(p).name for p in reserved if Path(p).parent == base]
    pattern = re.compile(prefix + r"_([0-9]+)", re.I if os.name == "nt" else 0)
    last = max((int(m[1]) for s in names if (m := pattern.match(s))), default=0)
    return replay._child(base, f"{prefix}_{last+1:06d}{suffix}")


def _select(available, key):
    if key not in available:
        raise ValueError("此工作区没有所选资源，请刷新后再试")
    return available[key]


def _world_checks(p):
    gates = p.get("interaction_types", _GATES if p.get("interaction_mode") == "on" else [])
    if p.get("button_side", "random") != "random" and ("button" not in gates or p.get("interaction_mode") == "off"):
        raise ValueError("指定按钮方位需要先启用按钮机关")
    if p.get("road_geometry") == "diagonal" and p.get("topology", "plaza_grid") != "plaza_grid":
        raise ValueError("斜路需要 plaza_grid")
    if p.get("block_layout", "regular") != "regular" and (
            p.get("topology", "plaza_grid") != "plaza_grid" or p.get("building_count", 60) < 26):
        raise ValueError("不规则街区和环形街区需要广场路网及至少 26 栋建筑")
    if p.get("junction_mode") == "y" and (
            p.get("topology", "plaza_grid") != "plaza_grid" or p.get("max_diagonal_roads", 2) < 2):
        raise ValueError("Y 形路口需要广场路网和至少两条斜路的名额")
    if "template_reuse" in p and p.get("theme", "single_style") != "single_style":
        raise ValueError("模板复用需要 single_style")
    if p.get("safe_lava") and p.get("obstacle_mode") in ("lava", "gaps"):
        raise ValueError("安全岩浆和岩浆沟不能同时启用")
    if p.get("ordinal_mode") == "on" and (p.get("all_templates") or p.get("ordinal_count", 2) > p.get("building_count", 60)):
        raise ValueError("建筑序数与模板池或建筑数量冲突")


class Commands:
    def __init__(self, staging: Path, dataset: Path, runs: Path):
        self.staging, self.dataset, self.runs = [Path(p).absolute() for p in (staging, dataset, runs)]
        if not all(batches._plain(p) for p in (self.staging, self.dataset, self.runs)):
            raise ValueError("工作区路径不能含链接或上级路径")
        if self.staging.is_relative_to(self.dataset) and not self.staging.is_relative_to(self.dataset / ".staging"):
            raise ValueError("数据集内部只允许使用 .staging 作为暂存区")
        if self.runs.is_relative_to(self.dataset) or self.runs == self.staging:
            raise ValueError("评测目录必须在数据集外，并与暂存区分开")

    def _maps(self, formal=False):
        maps = {p.relative_to(self.staging).as_posix(): p for p in batches.worlds(self.staging)
                if not p.is_relative_to(self.staging / "captures")}
        if formal:
            for p in batches._folders(self.dataset / "worlds", r"[\w.-]+"):
                if batches._plain(p/"manifest.json") and (p/"manifest.json").is_file():
                    maps["@dataset/" + p.name] = p
        return maps

    def _datasets(self):
        roots = {"dataset": self.dataset}
        for p in batches._folders(self.staging / "captures", r"cap_[0-9]{6,}"):
            index = p/"index.jsonl"
            if batches._plain(index) and index.is_file():
                roots["captures/" + p.name] = p
        return roots

    def replay_root(self, dataset_id):
        root = self.dataset if dataset_id == "dataset" else _select(self._datasets(), dataset_id)
        if not batches._plain(root):
            raise ValueError("数据集路径包含链接")
        return root

    def datasets(self):
        return [dict(id=k, indexed=replay._child(p, "index.jsonl").is_file())
                for k, p in self._datasets().items()]

    def context(self):
        maps = []
        for key, world in self._maps(True).items():
            formal = key.startswith("@dataset/")
            record = world / "difficulty_world.json"
            has_record = not formal and batches._plain(record) and record.is_file()
            options, locked = None, None
            if has_record:
                try:
                    options = replay._read(world, "difficulty_world.json")["options"]
                    locked = _world_lock(options)
                except (KeyError, ValueError, OSError, TypeError, AttributeError, StopIteration):
                    pass
            maps.append(dict(id=key, name=world.name, formal=formal, has_difficulty=has_record,
                             reusable=locked is not None, options=_clean(options), locked=locked))
        rows = batches.list_batches(self.staging)
        for row in rows:
            if row["status"] != "ready":
                continue
            try:
                prompts = batches._rows(batches._read(self.staging/row["id"]))
                row["routes"] = [dict(id=r["route_id"], variants=[v["variant_id"] for v in r["instructions"]])
                                 for r in prompts]
            except (KeyError, ValueError, OSError, TypeError):
                row["status"] = "incomplete"
        try:
            episodes = replay.episodes(self.replay_root("dataset"))
            index_error = None
        except (OSError, ValueError, AttributeError):
            # A broken index must not disable the command used to diagnose it.
            episodes = []
            index_error = "正式数据集索引无法读取，请先用数据集工具核验。"
        return dict(maps=maps, batches=rows, episodes=episodes, index_error=index_error,
                    datasets=self.datasets(),
                    tests=[dict(id=k, name=v[0]) for k, v in _test_targets().items()])

    def _dataset_output(self, options, reserved):
        if options.pop("output", "dataset") == "new":
            if options.get("append"):
                raise ValueError("新建目录不能同时追加")
            return _numbered(self.staging / "captures", "cap", reserved=reserved)
        indexed = replay._child(self.dataset, "index.jsonl").is_file()
        if indexed and not options.get("append"):
            raise ValueError("数据集已存在，请启用追加或选择新目录")
        return self.dataset

    def build(self, command_id, params, *, reserved=(), launching=False):
        # Discard even malformed overrides before returning any validation error.
        secret = params.pop("api_key", None) if isinstance(params, dict) else None
        p = _validated(command_id, params)
        online = command_id == "api_eval" and p.get("mode") == "online"
        if secret not in (None, "") and (not online or not isinstance(secret, str)
                                      or not re.fullmatch(r"[!-~]+", secret)):
            raise ValueError("评测凭据无效")
        if secret and any(secret in str(v) for v in p.values()):
            raise ValueError("请勿在其他字段中重复填写凭据")
        if command_id == "api_eval" and not online and p.get("memory", "none") != "none":
            raise ValueError("模拟评测不能使用记忆")

        cwd, env, targets, outputs = PROJECT, {}, [], []
        world = output = plan = batch_id = None
        flags = dict(p)
        mode = flags.pop("mode", None)
        gpu, xvfb = flags.pop("gpu_render", False), flags.pop("xvfb", False)
        if gpu:
            env["MINESTUDIO_GPU_RENDER"] = "1"
        prefix = [sys.executable, "-B", "-m"]
        if xvfb:
            if not sys.platform.startswith("linux") or not shutil.which("xvfb-run"):
                raise ValueError("本机没有可用的 Linux xvfb-run")
            prefix = ["xvfb-run", "-a", *prefix]
        if "map_dir" in p:
            world = _select(self._maps(command_id == "world_verify"), p["map_dir"])
            _tree(world)
            targets.append(world)
            flags["map_dir"] = str(world)
        if command_id == "difficulty":
            lock = None
            if p.get("reuse_world"):
                try:
                    lock = replay._read(world, "difficulty_world.json")["options"]
                    _world_lock(lock)
                except (KeyError, ValueError, OSError, TypeError, AttributeError, StopIteration):
                    raise ValueError("只能复用有完整 difficulty_world.json 的地图") from None
            plan = _plan(p, lock)
            flags = dict(p)
            if not world:
                run = _numbered(self.staging/"ui", "run", reserved=reserved)
                world = run if p.get("reserve_seeds") else run / ("map_" + p["seed"])
                if not p.get("plan_only"):
                    outputs.append(run)
            flags["map_dir"] = str(world)
            argv = [*prefix, "difficulty", *_options(flags), "--json-stdout"]
        elif command_id == "world_gen":
            _world_checks(p)
            flags["seed"] = p.setdefault("seed", str(secrets.randbits(63)))
            name = flags.pop("output_name", "map_" + p["seed"])
            world = _numbered(self.staging/"ui", "run", reserved=reserved) / name
            outputs.append(world.parent)
            argv = [*prefix, "world_generation", "generate", *_options(flags), "--output-dir", str(world), "--json-stdout"]
        elif command_id == "world_verify":
            argv = [*prefix, "world_generation", "verify-map", "--map-dir", str(world), "--json-stdout"]
        elif command_id == "route_gen":
            argv = [*prefix, "route_generation", *_options(flags)]
        elif command_id in ("instruction_gen", "capture"):
            key = flags.pop("batch_id")
            source = batches._lookup(self.staging, key)
            verify = mode == "verify"
            if source.world != world or source.status == "incomplete":
                raise ValueError("路线批次未完成或与地图不匹配")
            flags["routes_path"] = str(source.routes)
            if verify or command_id == "capture":
                if source.status != "ready" or p.get("return_to_start", source.returning) != source.returning:
                    raise ValueError("指令文件缺失或往返模式与所选版本不一致")
                batch_id = key
                p["return_to_start"] = flags["return_to_start"] = source.returning
            if command_id == "instruction_gen":
                if verify:
                    argv = [*prefix, "instruction", *batches.verify_args(self.staging, key)]
                else:
                    argv = [*prefix, "instruction", *_options(flags), "--json-stdout"]
            else:
                selected = flags.pop("route_ids", [])
                prompts = batches._rows(batches._read(source.prompt))
                ids = {r["route_id"] for r in prompts}
                if not ids or not set(selected).issubset(ids):
                    raise ValueError("路线不在所选批次中")
                for row in prompts:
                    if (not selected or row["route_id"] in selected) and not any(
                            v["variant_id"] == p["variant_id"] for v in row["instructions"]):
                        raise ValueError("所选路线缺少该语言变体")
                output = self._dataset_output(flags, reserved)
                flags.update(instructions_path=str(source.prompt), output_dir=str(output))
                args = [word for key in selected for word in ("--route-id", key)]
                argv = [*prefix, "capture", *_options(flags), *args, "--json-stdout"]
        elif command_id == "dataset_tools":
            argv = [*prefix, "dataset_tools", mode]
            roots = self._datasets()
            if mode == "verify":
                src = _select(roots, p["dataset_id"])
                targets.append(src)
                argv.append(str(src))
            else:
                if mode == "build":
                    maps = self._maps()
                    for k in flags.pop("map_dirs"):
                        src = _select(maps, k)
                        _tree(src)
                        targets.append(src)
                        argv.extend(("--map-dir", str(src)))
                else:
                    for k in flags.pop("dataset_ids"):
                        src = _select(roots, k)
                        targets.append(src)
                        argv.append(str(src))
                    if len(targets) < 2:
                        raise ValueError("请至少选择两个数据集")
                output = self._dataset_output(flags, reserved)
                if mode == "merge" and any(output.is_relative_to(t) for t in targets):
                    raise ValueError("合并结果不能位于输入数据集内")
                argv.extend([*_options(flags), "--output-dir", str(output)])
        elif command_id == "api_eval":
            episode = flags.pop("episode_id")
            replay._entry(self.dataset, episode)
            targets.append(self.dataset)
            parent = replay._child(self.runs, "ui")
            if "output_name" in flags:
                output = replay._child(parent, flags.pop("output_name"))
            else:
                output = _numbered(parent, "eval", "_"+episode, reserved)
            if output.exists() or output.is_relative_to(self.dataset) or output in map(Path, reserved):
                raise ValueError("评测目录已存在、已保留或在数据集内部")
            if online:
                url = flags.pop("api_url", os.environ.get("MCVLN_API_URL", ""))
                if not url.strip():
                    raise ValueError("请填写视觉模型接口，或在启动服务前配置 MCVLN_API_URL")
                if not p.get("model"):
                    raise ValueError("在线评测必须指定模型")
                _, local = _endpoint(url)
                if "api_url" in p:
                    env["MCVLN_API_URL"] = url
                # A changed endpoint may not inherit a credential meant for another provider.
                if url == os.environ.get("MCVLN_API_URL"):
                    secret = secret or os.environ.get("MCVLN_API_KEY")
                if launching and not local and not secret:
                    raise ValueError("远程端点需要本次凭据或对应的服务端配置")
                if launching and secret:
                    env["MCVLN_API_KEY"] = secret
            else:
                flags.update(mock=True)
                if mode == "mock_replay":
                    flags.update(replay=True, max_calls=1)
            argv = [*prefix, "api_eval", "--dataset", str(self.dataset), "--episode", episode,
                    "--out", str(output), *_options(flags)]
        else:
            _, cwd, scope = _select(_test_targets(), p["target"])
            argv = [*prefix, "unittest", *scope]
            if p.get("verbose"):
                argv.append("-v")
            if p.get("failfast"):
                argv.append("-f")
            if p.get("pattern"):
                argv.extend(("-k", p["pattern"]))

        if output:
            outputs.append(output)
        if launching:
            for path in [*targets, *outputs]:
                if path != world:
                    _tree(path, dataset=path == self.dataset)
        ps, bash = _render(argv, env, cwd)
        finish = receipt_parser(command_id, self.staging, self.runs, world=world, output=output,
                                batch_id=batch_id, plan_only=p.get("plan_only", False),
                                multiple_worlds=bool(p.get("reserve_seeds")))
        return Command(argv, cwd, env, p, ps, bash, targets + outputs, outputs, finish, plan, batch_id)

    def preview(self, command_id, params, *, reserved=()):
        cmd = self.build(command_id, params, reserved=reserved)
        return dict(powershell=cmd.powershell, bash=cmd.bash, command=cmd.command,
                    params=cmd.params, plan=cmd.plan)

    def start(self, runner, command_id, params, *, kind=None, spawn=None):
        with runner.lock:
            if runner.status()["state"] == "running":
                if isinstance(params, dict):
                    params.pop("api_key", None)
                raise RuntimeError("已有任务正在运行")
            reserved = [s for job in runner.history for s in job.get("outputs", [])]
            cmd = self.build(command_id, params, reserved=reserved, launching=True)
            runner.claim()
            if command_id in ("world_gen", "difficulty") and cmd.outputs:
                cmd.outputs[0].mkdir(parents=True, exist_ok=False)
            return runner.start(command_id=command_id, params=cmd.params, argv=cmd.argv, cwd=cmd.cwd,
                                env=cmd.env, command=cmd.command, targets=cmd.targets, outputs=cmd.outputs,
                                finish=cmd.finish, batch_id=cmd.batch_id, kind=kind, spawn=spawn)
