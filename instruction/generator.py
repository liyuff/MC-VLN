"""串联场景、路线、导航事件与英文指令生成。

常用入口::

    config = InstructionConfig.from_map_dir(
        "dataset/.staging/maps/map_42",
        seed=42, num_variants=3,
    )
    result = generate_instructions(config)
    print(result.num_instructions, result.output_path)

generate_instructions 读取 manifest.json、选定批次的路线和模板，
完成全部路线后写入对应的指令文件。实际路径由配置决定。
generate_from_data 接收已加载的数据，只返回结果；可随后调用 result.save()。
每条路线及全部语言版本在保存前做一致性校验。体素模式估计视线，画面辨识度需另行检查。

路线输入明确支持三种外层形式：
* [route, ...] 或内存中的路线迭代器；
* {"routes": [route, ...], "world_id": "demo", "anchors": ...}；
* 单条包含 route_id 的路线字典。
封装中的 world_id 和 anchors 均可省略。这些是本模块的读取约定。
每条路线完整传给事件模块，保留其 anchor_visits、segment_visits 等字段。
world_id 优先使用路线字段，其次封装字段，最后使用 config.map_dir.name。

输出的 routes 中，每条路线保存一份 events 和多个 instructions。
事件 ID 是路线局部编号，需结合 world_id、route_id 解释。instruction_id
采用 URL 转义后的 world_id/route_id/v000 格式，标识本批次内的语言版本；
它不是英文内容的指纹，改变种子或模板后同一版本编号可以对应不同文本。
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial
from os import PathLike
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union
from urllib.parse import quote

from .config import InstructionConfig
from .count_prompts import MissingCountStart, add_count_prompts, selected_counts
from .connectors import AmbiguousConnector
from .batches import prepare_revision, protect_published_file
from .decisions import LandmarkDecisions, unmet_requirement
from .events import extract_events, with_shared_anchors
from .language import load_templates, render_variants
from .obstacles import _spoken, validate_obstacles
from .planner import build_planner
from .variants import diversify_wording, finish_wording
from .paired import PAIRED_TEMPLATES
from .landmarks import sentence_mentions
from .road_choices import plan_road_choices
from .validation import check_record, check_route

from common.interactions import validate_interactions
from common.world_context import WorldContext
from world_generation.clearance import endpoint_issue
from route_generation.dynamic import validate_dynamic


__all__ = [
    "GenerationResult", "InstructionGenerationError",
    "generate_from_data", "generate_instructions",
]

PathInput = Union[str, PathLike[str]]
Record = Mapping[str, Any]
RouteInput = Union[Record, Iterable[Record]]


@dataclass
class GenerationResult:
    """一批路线的生成结果；构造本对象不会创建目录或保存文件。"""

    config: Dict[str, Any]
    template_version: str
    language: str
    routes: List[Dict[str, Any]]
    output_path: Path
    revision: Optional[Dict[str, Any]] = None

    @property
    def num_routes(self) -> int:
        return len(self.routes)

    @property
    def num_instructions(self) -> int:
        return sum(len(route["instructions"]) for route in self.routes)

    @property
    def instructions(self) -> List[Dict[str, Any]]:
        """按输入路线顺序、variant_id 顺序返回扁平指令列表。"""
        return [instruction for route in self.routes for instruction in route["instructions"]]

    def to_dict(self) -> Dict[str, Any]:
        """返回 JSON 友好的独立副本；事件不会随语言版本重复保存。"""
        return {
            "schema_version": 1,
            "template_version": self.template_version,
            "language": self.language,
            "config": deepcopy(self.config),
            "num_routes": self.num_routes,
            "num_instructions": self.num_instructions,
            "routes": deepcopy(self.routes),
            **({"revision": deepcopy(self.revision)} if self.revision is not None else {}),
        }

    def save(self, path: Optional[PathInput] = None) -> Path:
        """保存完整 JSON 并返回绝对路径，已有文件在写入完成后替换。

        path=None 时使用 output_path；显式相对路径按当前工作目录解析。
        另存不会改变本对象的默认 output_path 或生成配置。序列化成功后
        才创建输出目录；临时文件与目标文件位于同一目录，避免部分覆盖。
        """
        destination = Path(self.output_path if path is None else path).expanduser().resolve()
        protect_published_file(destination)
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Optional[Path] = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n",
                dir=str(destination.parent), prefix="." + destination.name + ".",
                suffix=".tmp", delete=False,
            ) as stream:
                temporary_path = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temporary_path), str(destination))
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass
        return destination


class InstructionGenerationError(RuntimeError):
    """事件提取或语言生成失败，保留路线信息与原始异常原因。"""

    def __init__(self, world_id: str, route_id: str, cause: Exception) -> None:
        self.world_id = world_id
        self.route_id = route_id
        super().__init__(
            "Instruction generation failed for world_id={!r}, route_id={!r}: {}"
            .format(world_id, route_id, cause)
        )


class _LandmarkShortfall(InstructionGenerationError):
    """A route failed destination or landmark requirements and can be resampled."""

    def __init__(self, world_id, route_id, reason, variant_id, counts=None):
        self.reason = reason
        self.variant_id = variant_id
        detail = f"{reason} in variant {variant_id}"
        if counts is not None:
            detail += (f": {counts['landmark_decisions']} decisions, "
                       f"{counts['landmark_dependent_junctions']} dependent junctions")
        super().__init__(world_id, route_id, ValueError(detail))


def _read_json(path: PathInput) -> Any:
    with Path(path).open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _unpack_routes(data: RouteInput) -> Tuple[List[Record], Optional[str], Any]:
    """处理已声明的三种外层形式，不改写单条路线内容。"""
    world_id = None
    anchors = None
    if isinstance(data, Mapping):
        if "routes" in data:
            source = data["routes"]
            world_id = data.get("world_id")
            anchors = data.get("anchors")
        elif "route_id" in data:
            source = [data]
        else:
            raise TypeError("Route input must be a route object, a route iterable, or an object with 'routes'.")
    else:
        source = data
    if isinstance(source, (Mapping, str, bytes)):
        raise TypeError("The routes collection must contain route objects, not keys or text.")
    routes: List[Record] = []
    for route in source:
        if not isinstance(route, Mapping):
            raise TypeError("Each route must be a mapping containing route_id and path_world.")
        routes.append(dict(route))
    return routes, str(world_id) if world_id is not None else None, anchors


def _shared_anchors(anchors: Any) -> Any:
    # 一次性物化共享迭代器；路线内的访问下标仍由 extract_events 合并处理。
    if anchors is None or isinstance(anchors, Mapping):
        return anchors
    return list(anchors)


def _instruction_id(world_id: str, route_id: str, variant_id: int) -> str:
    return "{}/{}/v{:03d}".format(quote(world_id, safe=""), quote(route_id, safe=""), variant_id)


def generate_from_data(
    manifest: Record | WorldContext, routes: RouteInput, config: InstructionConfig, *,
    anchors: Any = None, templates: Optional[Record] = None, legacy: bool = False,
    cache_ratios: bool = True,
) -> GenerationResult:
    """从内存数据生成全部指令，不写输出文件。

    templates 省略时读取 config.templates_path；传入模板字典时不读取文件。
    显式 anchors 优先于路线封装中的 anchors，其余合并规则沿用事件模块：
    路线内 anchors、anchor_visits、start_anchor/goal_anchor 可补充或覆盖
    共享表。共享表应保存来源和位置，路线专属 route_index 放在路线内。

    每批构建一次场景索引，每条路线提取一次事件，再调用语言模块生成
    num_variants 个版本。沿用配置中的实际 seed，不另建路线级基础种子。
    体素模式默认在本批内复用相同视角的可见比例。独立复验传入 cache_ratios=False。
    任一路线生成失败时抛出 InstructionGenerationError，并链式保留原因。
    """
    batch = _InstructionBatch(manifest, config, templates=templates, legacy=legacy, cache_ratios=cache_ratios)
    return batch.generate(routes, anchors=anchors)


def _spoken_ordinal(events, variant):
    """Check the final utterance after nearest-road substitution and merging."""
    for sentence in variant["sentences"]:
        for event in events[slice(*sentence["event_span"])]:
            meta = event["metadata"]
            if (meta.get("building_ordinal") and meta["landmark"]["status"] == "selected"
                    and event["slots"]["building_ref"].partition(" on your ")[0].casefold()
                    in sentence["text"].casefold()):
                return True
    return False


class _InstructionBatch:
    """One world and instruction configuration; candidate attempts may reuse route IDs."""

    def __init__(self, manifest, config, *, scene=None, obstacles=None, templates=None,
                 legacy=False, cache_ratios=True):
        if isinstance(manifest, WorldContext):
            self.world = manifest
            if self.world.map_dir != config.map_dir.resolve():
                raise ValueError("Instruction configuration belongs to a different map")
        else:
            self.world = WorldContext(manifest, config.map_dir, scene=scene, obstacles=obstacles)
        self.manifest = self.world.manifest
        self.config = config
        self.legacy = legacy
        self.scene = self.world.scene
        if config.ordinal_mode == "off" and self.scene.ordinal_mode == "legacy":
            # Keep archived evidence reproducible and never mutate the caller's context.
            self.scene = replace(self.scene, ordinal_mode="off")
        elif config.ordinal_mode is not None and config.ordinal_mode != self.scene.ordinal_mode:
            raise ValueError("Ordinal mode does not match this map. Generate a matching world first.")
        self.decisions = None
        settings = config.to_dict()
        if (config.feature_version == 2 and settings["landmark_mode"] in ("auto", "voxel")
                and any(b.get("template_id") in PAIRED_TEMPLATES for b in self.scene.buildings.values())):
            settings["visibility"]["feature_version"] = 2
        self.visibility_settings = settings["visibility"]
        version = "v2" if settings["landmark_mode"] == "legacy" else None
        self.library = load_templates(config.templates_path, version=version) if templates is None else templates
        if config.variant_version == 1 and "DIAGONAL_ENTER_BY" in self.library.get("edge_templates", {}):
            # A caller can share one template library between archive and new runs.
            patterns = dict(self.library["edge_templates"])
            del patterns["DIAGONAL_ENTER_BY"]
            self.library = dict(self.library, edge_templates=patterns)
        self.planner = build_planner(self.scene, self.manifest, settings, legacy,
                                     cache_ratios=cache_ratios, world=self.world)
        if self.scene.ordinal_mode == "on" and (not self.planner or self.planner.visibility is None):
            raise ValueError("ordinal_mode=on requires voxel visibility and voxels.npz")
        self.landmark_mode = settings["landmark_mode"]
        if config.min_road_relation_decisions and (not self.planner or self.planner.visibility is None):
            raise ValueError("Nearest-road decisions require a map with voxels.npz and voxel visibility")
        if (config.road_relation_probability or config.min_road_relation_decisions) and not (
                self.library.get("edge_templates", {}).get("NEAREST_ROAD")):
            raise ValueError("Missing NEAREST_ROAD edge templates")

    def _render(self, route, world_id, route_id, *, anchor_records, settings):
        manifest, config, scene = self.manifest, self.config, self.scene
        library, planner = self.library, self.planner
        difficulty = config.instruction_difficulty
        try:
            if config.connector_turn_version == 2:
                route = with_shared_anchors(route, anchor_records)
            check_route(route, anchor_records, scene)
            if config.connector_turn_version == 2 and planner and planner.visibility is not None:
                reason = endpoint_issue(route, planner.visibility.blocked_approaches)
                if reason:
                    raise _LandmarkShortfall(world_id, route_id, reason, 0)
            validate_obstacles(route, self.world.obstacles)
            validate_dynamic(route, manifest)
            if route.get("interactions") or manifest.get("interactions"):
                validate_interactions(route, manifest)
                settings["interaction_hint"] = config.interaction_hint
            planned = planner is not None and bool(
                route.get("edge_distances") or len(route.get("anchor_ids") or []) >= 2)
            entrance_stops = "ARRIVE_IN_FRONT" in library.get("edge_templates", {}) and not config.return_to_start
            events = extract_events(route, scene, anchors=anchor_records, legacy=self.legacy, planned=planned,
                                    turn_relations=library["template_version"] in ("v3", "v4"),
                                    entrance_stops=entrance_stops,
                                    connector_turns=config.connector_turn_version == 2)
            if scene.ordinal_mode == "on" and not planned:
                raise ValueError("ordinal_mode=on requires a planned route with anchor edges")
            if planned:
                planner.plan(route, events)
                for turn in events:
                    if (turn.type == "CONNECTOR_TURN" and turn.slots["connector"] == "leave"
                            and turn.metadata.get("landmark", {}).get("status") != "selected"):
                        raise _LandmarkShortfall(world_id, route_id, "unidentified_entrance_turn", 0)
                if scene.ordinal_mode == "on" and not any(
                        e.metadata.get("building_ordinal") and e.metadata["landmark"]["status"] == "selected"
                        for e in events):
                    raise _LandmarkShortfall(world_id, route_id, "no_visible_ordinal", 0)
                # The destination is shared by every variant, even with zero turn quotas.
                goal = events[-1].metadata.get("landmark")
                if goal and goal["role"] == "destination" and goal["status"] != "selected":
                    raise _LandmarkShortfall(world_id, route_id, "destination_" + goal["status"], 0)
            if difficulty:
                choice_counts = plan_road_choices(
                    scene, planner, route, events, config, world_id, route_id)
                if choice_counts["selected"] < config.min_road_relation_decisions:
                    raise _LandmarkShortfall(world_id, route_id, "too_few_road_relation_decisions", 0)
            if planned and config.endpoint_version == 2:
                planner.plan_endpoint(events)
            if (planned and config.spur_turn_version == 2
                    and "SPUR_TURN" in library.get("edge_templates", {})):
                planner.plan_spur_turn(route, events, returning=config.return_to_start)
            variants = render_variants(
                events, library,
                world_id=world_id,
                route_id=route_id,
                seed=settings["seed"],
                num_variants=settings["num_variants"],
                combine_probability=settings["combine_probability"],
            )
        except AmbiguousConnector as error:
            raise _LandmarkShortfall(world_id, route_id, "ambiguous_entrance_connector", 0) from error
        except _LandmarkShortfall:
            raise
        except Exception as error:
            raise InstructionGenerationError(world_id, route_id, error) from error

        record: Dict[str, Any] = {
            "world_id": world_id,
            "route_id": route_id,
            "granularity": config.granularity,
        }
        for name in ("start_anchor_id", "goal_anchor_id", "num_steps"):
            if name in route:
                record[name] = deepcopy(route[name])
        record["events"] = [event.to_dict() for event in events]
        record["instructions"] = [
            {"instruction_id": _instruction_id(world_id, route_id, variant.variant_id),
               "granularity": config.granularity, **variant.to_dict()}
            for variant in variants
        ]
        try:
            if difficulty:
                for variant in record["instructions"]:
                    variant["instruction_difficulty"] = difficulty
                    variant["road_relation_counts"] = dict(choice_counts)
            finish_wording(route, record, config, planned, scene)
            early_count = config.count_prompt_version == 2 and selected_counts(record["events"])
            if early_count:
                for variant in record["instructions"]:
                    variant["count_prompt_version"] = config.count_prompt_version
            bridge_span = None
            if config.wording_set == "expanded":
                from .wording import expand_wording
                bridge_span = expand_wording(route, record, config.seed, scene,
                                             wording_version=config.wording_version,
                                             bridge=(manifest.get("road_network") or {}).get("bridge"))
            elif planned and config.variant_version == 2 and len(variants) > 1:
                diversify_wording(route, record, config, scene, events, library)
            if planned:
                for variant in record["instructions"]:
                    variant["landmark_planning"] = dict(
                        mode=settings["landmark_mode"], **self.visibility_settings)
                    for sentence in variant["sentences"]:
                        window = record["events"][slice(*sentence["event_span"])]
                        sentence["landmark_mentions"] = sentence_mentions(window)
            if scene.ordinal_mode == "on":
                for variant in record["instructions"]:
                    if not _spoken_ordinal(record["events"], variant):
                        raise _LandmarkShortfall(world_id, route_id, "missing_spoken_ordinal", variant["variant_id"])
            if "landmark_requirements" in route:
                if not planned:
                    raise ValueError("Landmark requirements need planned instructions")
                if self.decisions is None:
                    self.decisions = LandmarkDecisions(scene, planner)
                for variant in record["instructions"]:
                    crossings = _spoken(route, variant.get("obstacle_hint"), variant.get("interaction_hint", "off"))
                    counts = self.decisions.measure(route, events, variant["sentences"],
                                                    crossings=crossings, bridge_span=bridge_span)
                    reason = unmet_requirement(counts, route["landmark_requirements"])
                    if reason:
                        raise _LandmarkShortfall(world_id, route_id, reason, variant["variant_id"], counts)
                    variant["landmark_counts"] = counts
            # Let an unmet route constraint trigger the normal bounded resampling
            # path before validating the final text selected for publication.
            if early_count:
                for variant in record["instructions"]:
                    try:
                        add_count_prompts(route, record["events"], variant)
                    except MissingCountStart as exc:
                        raise _LandmarkShortfall(world_id, route_id, "missing_count_start",
                                                 variant["variant_id"]) from exc
            check_record(route, record, config)
        except (KeyError, ValueError, IndexError, TypeError) as error:
            raise InstructionGenerationError(world_id, route_id, error) from error
        return record

    def generate(self, routes, *, anchors=None, repair=None):
        # A rejected candidate must not reserve any ID or carry annotations into a retry.
        route_records, batch_world_id, batch_anchors = _unpack_routes(routes)
        if not route_records:
            raise ValueError("Cannot publish instructions for an empty route batch.")
        default_world_id = batch_world_id if batch_world_id is not None else self.config.map_dir.name
        anchor_records = _shared_anchors(anchors if anchors is not None else batch_anchors)
        settings = self.config.to_dict()
        settings["landmark_mode"] = self.landmark_mode
        if self.scene.ordinal_mode != "legacy":
            settings["ordinal_mode"] = self.scene.ordinal_mode
            if self.scene.ordinal_mode == "on" and self.config.count_prompt_version != 1:
                settings["count_prompt_version"] = self.config.count_prompt_version
        render = partial(self._render, anchor_records=anchor_records, settings=settings)
        generated_routes: List[Dict[str, Any]] = []
        seen = set()
        for route in route_records:
            route_id = str(route["route_id"])
            route_world_id = route.get("world_id")
            world_id = str(route_world_id) if route_world_id is not None else default_world_id
            try:
                if not world_id.strip() or route["route_id"] is None or not route_id.strip():
                    raise ValueError("Missing world_id or route_id")
                if (world_id, route_id) in seen:
                    raise ValueError("Duplicate route_id in the same world")
                seen.add((world_id, route_id))
            except ValueError as error:
                raise InstructionGenerationError(world_id, route_id, error) from error
            try:
                record = render(route, world_id, route_id)
            except _LandmarkShortfall as error:
                if repair is None:
                    raise
                record = repair(route, error, render)
            generated_routes.append(record)

        return GenerationResult(
            config=settings,
            template_version=self.library["template_version"],
            language=self.library["language"],
            routes=generated_routes,
            output_path=self.config.output_path,
        )


def generate_instructions(
    config: InstructionConfig, *, anchors: Any = None, world: Optional[WorldContext] = None,
) -> GenerationResult:
    """按配置读取输入并生成整批指令。补采后另存配套批次，难度批次改写默认另存指令版本。

    实际输出以 result.output_path 和 result.config["routes_path"] 为准。

    自动创建输出目录。读取或生成失败时，异常向调用方传播，已有输出
    保持不变；不会跳过失败路线并写出一个被当成完整结果的子集。
    """
    if world is not None and config.manifest_path != config.map_dir / "manifest.json":
        raise ValueError("Cannot use a shared world with a manifest override")
    manifest = _read_json(config.manifest_path) if world is None else world.manifest
    routes = _read_json(config.routes_path)
    sampler = None

    def repair(route, error, render):
        nonlocal sampler
        if sampler is None:
            from route_generation.resample import BatchResampler
            sampler = BatchResampler(config, manifest, routes, error, world=batch.world)
        return sampler.replace(route, error, render)

    batch = _InstructionBatch(world or manifest, config)
    result = batch.generate(routes, anchors=anchors, repair=repair if anchors is None else None)
    if sampler is None:
        prepare_revision(result, config.routes_path, manifest, routes)
        result.save()
    else:
        sampler.publish(result)
    return result
