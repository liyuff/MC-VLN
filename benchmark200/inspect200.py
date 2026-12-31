"""Independent read-back of single-route bundles. No capture or model calls."""

import json
import sys
from pathlib import Path

from common.world_context import WorldContext
from dataset_tools.partition import layout_key
from dataset_tools.validation import check_path
from difficulty.obstacles import obstacle_stats
from difficulty.path_levels import path_stats
from difficulty.pipeline import _check_world_files
from instruction import InstructionConfig, verify_instructions
from instruction.batches import digest, instruction_stats
from instruction.count_prompts import navigation_only
from instruction.return_to_start import return_route

MIX = {"E07": 2, "M08": 3, "H08": 4, "H09": 5}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path):
    return json.loads(path.read_bytes())


def _targets(task):
    slot, skills, medium = task["slot"], task["skills"], task["medium"]
    level = "EMH".index(slot[0]) + 1
    if slot in MIX:
        _require(
            len(set(skills)) == len(skills) == MIX[slot]
            and set(skills) <= set("ABCDE" if level == 1 else "ABCDEF"),
            "Invalid Mix membership",
        )
        _require(
            len(set(medium)) == len(medium) == level - 1
            and set(medium) <= set(skills) & set("ABCF")
            and ("F" in skills) == ("F" in medium),
            "Invalid Mix strengths",
        )
        return {s: 1 + int(s in medium) for s in skills}
    index = int(slot[1:]) - 1
    _require(
        0 <= index <= 6 and skills == ("", *"ABCDEF")[index] and not medium,
        "Single-skill task and slot disagree",
    )
    return {s: level for s in skills}


def _geometry(slot, path, labels, targets):
    if "F" not in targets and not slot.endswith("01"):
        return
    level = targets.get("F", "EMH".index(slot[0]) + 1)
    lo, hi, tlo, thi = [(60, 100, 1, 3), (110, 180, 3, 5), (200, 300, 6, 9)][level - 1]
    _require(
        lo <= path["num_steps"] <= hi and tlo <= path["turns"] <= thi,
        "Base or memory route outside the length or turn band",
    )
    if level > 1:
        _require(path["decisions"] >= level, "Too few route choices")
    if "F" not in targets:
        lo, hi = [(0, 1), (2, 3), (4, 6)][level - 1]
        _require(lo <= labels["landmark_decisions"] <= hi, "Base landmark count")


def _language(targets, world, route, path, record, config):
    (variant,) = record["instructions"]
    _require(
        variant["variant_id"] == 0
        and variant["language"] == "en"
        and variant["text"].strip()
        and variant["text"] == " ".join(c["text"] for c in variant["sentences"]),
        "Invalid English variant",
    )
    cues = [c for c in variant["sentences"] if c["group_id"] == "RETURN_TO_START"]
    returning = "F" in targets
    _require(
        len(cues) == int(returning)
        and (
            not returning
            or (
                cues[0] == variant["sentences"][-1]
                and cues[0]["path_span"] == [path["num_steps"], path["total_steps"]]
                and record["turnaround_index"] == path["num_steps"]
            )
        ),
        "Return cue mismatch",
    )
    spatial, counts = [], []
    for event in record["events"]:
        meta = event["metadata"]
        if "road_relation" in meta:
            rel = meta["road_relation"]
            distances = sorted(rel["distances"].values())
            _require(
                len(distances) >= 2
                and distances[0] <= 12
                and distances[1] - distances[0] >= 3
                and rel["distances"][event["source_ids"]["outgoing_segment_id"]] == distances[0],
                "Nearest exit not independently distinguishable",
            )
            spatial.append(
                dict(
                    node=event["source_ids"]["node_id"],
                    step=event["route_index"],
                    nearest=distances[0],
                    gap=distances[1] - distances[0],
                )
            )
        if meta.get("building_ordinal") and meta["landmark"]["status"] == "selected":
            counts.append(event)
    _require(
        len({x["node"] for x in spatial}) == len(spatial) == targets.get("A", 0),
        "Spatial decision count or duplicate node",
    )
    _require(len(counts) == int("B" in targets), "Ordinal decision count")
    if not counts:
        return spatial, None
    (event,) = counts
    meta = event["metadata"]
    _require(
        config.get("count_prompt_version") == variant.get("count_prompt_version") == 2, "Missing v2 count cue"
    )
    navigation_only(route, record["events"], variant)
    rank = targets["B"] + 1
    ids, indices = meta["counted_building_ids"], meta["counted_building_indices"]
    spans = meta["counted_visible_spans"]
    _require(
        meta["landmark"]["role"] == "decision"
        and event["route_index"] in path["turn_indices"]
        and meta["building_ordinal"] == rank == len(set(ids)) == len(ids) == len(indices) == len(spans)
        and indices == sorted(set(indices))
        and ids[-1] == event["source_ids"]["building_id"]
        and indices[-1] == event["route_index"],
        "Ordinal not controlling the intended turn",
    )
    buildings = {b["instance_id"]: b for b in world.manifest["buildings"]}
    for key, i, span in zip(ids, indices, spans, strict=True):
        building = buildings[key]
        box = building["bbox"]
        x, _, z = route["path_world"][i]
        a, _, b = route["path_world"][i - 1]
        dx, dz = ((box["min"][j] + box["max"][j]) / 2 - pos for j, pos in ((0, x), (2, z)))
        cross = (x - a) * dz - (z - b) * dx
        _require(
            building["template_id"] == meta["ordinal_template_id"]
            and cross
            and ("right" if cross > 0 else "left") == meta["ordinal_side"]
            and 0 <= span[0] < span[1] <= i,
            "Counted instance, side or visibility mismatch",
        )
    return spatial, dict(
        rank=rank,
        side=meta["ordinal_side"],
        ids=ids,
        indices=indices,
        visible_spans=spans,
        from_index=meta["count_from_index"],
        version=2,
    )


