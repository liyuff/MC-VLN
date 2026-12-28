"""Generate and verify standalone Minecraft 1.16.5 map bundles."""

import json
import os
import random
import shutil
from pathlib import Path
from uuid import uuid4

from utils.config import DATASET_ROOT, DEFAULT_OUTPUT
from obstacles import plan_obstacles
from .anvil_exporter import write_world
from .canvas import build_canvas
from .dynamic_sites import plan_installations
from .interactions import place_interactions
from .layout import layout
from .manifest_exporter import write_manifest
from .sampler import sample
from .spec import WorldSpec
from .verifier import verify_generated_map
from .voxel_exporter import write_voxels

__all__ = ["WorldSpec", "generate_world", "verify_generated_map"]


def _check_target(target, spec):
    resolved = target.resolve()
    dataset = DATASET_ROOT.resolve()
    protected = (dataset / ".staging" / "legacy", *(dataset / n for n in ("worlds", "routes", "captures", "splits")))
    if (resolved in (dataset, dataset / ".staging", dataset / ".staging" / "maps")
            or (resolved / "index.jsonl").exists() or any(resolved.is_relative_to(p) for p in protected)):
        raise ValueError(f"refusing to replace a dataset with a map: {target}")
    libraries = (spec.library, DEFAULT_OUTPUT.resolve())
    if (target.is_symlink() or Path.cwd().is_relative_to(resolved) or
            any(lib.is_relative_to(resolved) or resolved.is_relative_to(lib / "structures") for lib in libraries)):
        raise ValueError(f"output directory would replace source data: {target}")
    if target.exists() and (not target.is_dir() or (not spec.overwrite and any(target.iterdir()))):
        raise ValueError(f"output directory is not empty or not a directory: {target}")


def generate_world(spec: WorldSpec) -> dict:
    target = spec.output_dir
    _check_target(target, spec)
    if not (spec.library / "structures").is_dir():
        raise ValueError(f"missing structures directory in {spec.library}")
    records = json.loads((spec.library / "worldgen_templates.json").read_text(encoding="utf-8"))
    if spec.landmark_set == "expanded":
        from catalog import landmark_records
        records = landmark_records(spec, records)
    metadata = json.loads((spec.library / "metadata.json").read_text(encoding="utf-8"))
    if metadata["minecraft_version"] != "1.16.5":
        raise ValueError("world generation requires a Minecraft 1.16.5 library")
    rng = random.Random(spec.seed)
    topology, theme, picks = sample(spec, records, rng)
    buildings, roads, spawn = layout(spec, topology, picks, rng)
    if spec.bridge_mode == "stream":
        from .bridge import with_bridge
        roads, gates, dynamic = with_bridge(spec, buildings, roads, spawn)
    else:
        plan_obstacles(spec, roads, buildings)
    canvas = build_canvas(spec, buildings, roads, records)
    if spec.bridge_mode == "off":
        bounds = dict(min=canvas.origin, max=[a+b-1 for a,b in zip(canvas.origin, canvas.grid.shape)])
        gates, dynamic = plan_installations(spec.seed, buildings, roads, spawn, bounds, spec.interaction_types,
                                            spec.button_side, spec.dynamic_types, spec.max_trigger_distance)
    place_interactions(canvas, gates)
    if spec.terrain != "flat" or spec.bridge_mode != "off":
        from .terrain import apply_terrain
        apply_terrain(canvas, spec, buildings, roads, spawn, gates, dynamic)

    target.parent.mkdir(parents=True, exist_ok=True)
    work = target.parent / f".mc-map-build-{target.name}-{uuid4().hex}"
    work.mkdir()
    stage, backup = work / "map", work / "previous"
    keep_backup = False
    try:
        write_world(stage / "world", canvas, spec, spawn, obstacles=roads.get("obstacles", ()))
        if dynamic:
            from .dynamic_pack import install
            install(stage / "world", dynamic)
        write_voxels(stage / "voxels.npz", canvas)
        write_manifest(stage / "manifest.json", spec, metadata["jar_sha256"], topology, theme,
                       buildings, roads, spawn, canvas, gates, dynamic)
        del canvas
        receipt = verify_generated_map(stage)
        # Windows cannot replace a populated directory directly. Serialize the two renames
        # and restore the old complete bundle if the second rename fails.
        lock = target.with_name(f".mc-map-publish-{target.name}.lock")
        with lock.open("x"):
            pass
        try:
            _check_target(target, spec)
            if target.exists():
                os.replace(target, backup)
            try:
                os.replace(stage, target)
            except BaseException:
                if backup.exists():
                    keep_backup = True
                    os.replace(backup, target)
                    keep_backup = False
                raise
        finally:
            lock.unlink()
    finally:
        if not keep_backup:
            shutil.rmtree(work)
    return dict(**receipt, output_dir=str(target), world_dir=str(target / "world"),
                voxels_path=str(target / "voxels.npz"), manifest_path=str(target / "manifest.json"))
