"""Retry only rejected routes, then publish a new, matched route/instruction batch."""

from collections import Counter
import json
import random

from .config import RouteConfig

from instruction.generator import _LandmarkShortfall, InstructionGenerationError
from common.route_batches import reserve_output

from .long_route import (
    _generate_one_route, _load_inputs, _plan_routes, _route_key, _sampling_context,
    sampling_digest, sampling_options, write_batch,
)


def _restore(map_dir, manifest, data, report, world=None):
    """Use recorded constraints. For old reports require exact deterministic replay."""
    defaults = RouteConfig.from_map_dir(map_dir)
    keys = sampling_options(defaults).keys()
    options = report.get("sampling_config")
    if not isinstance(options, dict) or "route_diversity" not in options:
        keys = keys - {"route_diversity"}
    if isinstance(options, dict) and "min_dynamic_obstacles" in options:
        keys = keys | {"min_dynamic_obstacles"}
    extra = {"min_interactions", "max_interactions", "required_interactions"}
    if isinstance(options, dict) and not manifest.get("interactions") and extra.isdisjoint(options):
        keys = keys - extra
    legacy = "sampling_config" not in report and "sampling_digest" not in report
    if legacy:
        options = {k: report[k] for k in keys if k in report}
        options["num_routes"] = report["requested_routes"]
    # Older signed straight-road reports lack both diagonal settings. Check the
    # original digest before allowing RouteConfig to fill their defaults.
    elif (not isinstance(options, dict)
          or (options.keys() != keys and (
              manifest["road_network"].get("geometry") == "diagonal"
              or options.keys() != keys - {"min_diagonal_segments", "max_diagonal_segments"}))
          or sampling_digest(manifest, options, data) != report.get("sampling_digest")):
        raise ValueError("Sampling settings, manifest or routes changed. Regenerate the route batch.")
    config = RouteConfig.from_map_dir(map_dir, **{"route_diversity": "off", **options})
    if world is None:
        geometry, current = _load_inputs(config)
    else:
        world.check_route_config(config)
        geometry = world.geometry
        current = json.loads(config.manifest_path.read_bytes())
    if (current != manifest or data["world_id"] != config.world_id
            or len(data["routes"]) != config.num_routes):
        raise ValueError("Resampling requires the original map and a complete route batch")
    if legacy:
        original, replay = _plan_routes(config, geometry, manifest, world=world)
        if original != data or any(replay.get(k) != v for k, v in report.items()):
            raise ValueError("Cannot reproduce old sampling settings. Regenerate routes with the original options.")
        report.update(replay)
        report["sampling_config_source"] = "legacy_defaults_replayed"
    return config, geometry