def _obstacles(targets, route, row):
    static = [x["kind"] for x in route.get("obstacles", [])]
    dynamic = [x["kind"] for x in route.get("dynamic_obstacles", [])]
    gates = route.get("interactions", [])
    kinds = [g["kind"] for g in gates]
    gaps = [g["path_index"] - g["branch_index"] for g in gates if "branch_index" in g]
    _require(
        len(static) == targets.get("C", 0) and (len(static) < 2 or set(static) == {"jump", "bypass"}),
        "Static obstacle mix",
    )
    _require(len(set(dynamic)) == len(dynamic) == targets.get("D", 0), "Dynamic obstacle mix")
    _require(len(gates) == len({g["interaction_id"] for g in gates}) == targets.get("E", 0), "Gate count")
    _require(
        row.get("dynamic_obstacles", []) == dynamic and row.get("interactions", {}).get("kinds", []) == kinds,
        "Reported hazards differ",
    )
    if len(gates) == 1:
        _require(kinds[0] in {"wooden_door", "button"}, "Single gate type")
    elif len(gates) == 2:
        _require(set(gaps) & {2, 3}, "Missing medium trigger distance")
    elif len(gates) == 3:
        _require(len(set(kinds)) >= 2 and set(gaps) & {4, 5}, "Hard gate types or distance")
    return dict(static=static, dynamic=dynamic, gates=kinds, trigger_gaps=gaps)


def inspect_map(task, dest: Path) -> dict:
    """Verify the original batch on disk and return static evidence only."""
    work = Path(__file__).resolve().parents[1]
    # The standalone world generator imports its siblings by top-level name.
    directory = str(work / "world_generation")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    from generation import verify_generated_map

    for mod in ("generation", "difficulty", "dataset_tools", "instruction", "common"):
        if not Path(sys.modules[mod].__file__).resolve().is_relative_to(work):
            raise RuntimeError(f"{mod} loaded outside the project")
    dest = Path(dest).resolve()
    targets = _targets(task)
    returning = "F" in targets
    batch = dest / "routes" / "batch_000001"
    _require((batch / ".complete").is_file(), "Incomplete difficulty batch")
    report = _read(batch / "generation_report.json")
    _require(
        report["requested_routes"] == report["generated_routes"] == report["validation_passed"] == 1
        and report["failed_routes"] == 0,
        "Expected one validated route",
    )
    profile = report["difficulty"]
    (row,) = profile["routes"]
    (route,) = _read(batch / "routes.json")["routes"]
    cfg = InstructionConfig(
        dest, routes_path=batch / "routes.json", output_dir=batch / "instructions", return_to_start=returning
    )
    doc = _read(cfg.output_path)
    (record,) = doc["routes"]
    (variant,) = record["instructions"]
    _require(profile["instructions_sha256"] == digest(doc), "Published instruction hash mismatch")
    _require(
        route["route_id"] == record["route_id"] == row["route_id"] == variant["route_id"]
        and route["world_id"] == record["world_id"] == variant["world_id"] == dest.name,
        "Route or world ID mismatch",
    )
    receipt = _read(dest / "difficulty_world.json")
    _check_world_files(dest, receipt)
    _require(verify_generated_map(dest)["status"] == "ok", "Map verification failed")
    world = WorldContext.load(dest)
    manifest = world.manifest
    _require(
        manifest["spec"]["style"] == task["style"]
        and receipt["options"] == profile["plan"]["world"]
        and manifest["seed"] == receipt["options"]["seed"],
        "World configuration mismatch",
    )
    scene = world.geometry, world.obstacles
    check_path(scene, route)
    if returning:
        check_path(scene, return_route(route, record))
    levels = profile["plan"]["levels"]
    path, reason = path_stats(world.scene, route, levels["route"], levels["memory"])
    _require(
        not reason
        and path == row["path"]
        and path["return_to_start"] == returning
        and path["total_steps"] == record["num_steps"],
        reason or "Route geometry or memory mismatch",
    )
    verified = verify_instructions(cfg)
    labels = instruction_stats(record)
    _require(
        verified["num_routes"] == verified["num_instructions"] == 1
        and labels == row["instruction"]
        and obstacle_stats(route, record) == row["obstacle"],
        "Recomputed statistics mismatch",
    )
    _geometry(task["slot"], path, labels, targets)
    spatial, ordinal = _language(targets, world, route, path, record, doc["config"])
    hazards = _obstacles(targets, route, row)
    layout = layout_key(manifest, dest.name)
    # A reversed traversal or retrace cue cannot turn one walk into a new sample.
    xz = [(x, z) for x, _, z in route["path_world"]]
    return dict(
        text=variant["text"],
        steps=path["num_steps"],
        turns=path["turns"],
        decisions=path["decisions"],
        route=route["route_id"],
        layout=layout,
        fingerprint=digest([layout, min(xz, xz[::-1])]),
        total_steps=path["total_steps"],
        return_to_start=returning,
        landmark_decisions=labels["landmark_decisions"],
        spatial=spatial,
        ordinal=ordinal,
        hazards=hazards,
        instructions_sha256=profile["instructions_sha256"],
        sampling_digest=report["sampling_digest"],
    )
