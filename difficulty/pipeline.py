"""Build only complete batches. No second, unconstrained route resampling pass."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

from instruction import InstructionConfig, verify_instructions
from instruction.generator import _InstructionBatch, _LandmarkShortfall
from common.world_context import WorldContext
from common.route_batches import reserve_output
from route_generation.config import RouteConfig
from route_generation.long_route import _plan_routes, write_batch
from .environment import route_environment
from .obstacles import obstacle_stats
from .path_levels import path_stats


def _save(path, data):
    with path.open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def _map_fingerprint(root):
    return {name: hashlib.sha256((root/name).read_bytes()).hexdigest()
            for name in ("manifest.json", "voxels.npz")}


def _world(root, options, reuse):
    record = root / "difficulty_world.json"
    if reuse:
        previous = json.loads(record.read_bytes())
        # Pre-switch worlds used the full pool. They can accept new off batches,
        # but never acquire a fabricated ordinal row by changing a flag.
        if "ordinal_mode" in options:
            previous["options"].setdefault("ordinal_mode", "off")
        if previous["options"] != options or previous["files"] != _map_fingerprint(root):
            raise ValueError("World settings or files changed. Choose a new map directory.")
        return
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise FileExistsError(f"Map directory is not empty: {root}. Use a new directory or --reuse-world.")
    # The existing generation CLI expects its own directory on the import path.
    world_source = Path(__file__).resolve().parents[1] / "world_generation"
    command = [sys.executable, "-B", "-m", "generation", "generate", "--json-stdout",
               "--output-dir", str(root)]
    for name, value in options.items():
        command.extend(("--" + name.replace("_", "-"), str(value)))
    result = subprocess.run(command, cwd=world_source, capture_output=True, text=True,
                            encoding="utf8", errors="replace")
    if result.returncode:
        raise ValueError("World generation failed: " + (result.stderr or result.stdout)[-1400:])
    _save(record, dict(options=options, files=_map_fingerprint(root)))


def _instruction_stats(record):
    first = record["instructions"][0]
    counts = first["road_relation_counts"]
    landmark = first.get("landmark_counts", {})
    nearest = [e for e in record["events"] if "road_relation" in e["metadata"]]
    return dict(granularity=first["granularity"], sentences=len(first["sentences"]),
                variants=len(record["instructions"]), eligible=counts["eligible"],
                ordinals=[dict(rank=e["metadata"]["building_ordinal"],
                               template_id=e["metadata"]["ordinal_template_id"],
                               side=e["metadata"]["ordinal_side"], route_index=e["route_index"])
                          for e in record["events"] if "building_ordinal" in e["metadata"]
                          and e["metadata"]["landmark"]["status"] == "selected"],
                nearest=counts["selected"], nearest_turns=sum(e["slots"]["direction"] != "straight"
                                                             for e in nearest),
                landmark_decisions=landmark.get("landmark_decisions"),
                dependent_junctions=landmark.get("landmark_dependent_junctions"))


def generate(map_dir, plan, *, reuse_world=False):
    """Generate the world once, then require all five criteria on each same path."""
    root = Path(map_dir).expanduser().absolute()
    if root.is_symlink():
        raise ValueError("A symlink cannot be a generation target")
    _world(root, plan["world"], reuse_world)
    world = WorldContext.load(root)
    cfg = RouteConfig.from_world(world, **plan["route"])
    manifest = world.manifest
    if manifest.get("spec", {}).get("ordinal_mode", "off") != plan["world"].get("ordinal_mode", "off"):
        raise ValueError("World ordinal mode does not match the requested plan.")
    if bool(plan["world"].get("interaction_types")) != bool(manifest.get("interactions")):
        raise ValueError("World interaction mode does not match the requested plan.")
    scene = world.scene
    levels = plan["levels"]
    folder, _ = reserve_output(root, cfg.output_dir)
    instructions = InstructionConfig(root, routes_path=folder / "routes.json",
                                     ordinal_mode=plan["world"].get("ordinal_mode", "off"),
                                     **plan["instruction"])
    accepted = []
    combined = None
    trajectories = set()
    batch = None

    def accept(candidate):
        nonlocal batch, combined
        # Multiple anchors may refer to the same cells. Keep one demonstration.
        key = tuple(map(tuple, candidate["path_world"]))
        if key in trajectories:
            return "duplicate_trajectory"
        path, reason = path_stats(scene, candidate, levels["route"], levels["memory"])
        if reason:
            return reason
        surroundings, reason = route_environment(scene, candidate, levels["environment"])
        if reason:
            return reason
        candidate["difficulty"] = dict(levels)
        candidate["landmark_requirements"] = dict(
            min_landmark_decisions=cfg.min_landmark_decisions,
            min_landmark_dependent_junctions=cfg.min_landmark_dependent_junctions)
        # Don't open the voxel file until a candidate passes the cheap filters.
        if batch is None:
            batch = _InstructionBatch(world, instructions)
        try:
            output = batch.generate(candidate)
        except _LandmarkShortfall as exc:
            return exc.reason
        record = output.routes[0]
        labels = _instruction_stats(record)
        if labels["nearest_turns"] < plan["instruction_limits"]["min_road_relation_turns"]:
            return "too_few_road_relation_turns"
        trajectories.add(key)
        accepted.append(dict(route_id=candidate["route_id"], path=path, environment=surroundings,
                             obstacle=obstacle_stats(candidate, record), instruction=labels))
        if manifest.get("interactions"):
            accepted[-1]["interactions"] = dict(
                kinds=[g["kind"] for g in candidate.get("interactions", ())],
                hint=record.get("interaction_hint"))
        if combined is None:
            combined = output
        else:
            combined.routes.append(record)
        return None

    routes, report = _plan_routes(cfg, world.geometry, manifest, accept=accept, world=world)
    # Release the voxel grid and cached views before independent on-disk replay.
    batch = None
    world.release_visibility()
    report["difficulty"] = dict(plan=plan, environment=world.environment, routes=accepted)
    if report["failed_routes"]:
        # Deliberately leave no routes.json, instructions or .complete in this folder.
        _save(folder/"generation_report.json", report)
        raise ValueError(f"Only {len(accepted)}/{cfg.num_routes} routes qualified. "
                         f"Original constraints retained. See {folder/'generation_report.json'} "
                         f"for rejection counts {report['failure_reasons']}")
    write_batch(folder, routes, report)
    combined.save()
    receipt = verify_instructions(instructions)
    (folder/".complete").touch(exist_ok=False)
    return dict(map_dir=str(root), routes_path=str(folder/"routes.json"),
                report_path=str(folder/"generation_report.json"),
                instructions_path=str(instructions.output_path), levels=levels,
                world_seed=plan["world"]["seed"], num_routes=receipt["num_routes"],
                num_instructions=receipt["num_instructions"],
                return_to_start=instructions.return_to_start, routes=accepted)
