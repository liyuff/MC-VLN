"""Build only complete batches. No second, unconstrained route resampling pass."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

from instruction import InstructionConfig, RouteContext, verify_instructions
from instruction.batches import digest, instruction_stats
from instruction.generator import _InstructionBatch, _LandmarkShortfall
from common.world_context import WorldContext
from common.route_batches import reserve_output
from route_generation.config import RouteConfig
from route_generation.long_route import _plan_routes, write_batch
from .environment import route_environment
from .obstacles import obstacle_stats
from world_generation.obstacles import GAP_MODES
from .path_levels import path_stats


class InsufficientRoutes(ValueError):
    """Sampling or a map-level check ruled out publishing this incomplete batch."""

    def __init__(self, path, report):
        self.path = path
        self.generated = report["generated_routes"]
        self.rejections = report["failure_reasons"]
        super().__init__(
            f"Only {self.generated}/{report['requested_routes']} routes qualified. "
            f"Original constraints retained. See {path} for rejection counts {report['failure_reasons']}")


def _save(path, data):
    with path.open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def _map_fingerprint(root):
    # The generator verifies the save before publishing it. Cover the playable
    # chunks as well as the two inputs used by the offline route planner.
    regions = sorted((root / "world/region").glob("*.mca"))
    if not regions:
        raise ValueError("World settings or files changed: missing world/region/*.mca")
    paths = [root / name for name in ("manifest.json", "voxels.npz", "world/level.dat")]
    paths.extend(regions)
    pack = root / "world/datapacks/mcvln_dynamic"
    if pack.is_dir():
        paths.extend(sorted(p for p in pack.rglob("*") if p.is_file()))
    files = {}
    for path in paths:
        key = path.relative_to(root).as_posix()
        try:
            with path.open("rb") as stream:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError as exc:
            raise ValueError(f"World settings or files changed: cannot read {key}") from exc
        files[key] = digest.hexdigest()
    return files


def _check_world_files(root, previous):
    actual = _map_fingerprint(root)
    expected = previous["files"]
    if previous.get("version") is None and not any(k.startswith("world/region/") for k in expected):
        # Before v2, static maps did not record level.dat either. Only accept
        # the exact legacy key set, then verify the actual chunks independently.
        legacy = {k: v for k, v in actual.items() if not k.startswith("world/region/")}
        if not (root / "world/datapacks/mcvln_dynamic").is_dir():
            legacy.pop("world/level.dat")
        if expected == legacy:
            result = subprocess.run(
                [sys.executable, "-B", "-m", "generation", "verify-map", "--map-dir",
                 str(root), "--json-stdout"],
                cwd=Path(__file__).resolve().parents[1] / "world_generation",
                capture_output=True, text=True, encoding="utf8", errors="replace")
            if result.returncode or json.loads(result.stdout).get("status") != "ok":
                raise ValueError("World settings or files changed: " + (result.stderr or result.stdout)[-800:])
            return
    if actual != expected or previous.get("version", 2) != 2:
        changed = sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
        raise ValueError(f"World settings or files changed: {', '.join(changed[:4]) or 'unknown version'}. "
                         "Choose a new map directory.")


def _world(root, options, reuse):
    record = root / "difficulty_world.json"
    if reuse:
        previous = json.loads(record.read_bytes())
        # Pre-switch worlds used the full pool. They can accept new off batches,
        # but never acquire a fabricated ordinal row by changing a flag.
        if "ordinal_mode" in options:
            previous["options"].setdefault("ordinal_mode", "off")
        if previous["options"] != options:
            raise ValueError("World settings or files changed. Choose a new map directory.")
        _check_world_files(root, previous)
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
    _save(record, dict(version=2, options=options, files=_map_fingerprint(root)))


def _route_features(route, network, forks):
    """Count only features traversed on the outbound leg, not just on the map."""
    ids = route["anchor_ids"]
    path = route["path_world"]
    bridge = network.get("bridge", {}).get("road_segment_id")
    crossed = bridge is not None and bridge in route["road_segment_ids"]
    indices = [i for i in range(1, len(ids)-1) if forks.get(ids[i]) == ids[i-1]]
    heights = [p[1] for p in path]
    bridge_indices = set()
    if crossed:
        start = 0
        for length, sid in zip(route["edge_distances"], route["road_segment_ids"]):
            if sid == bridge:
                bridge_indices.update(range(start, start+length))
            start += length
    steps = [b-a for i, (a, b) in enumerate(zip(heights, heights[1:])) if i not in bridge_indices]
    return dict(low_y=min(heights), high_y=max(heights), ascent=sum(max(s, 0) for s in steps),
                descent=sum(max(-s, 0) for s in steps), fork_count=len(indices), bridge=crossed)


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
    if bool(plan["world"].get("dynamic_types")) != bool(manifest.get("dynamic_obstacles")):
        raise ValueError("World dynamic settings do not match the requested plan.")
    scene = world.scene
    levels = plan["levels"]
    network = manifest.get("road_network", {})
    forks = {"road:"+n["node_id"]: "road:"+n["stem_node"] for n in network.get("nodes", ())
             if n.get("junction_type") == "y_fork"}
    required_feature = plan.get("path_limits", {}).get("require_feature")
    measure = required_feature or forks or "bridge" in network or "terrain" in manifest.get("spec", {})
    required_gaps = set(GAP_MODES.get(plan["world"].get("obstacle_mode"), ()))
    folder, _ = reserve_output(root, cfg.output_dir)
    instructions = InstructionConfig(root, routes_path=folder / "routes.json",
                                     ordinal_mode=plan["world"].get("ordinal_mode", "off"),
                                     **plan["instruction"])
    selected = {}
    trajectories = set()
    batch = None
    ordinal_views = None
    if scene.ordinal_mode == "on" and cfg.route_diversity == "prefer":
        # Check the mandatory counting cue once before spending a per-route
        # search budget on a map with no viable approach.
        batch = _InstructionBatch(world, instructions)
        ordinal_views = batch.planner.visibility

    def accept(candidate):
        nonlocal batch
        if required_gaps and not required_gaps.issubset(
                ob.get("template_id") for ob in candidate.get("obstacles", ())):
            return "missing_gap_template"
        # One snapshot per attempt: a retry can have the same route_id and a different path.
        context = RouteContext.build(scene, candidate)
        # Multiple anchors may refer to the same cells. Keep one demonstration.
        if context.trajectory in trajectories:
            return "duplicate_trajectory"
        if measure:
            metrics = _route_features(candidate, network, forks)
            if required_feature == "slope" and metrics["ascent"] + metrics["descent"] == 0:
                return "no_slope_on_route"
            if required_feature == "fork" and not metrics["fork_count"]:
                return "no_forward_fork_on_route"
            if required_feature == "bridge" and not metrics["bridge"]:
                return "no_bridge_on_route"
        path, reason = path_stats(scene, candidate, levels["route"], levels["memory"], route_context=context)
        if reason:
            return reason
        surroundings, reason = route_environment(scene, candidate, levels["environment"], route_context=context)
        if reason:
            return reason
        candidate["difficulty"] = dict(levels)
        candidate["landmark_requirements"] = dict(
            min_landmark_decisions=cfg.min_landmark_decisions,
            min_landmark_dependent_junctions=cfg.min_landmark_dependent_junctions)
        # Other maps only load voxels after the cheap filters.
        if batch is None:
            batch = _InstructionBatch(world, instructions)
        try:
            output = batch.generate(candidate, route_context=context)
        except _LandmarkShortfall as exc:
            return exc.reason
        record = output.routes[0]
        labels = instruction_stats(record)
        if labels["nearest_turns"] < plan["instruction_limits"]["min_road_relation_turns"]:
            return "too_few_road_relation_turns"
        trajectories.add(context.trajectory)
        row = dict(route_id=candidate["route_id"], path=path, environment=surroundings,
                   obstacle=obstacle_stats(candidate, record), instruction=labels)
        if measure:
            row["features"] = metrics
        if manifest.get("dynamic_obstacles"):
            row["dynamic_obstacles"] = [o["kind"] for o in candidate.get("dynamic_obstacles", ())]
        if manifest.get("interactions"):
            row["interactions"] = dict(
                kinds=[g["kind"] for g in candidate.get("interactions", ())],
                hint=record.get("interaction_hint"))
        # Replace a slot only after the alternative meets every original constraint.
        selected[candidate["route_id"]] = row, output
        return None

    routes, report = _plan_routes(cfg, world.geometry, manifest, accept=accept, world=world,
                                  ordinal_views=ordinal_views)
    # Release the voxel grid and cached views before independent on-disk replay.
    batch = ordinal_views = None
    world.release_visibility()
    accepted = [selected[r["route_id"]][0] for r in routes["routes"]]
    report["difficulty"] = dict(plan=plan, environment=world.environment, routes=accepted)
    if report["failed_routes"]:
        # Deliberately leave no routes.json, instructions or .complete in this folder.
        _save(folder/"generation_report.json", report)
        raise InsufficientRoutes(folder / "generation_report.json", report)
    outputs = [selected[r["route_id"]][1] for r in routes["routes"]]
    combined = outputs[0]
    combined.routes[:] = [o.routes[0] for o in outputs]
    report["difficulty"]["instructions_sha256"] = digest(combined.to_dict())
    write_batch(folder, routes, report)
    combined.save()
    receipt = verify_instructions(instructions, _publishing=True)
    (folder/".complete").touch(exist_ok=False)
    return dict(map_dir=str(root), routes_path=str(folder/"routes.json"),
                report_path=str(folder/"generation_report.json"),
                instructions_path=str(instructions.output_path), levels=levels,
                world_seed=plan["world"]["seed"], num_routes=receipt["num_routes"],
                num_instructions=receipt["num_instructions"],
                return_to_start=instructions.return_to_start, routes=accepted)
