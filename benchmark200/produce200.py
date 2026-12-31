"""Generate one world, one outbound route and one English instruction per attempt.

The unmodified difficulty pipeline samples, writes and verifies the result.
Task-specific rejections are included in its sampling report.
"""

from pathlib import Path
from threading import Lock
from unittest.mock import patch

from difficulty import pipeline
from difficulty.profiles import make_plan
from instruction.generator import _InstructionBatch, _LandmarkShortfall

_LOCK = Lock()
_ROOT = Path(__file__).resolve().parents[1]
_MIX_SIZE = {"E07": 2, "M08": 3, "H08": 4, "H09": 5}
_LANDMARK_RANGE = {"E01": (0, 1), "M01": (2, 3), "H01": (4, 6)}


def _settings(task, seed):
    slot, skills = task["slot"], task["skills"]
    tier = "EMH".index(slot[0]) + 1
    mix = slot in _MIX_SIZE
    medium = task.get("medium", "")
    if mix:
        if (
            len(set(skills)) != _MIX_SIZE[slot]
            or len(set(skills)) != len(skills)
            or set(skills) - set("ABCDEF")
            or set(medium) - (set(skills) & set("ABCF"))
            or len(set(medium)) != len(medium)
            or len(medium) != tier - 1
            or ("F" in skills) != ("F" in medium)
        ):
            raise ValueError(f"Invalid mix {task}")
    else:
        singles = {f"{slot[0]}{i:02}": s for i, s in enumerate(("", *"ABCDEF"), 1)}
        if singles.get(slot) != skills:
            raise ValueError(f"Invalid single task {task}")

    def strength(letter):
        if letter not in skills:
            return 0
        return 1 + int(letter in medium) if mix else tier

    a, b, c, d, e = [strength(x) for x in "ABCDE"]
    route = ("easy", "medium", "hard")[tier - 1]
    if (mix and tier > 1) or slot == "H03":
        route = "medium"
    # Four different physical requirements compete for street segments. Allow
    # long one-way routes here. Every mixed return still uses medium geometry.
    if tier == 3 and set("BCDE") <= set(skills) and "F" not in skills:
        route = "hard"
    env = "medium" if mix or (tier > 1 and skills not in ("D", "E", "F")) else "easy"
    obstacle = "easy" if not c else "medium" if mix or c == 1 else "hard"
    options = dict(
        difficulty="easy",
        overrides=dict(
            route=route, environment=env, obstacle=obstacle, memory="hard" if "F" in skills else "easy"
        ),
        seed=seed,
        route_seed=seed,
        instruction_seed=42,
        num_routes=1,
        num_variants=1,
        style=task["style"],
        landmark_set="expanded",
        wording_set="expanded",
        granularity="natural",
        max_sampling_attempts=2200 if mix or tier == 3 else 1200,
        road_relation_probability=0.0,
        min_road_relation_decisions=a,
        min_road_relation_turns=int(skills == "A"),
        obstacle_hint="on" if c or d else "off",
    )
    if b:
        options.update(ordinal_mode="on", ordinal_count=b + 1)
    if d:
        options.update(dynamic_types="all", min_dynamic_obstacles=d)
    if e:
        kinds = ("wooden_door", "wooden_door,lever", "wooden_door,lever,button")[e - 1]
        options.update(
            interaction_mode="on",
            interaction_types=kinds,
            interaction_hint="explicit",
            min_interactions=e,
            max_interactions=e,
            required_interactions=kinds,
            max_trigger_distance=3 if e == 2 else 5,
        )
    plan = make_plan(**options)
    if c:
        plan["route"].update(
            min_obstacles=c, max_obstacles=c, required_obstacles=("jump", "bypass") if c >= 2 else ()
        )
    if slot in _LANDMARK_RANGE:
        plan["route"]["min_landmark_decisions"] = _LANDMARK_RANGE[slot][0]
    return plan, (a, b, c, d, e)


def produce(task, dest: Path, seed: int) -> None:
    """Produce one deterministic attempt. The caller owns retries and audits."""
    dest = Path(dest).resolve()
    if not Path(pipeline.__file__).resolve().is_relative_to(_ROOT):
        raise RuntimeError("difficulty.pipeline loaded outside the project")
    if dest.is_relative_to(_ROOT):
        raise ValueError("Choose a map destination outside the source tree")
    if dest.name != f"map_{seed}" or dest.exists():
        raise ValueError(f"Expected a fresh map_{seed} destination, got {dest}")
    plan, (a, b, c, d, e) = _settings(task, seed)
    slot = task["slot"]
    levels = plan["levels"]
    dest.parent.mkdir(parents=True, exist_ok=True)

    class CandidateBatch(_InstructionBatch):
        def generate(self, route, *args, **kwargs):
            def reject(reason):
                raise _LandmarkShortfall(dest.name, route["route_id"], "task_" + reason, 0)

            dynamic = route.get("dynamic_obstacles", ())
            if len(dynamic) != d or len({o["kind"] for o in dynamic}) != d:
                reject("dynamic_types")
            if len(route.get("obstacles", ())) != c:
                reject("static_count")
            gates = route.get("interactions", ())
            if len(gates) != e:
                reject("interaction_count")
            if e > 1:
                gaps = {
                    g["path_index"] - g["branch_index"]
                    for g in gates
                    if g["kind"] == "lever" and "branch_index" in g
                }
                if not gaps.intersection({2, 3} if e == 2 else {4, 5}):
                    reject("trigger_distance")
            if b or slot in _LANDMARK_RANGE or "F" in task["skills"]:
                path, _ = pipeline.path_stats(self.scene, route, levels["route"], levels["memory"])
                if slot in _LANDMARK_RANGE or "F" in task["skills"]:
                    lo, hi, choices = {"easy": (1, 3, 0), "medium": (3, 5, 2), "hard": (6, 9, 3)}[
                        levels["route"]
                    ]
                    if not lo <= path["turns"] <= hi or path["decisions"] < choices:
                        reject("geometry")
            output = super().generate(route, *args, **kwargs)
            record = output.routes[0]
            stats = pipeline.instruction_stats(record)
            if slot in _LANDMARK_RANGE:
                lo, hi = _LANDMARK_RANGE[slot]
                if not lo <= stats["landmark_decisions"] <= hi:
                    reject("landmark_count")
            spatial = [ev for ev in record["events"] if "road_relation" in ev["metadata"]]
            if len(spatial) != a or len({ev["source_ids"]["node_id"] for ev in spatial}) != a:
                reject("spatial_count")
            if len(stats["ordinals"]) != int(bool(b)):
                reject("ordinal_count")
            if b:
                ordinal = next(
                    ev
                    for ev in record["events"]
                    if "building_ordinal" in ev["metadata"]
                    and ev["metadata"]["landmark"]["status"] == "selected"
                )
                md = ordinal["metadata"]
                if (
                    md["building_ordinal"] != b + 1
                    or md["landmark"]["role"] != "decision"
                    or ordinal["route_index"] not in path["turn_indices"]
                ):
                    reject("ordinal_not_turn")
            return output

    # Filter candidates in the sampler, then let the project independently
    # verify the saved output. Restore the module binding even on failure.
    with _LOCK, patch.object(pipeline, "_InstructionBatch", CandidateBatch):
        result = pipeline.generate(dest, plan)
    if (
        result["num_routes"] != 1
        or result["num_instructions"] != 1
        or result["return_to_start"] != ("F" in task["skills"])
        or not (dest / "routes/batch_000001/.complete").is_file()
    ):
        raise RuntimeError(f"Incomplete or inconsistent published batch at {dest}")
