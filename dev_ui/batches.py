"""Read-only discovery of MC-VLN generation outputs, including failed batches."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re


def _plain(path: Path) -> bool:
    # All candidates are descendants of a canonical root. Skip aliases even
    # inside that root, so an instruction file cannot point at another batch.
    try:
        return not path.is_symlink() and path.resolve() == path
    except (OSError, RuntimeError):
        return False


def _folders(parent: Path, pattern: str):
    if _plain(parent) and parent.is_dir():
        for child in sorted(parent.iterdir(), reverse=True):
            if re.fullmatch(pattern, child.name) and _plain(child) and child.is_dir():
                yield child


@dataclass(frozen=True)
class _Source:
    world: Path
    folder: Path
    prompt: Path | None
    status: str

    @property
    def routes(self):
        return self.folder / "routes.json"

    @property
    def report(self):
        return self.folder / "generation_report.json"

    @property
    def returning(self):
        return self.prompt is not None and self.prompt.name == "return_to_start.json"

    def info(self, root):
        # IDs are only ever looked up in the catalog, never opened as paths.
        key = self.prompt or (self.routes if self.routes.is_file() else self.report)
        return dict(id=key.relative_to(root).as_posix(), world_id=self.world.name,
                    map_dir=self.world.relative_to(root).as_posix(),
                    batch="legacy" if self.folder.name == "routes" else self.folder.name,
                    version=(self.prompt.parent.name if self.prompt and
                             self.prompt.parent.name.startswith("version_") else "original"),
                    return_to_start=self.returning, status=self.status)


def worlds(root: Path):
    """Yield maps even before their first route batch has been generated."""
    for current, children, files in os.walk(root):
        world = Path(current)
        is_map = "manifest.json" in files
        # A root can itself be a map and still receive newly generated maps.
        skip = {"world", "routes", "instructions", "capture", "save"} if is_map else set()
        if "index.jsonl" in files:
            skip.update(("worlds", "captures", "routes", "splits"))
        children[:] = sorted(name for name in children if name not in skip and _plain(world / name))
        if is_map and _plain(world / "manifest.json"):
            yield world


def _sources(root):
    for world in worlds(root):
        base = world / "routes"
        for folder in (*_folders(base, r"batch_[0-9]{6,}"), base):
            routes, report = folder / "routes.json", folder / "generation_report.json"
            marker = folder / ".complete"
            if not all(_plain(p) for p in (routes, report, marker)):
                continue
            if not routes.is_file() and not report.is_file():
                continue
            complete = routes.is_file() and (folder == base or marker.is_file())
            original = (world if folder == base else folder) / "instructions"
            versions = _folders(folder / "instruction_versions", r"version_[0-9]+")
            found = False
            for directory in (original, *versions):
                for name in ("instructions.json", "return_to_start.json"):
                    prompt = directory / name
                    if _plain(prompt) and prompt.is_file():
                        yield _Source(world, folder, prompt, "ready" if complete else "incomplete")
                        found = True
            if not found:
                yield _Source(world, folder, None, "routes" if complete else "incomplete")


def list_batches(root: Path) -> list[dict]:
    root = Path(root).resolve()
    return [source.info(root) for source in _sources(root)]


def find_batch(root: Path, instructions_path: Path) -> str:
    root = Path(root).resolve()
    target = root / instructions_path
    for source in _sources(root):
        if source.prompt == target:
            return source.info(root)["id"]
    raise ValueError("未在工作目录中找到对应的指令文件")


def _lookup(root, key):
    for source in _sources(root):
        if source.info(root)["id"] == key:
            return source
    raise ValueError("批次不存在或路径无效，请刷新列表")


def _read(path: Path):
    if not _plain(path):
        raise ValueError(f"拒绝读取链接文件 {path.name}")
    return json.loads(path.read_bytes())


def _rows(document):
    if isinstance(document, dict):
        document = [document] if "route_id" in document else document.get("routes")
    if not isinstance(document, list) or not all(
            isinstance(r, dict) and isinstance(r.get("route_id"), str) for r in document):
        raise ValueError("缺少路线列表或路线编号")
    if len({r["route_id"] for r in document}) != len(document):
        raise ValueError("同批次内路线编号重复")
    return document


def batch(root: Path, id: str) -> dict:
    root = Path(root).resolve()
    source = _lookup(root, id)
    manifest = _read(source.world / "manifest.json")
    report = _read(source.report) if source.report.is_file() else {}
    if not isinstance(manifest, dict) or not isinstance(report, dict):
        raise ValueError("地图清单或生成报告格式无效")
    routes = _rows(_read(source.routes)) if source.routes.is_file() else []
    instructions = _rows(_read(source.prompt)) if source.prompt else []
    if source.prompt:
        records = {r["route_id"]: r for r in instructions}
        if records.keys() != {r["route_id"] for r in routes}:
            raise ValueError("路线与指令编号不匹配")
        for i, route in enumerate(routes):
            record = records[route["route_id"]]
            if ("world_id" in route and "world_id" in record
                    and route["world_id"] != record["world_id"]):
                raise ValueError("路线与指令所属世界不匹配")
            if source.returning:
                # Sentences refer to the full execution path, including the
                # reverse traversal. routes.json itself stores only the outward leg.
                from instruction.return_to_start import return_route
                try:
                    routes[i] = return_route(route, record)
                except (KeyError, TypeError, IndexError) as exc:
                    raise ValueError("往返路线缺少必要字段") from exc
    return dict(**source.info(root), manifest=manifest, report=report,
                routes=routes, instructions=instructions)


def verify_args(root: Path, id: str) -> list[str]:
    """Arguments after python -m instruction. Always pin the selected pair."""
    source = _lookup(Path(root).resolve(), id)
    if source.status != "ready" or not source.prompt:
        raise ValueError("只能复验已经完成且包含指令的批次")
    if not _plain(source.world / "voxels.npz"):
        raise ValueError("拒绝读取链接体素文件")
    args = ["--map-dir", str(source.world), "--routes-path", str(source.routes),
            "--output-dir", str(source.prompt.parent), "--verify-only", "--json-stdout"]
    if source.returning:
        args.append("--return-to-start")
    return args