class BatchResampler:
    """Created lazily on the first recoverable rejection, once per instruction job."""

    def __init__(self, instruction, manifest, data, error, *, world=None):
        source = instruction.routes_path
        report_path = source.with_name("generation_report.json")
        if (source.name != "routes.json" or not report_path.is_file()
                or not isinstance(data, dict) or "routes" not in data
                or instruction.manifest_path != instruction.map_dir / "manifest.json"):
            raise error
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if "difficulty" in report:
            # The generic generator does not enforce path, environment and memory
            # filters. Never replace a profiled path with an unfiltered one.
            raise InstructionGenerationError(error.world_id, error.route_id, ValueError(
                f"{error.reason}. Retry via difficulty --reuse-world to preserve the five axes."))
        if (report.get("failed_routes") != 0 or report.get("world_id") != data.get("world_id")
                or report.get("seed") != data.get("seed")
                or report.get("requested_routes") != len(data["routes"])):
            raise error
        self.config, geometry = _restore(instruction.map_dir, manifest, data, report, world)
        if any(r.get("world_id") != self.config.world_id or r.get("route_id") != f"route_{i:06d}"
               for i, r in enumerate(data["routes"], 1)):
            raise ValueError("Unexpected route identities in sampling batch")
        _, self.graph, _, self.index, self.requirements, self.landmarks = _sampling_context(
            self.config, geometry, manifest, world=world)
        self.geometry = geometry
        self.instruction = instruction
        self.manifest = manifest
        self.data = data
        self.report = report
        self.changes = []
        # Include all original routes, even those not yet rendered. Never steal a later slot.
        self.seen = {_route_key(r) for r in data["routes"]}
        self.paths = {key[1] for key in self.seen}

    def replace(self, original, error, render):
        route_id = original["route_id"]
        slot = int(route_id.removeprefix("route_"))
        seed = f"{self.config.seed}:{route_id}:{original['seed']}:instructions"
        record = None
        rejected = Counter({error.reason: 1})

        def accept(candidate):
            nonlocal record
            if _route_key(candidate)[1] in self.paths:
                return "duplicate_path"
            try:
                record = render(candidate, original["world_id"], route_id)
            except _LandmarkShortfall as retry:
                rejected[retry.reason] += 1
                return retry.reason
            return None

        route, failures = _generate_one_route(
            graph=self.graph, geometry=self.geometry, config=self.config, rng=random.Random(seed),
            route_index=slot, seen_routes=self.seen.copy(), index=self.index, landmarks=self.landmarks,
            requirements=self.requirements, accept=accept)
        if route is None:
            detail = ValueError(f"{error.reason} in variant {error.variant_id}. "
                                f"Resampling failed (limit {self.config.max_sampling_attempts}): "
                                f"{dict(failures)}. Original batch unchanged.")
            raise InstructionGenerationError(error.world_id, route_id, detail) from error
        self.data["routes"][slot - 1] = route
        key = _route_key(route)
        self.seen.add(key)
        self.paths.add(key[1])
        self.changes.append(dict(route_id=route_id, old_seed=original["seed"], new_seed=route["seed"],
                                 retry_seed=seed, rejected_variant=error.variant_id,
                                 attempts=sum(failures.values())+1, failures=dict(failures),
                                 instruction_rejections=dict(rejected)))
        return record

    def publish(self, result):
        config = self.instruction
        report = self.report
        if "diversity" in report:
            # The old overlap statistics no longer describe the repaired paths.
            report["diversity_before_resampling"] = report.pop("diversity")
        report.setdefault("instruction_resampling", []).append(dict(
            source=config.routes_path.parent.name, instruction_seed=config.seed,
            landmark_mode=result.config["landmark_mode"], changes=self.changes))
        report["sampling_digest"] = sampling_digest(self.manifest, report["sampling_config"], self.data)
        if "diagonal_counts" in report:
            report["diagonal_counts"] = [r["diagonal_segments"] for r in self.data["routes"]]
        if "obstacle_counts" in report:
            report["obstacle_counts"] = [len(r.get("obstacles", [])) for r in self.data["routes"]]
        if "interaction_counts" in report:
            report["interaction_counts"] = [len(r.get("interactions", [])) for r in self.data["routes"]]
        if "dynamic_obstacle_counts" in report:
            report["dynamic_obstacle_counts"] = [len(r.get("dynamic_obstacles", [])) for r in self.data["routes"]]
        export = config.output_dir not in (config.routes_path.parent / "instructions",
                                           config.map_dir / "instructions")
        if export and (config.output_dir.parent / "routes.json").is_file():
            raise ValueError("Cannot export replacement instructions into another route batch")
        folder, _ = reserve_output(config.map_dir, config.map_dir / "routes")
        routes_path, _ = write_batch(folder, self.data, report)
        output = folder / "instructions" / config.output_path.name
        result.config.update(routes_path=str(routes_path), output_dir=str(output.parent))
        result.output_path = output
        result.save()
        # Also honor a separate export destination without overwriting old paired files.
        if export:
            result.save(config.output_path)
        (folder / ".complete").touch(exist_ok=False)
