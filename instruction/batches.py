"""Keep published difficulty batches immutable and bind alternative prompts to their source."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def digest(data):
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def instruction_stats(record):
    first = record["instructions"][0]
    counts = first.get("road_relation_counts", {})
    landmark = first.get("landmark_counts", {})
    nearest = [e for e in record["events"] if "road_relation" in e["metadata"]]
    return dict(granularity=first["granularity"], sentences=len(first["sentences"]),
                variants=len(record["instructions"]), eligible=counts.get("eligible", 0),
                ordinals=[dict(rank=e["metadata"]["building_ordinal"],
                               template_id=e["metadata"]["ordinal_template_id"],
                               side=e["metadata"]["ordinal_side"], route_index=e["route_index"])
                          for e in record["events"] if "building_ordinal" in e["metadata"]
                          and e["metadata"]["landmark"]["status"] == "selected"],
                nearest=len(nearest), nearest_turns=sum(e["slots"]["direction"] != "straight"
                                                       for e in nearest),
                landmark_decisions=landmark.get("landmark_decisions"),
                dependent_junctions=landmark.get("landmark_dependent_junctions"))


def profile_report(routes_path, routes):
    path = Path(routes_path)
    report_file = path.with_name("generation_report.json")
    if path.name != "routes.json" or not isinstance(routes, dict) or "routes" not in routes:
        return None
    report = json.loads(report_file.read_bytes()) if report_file.is_file() else {}
    if "difficulty" in report:
        return report
    if any("difficulty" in r for r in routes["routes"]):
        raise ValueError(f"Missing difficulty report for {path}")
    return None


def _check_source(manifest, routes, report):
    from route_generation.long_route import sampling_digest

    profile = report["difficulty"]
    if (report.get("failed_routes") != 0 or len(profile["routes"]) != len(routes["routes"])
            or "sampling_config" not in report
            or report.get("sampling_digest") != sampling_digest(manifest, report["sampling_config"], routes)):
        raise ValueError("Difficulty batch: map or routes differ from generation_report.json")
    for route, row in zip(routes["routes"], profile["routes"]):
        if route.get("difficulty") != profile["plan"]["levels"] or route["route_id"] != row["route_id"]:
            raise ValueError(f"Difficulty batch: inconsistent levels or route ID for {route['route_id']}")


def _revision(folder, report, document):
    plan = report["difficulty"]["plan"]
    config = document["config"]
    levels = dict(plan["levels"], instruction=config.get("instruction_difficulty", "custom"))
    if config.get("return_to_start", False) != plan["instruction"]["return_to_start"]:
        levels["memory"] = "custom"
    return dict(source_batch=folder.name, report_sha256=digest(report), levels=levels,
                instructions_sha256=digest({k: v for k, v in document.items() if k != "revision"}),
                routes=[dict(route_id=r["route_id"], instruction=instruction_stats(r))
                        for r in document["routes"]])


def prepare_revision(result, routes_path, manifest, routes):
    """Reserve a new prompt version only after every route rendered successfully."""
    report = profile_report(routes_path, routes)
    if report is None:
        return
    folder = Path(routes_path).parent
    if not (folder / ".complete").is_file():
        raise ValueError(f"Incomplete difficulty batch: {folder}")
    _check_source(manifest, routes, report)
    if (result.output_path.parent == folder / "instructions"
            or result.output_path.parent.parent == folder / "instruction_versions"):
        root = folder / "instruction_versions"
        root.mkdir(exist_ok=True)
        number = 1
        while True:
            dest = root / f"version_{number:06d}"
            try:
                dest.mkdir()
            except FileExistsError:
                number += 1
            else:
                break
        result.output_path = dest / result.output_path.name
        result.config["output_dir"] = str(dest)
    result.revision = _revision(folder, report, result.to_dict())


def protect_published_file(destination):
    """Also protect direct GenerationResult.save(...) calls, including explicit paths."""
    folder = destination.parent.parent
    if folder.name == "instruction_versions" and destination.exists():
        raise FileExistsError(f"Instruction version already exists: {destination}")
    if destination.parent.name == "instructions" and (folder / ".complete").is_file():
        path = folder / "generation_report.json"
        if path.is_file() and "difficulty" in json.loads(path.read_bytes()):
            raise FileExistsError(f"Published difficulty instructions are immutable: {destination}. "
                                  "Use generate_instructions or a different output directory.")


def verify_profile(routes_path, instructions_path, manifest, routes, document, *, publishing=False):
    """Check the experiment axes as well as the instruction file's own replay settings."""
    report = profile_report(routes_path, routes)
    if report is None:
        if "revision" in document:
            raise ValueError("Instruction revision requires its original difficulty batch")
        return None
    folder = Path(routes_path).parent
    if not publishing and not (folder / ".complete").is_file():
        raise ValueError(f"Incomplete difficulty batch: {folder}")
    _check_source(manifest, routes, report)
    profile = report["difficulty"]
    plan = profile["plan"]
    settings = document["config"]
    if "revision" in document:
        expected = _revision(folder, report, document)
        if (Path(instructions_path).parent == folder / "instructions"
                or document["revision"] != expected):
            raise ValueError("Instruction revision does not match its source, settings or labels")
        levels = expected["levels"]
    else:
        levels = plan["levels"]
        defaults = dict(return_to_start=False, obstacle_hint="off", interaction_hint="explicit",
                        hint_probability=0.5, wording_set="classic")
        for key, value in plan["instruction"].items():
            if settings.get(key, defaults.get(key)) != value:
                raise ValueError(f"Difficulty batch: {key} disagrees with generation_report.json")
        if "instructions_sha256" in profile and profile["instructions_sha256"] != digest(document):
            raise ValueError("Difficulty batch: instructions changed after publication")
    if len(document["routes"]) != len(profile["routes"]):
        raise ValueError("Difficulty batch: instruction count differs from route count")
    for item, row in zip(document["routes"], profile["routes"]):
        if (item["route_id"] != row["route_id"]
                or len(item["instructions"]) != settings["num_variants"]
                or any(v.get("instruction_difficulty", "custom") != levels["instruction"]
                       for v in item["instructions"])):
            raise ValueError(f"Difficulty batch: inconsistent labels for {row['route_id']}")
        if "revision" not in document:
            stats = instruction_stats(item)
            # Older reports predate some of the optional counters.
            if any(stats.get(k) != v for k, v in row["instruction"].items()):
                raise ValueError(f"Difficulty batch: incorrect instruction statistics for {row['route_id']}")
    return levels
