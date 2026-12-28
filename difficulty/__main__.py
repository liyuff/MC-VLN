"""Generate paired MC-VLN worlds, routes and English instructions."""
import argparse
import json
from pathlib import Path

from .profiles import AXES, LEVELS, make_plan
from .pipeline import generate
from instruction.config import GRANULARITIES, resolve_granularity
from world_generation.obstacles import GAP_MODES
from world_generation.trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE
from common.interactions import KINDS
from world_generation.dynamic_types import KINDS as DYNAMIC_TYPES


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--difficulty", choices=LEVELS, default="medium",
                        help="Base level for all five axes. Individual flags override it.")
    for axis in AXES:
        parser.add_argument("--"+axis+"-difficulty", choices=LEVELS,
                            help="Override only the "+axis+" level.")
    parser.add_argument("--map-dir", type=Path, help="New map directory, or an exact match with --reuse-world.")
    parser.add_argument("--reuse-world", action="store_true", help="Use an existing matching map and append a new batch.")
    parser.add_argument("--plan-only", action="store_true", help="Print resolved profiles without writing anything.")
    parser.add_argument("--seed", type=int, help="World seed and default route/instruction seeds.")
    parser.add_argument("--reserve-seeds", nargs="+", type=int, metavar="SEED",
                        help="Only on route shortfall, try these world seeds in order. "
                             "Each attempt gets a separate map_SEED subdirectory under --map-dir.")
    parser.add_argument("--route-seed", type=int)
    parser.add_argument("--instruction-seed", type=int)
    parser.add_argument("--num-routes", type=int, default=1)
    parser.add_argument("--num-variants", type=int, default=1)
    parser.add_argument("--max-sampling-attempts", type=int, default=3000)
    parser.add_argument("--route-diversity", choices=("prefer", "off"), default="prefer",
                        help="Prefer distinct paths within a batch, or keep the original draws.")
    parser.add_argument("--style", choices=("plains", "desert", "snowy", "taiga"))
    parser.add_argument("--block-layout", choices=("regular", "irregular", "ring"), default="regular",
                        help="Use offset cross streets or connected rings in a plaza grid.")
    parser.add_argument("--topology", choices=("plaza_grid", "multi_cluster"), default="plaza_grid")
    parser.add_argument("--junction-mode", choices=("standard", "y"), default="standard")
    parser.add_argument("--bridge-mode", choices=("off", "stream"), default="off")
    parser.add_argument("--terrain", choices=("flat", "gentle", "rolling"), default="flat")
    parser.add_argument("--landmark-set", choices=("classic", "expanded"), default="classic")
    parser.add_argument("--wording-set", choices=("classic", "expanded"), default="classic")
    parser.add_argument("--require-feature", choices=("slope", "fork", "bridge"),
                        help="Require each outbound route to climb or descend, choose a Y arm, or cross the bridge.")
    parser.add_argument("--bypass-side", choices=("left", "right", "either", "random"))
    parser.add_argument("--obstacle-mode", choices=tuple(GAP_MODES),
                        help="Override the preset obstacle mix. gaps requires both a pit and a lava trench on each route.")
    parser.add_argument("--obstacle-hint", choices=("on", "off", "mixed"))
    parser.add_argument("--dynamic-types", help="Enable all or a comma-separated list of " + ",".join(DYNAMIC_TYPES))
    parser.add_argument("--min-dynamic-obstacles", type=int, help="Minimum outward crossings per route, default 1 when enabled.")
    parser.add_argument("--ordinal-mode", choices=("on", "off"), default="off",
                        help="Require a visible, repeated-template ordinal on each route (default off).")
    parser.add_argument("--ordinal-template", help="Template ID or reviewed name, e.g. windmill.")
    parser.add_argument("--ordinal-count", type=int, help="Require this exact ordinal (minimum 2).")
    parser.add_argument("--interaction-mode", choices=("on", "off"),
                        help="Enable all door types by default, or ignore all interaction settings with off. "
                             "If omitted, only --interaction-types enables doors.")
    parser.add_argument("--interaction-types",
                        help="Comma-separated " + ",".join(KINDS) + ". Select pressure_plate,lever "
                             "to mix remote controls without revealing their positions.")
    parser.add_argument("--max-trigger-distance", type=int, default=argparse.SUPPRESS,
                        help="Upper limit along the road from a remote control to its door, in blocks "
                             f"(minimum {MIN_TRIGGER_DISTANCE}, default {DEFAULT_MAX_TRIGGER_DISTANCE}). "
                             "Applies only to pressure plates and levers.")
    parser.add_argument("--button-side", choices=("left", "right", "random"), default="random")
    parser.add_argument("--min-interactions", type=int)
    parser.add_argument("--max-interactions", type=int)
    parser.add_argument("--required-interactions", nargs="+", choices=KINDS)
    parser.add_argument("--interaction-hint", choices=("explicit", "partial", "off", "mixed"), default="explicit")
    parser.add_argument("--granularity", type=resolve_granularity, choices=GRANULARITIES)
    parser.add_argument("--road-relation-probability", type=float)
    parser.add_argument("--min-road-relation-decisions", type=int)
    parser.add_argument("--min-road-relation-turns", type=int,
                        help="Among spatial cues, require at least this many actual turns.")
    parser.add_argument("--json-stdout", action="store_true", help="Print a machine-readable receipt.")
    args = vars(parser.parse_args(argv))
    root, reuse = args.pop("map_dir"), args.pop("reuse_world")
    reserves = args.pop("reserve_seeds")
    if reserves and reuse:
        parser.error("--reserve-seeds cannot change the seed of a reused world")
    preview, as_json = args.pop("plan_only"), args.pop("json_stdout")
    if not root and (reuse or not preview):
        parser.error("--map-dir is required except for --plan-only")
    overrides = {}
    for axis in AXES:
        value = args.pop(axis+"_difficulty")
        if value is not None:
            overrides[axis] = value
    try:
        if reuse and args["seed"] is None:
            args["seed"] = json.loads((root/"difficulty_world.json").read_bytes())["options"]["seed"]
        plan = make_plan(overrides=overrides, **args)
        if reserves:
            if len(set(reserves + [plan["world"]["seed"]])) != len(reserves) + 1:
                parser.error("Primary and reserve seeds must be distinct")
            plans = [plan] + [make_plan(overrides=overrides, **{**args, "seed": seed}) for seed in reserves]
        if preview:
            print(json.dumps(dict(plan, reserve_seeds=reserves) if reserves else plan, indent=2))
            return 0
        if reserves:
            from .reserves import generate_with_reserves
            result = generate_with_reserves(root, plans)
        else:
            result = generate(root, plan, reuse_world=reuse)
    except (ValueError, OSError, RuntimeError, KeyError) as error:
        parser.error(str(error))
    if as_json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        print("  ".join(f"{axis}={level}" for axis,level in plan["levels"].items()))
        print("World seed", result["world_seed"], " | Routes", result["num_routes"],
              " | Instructions", result["num_instructions"])
        if reserves:
            print("Selected map", result["map_dir"], "| Attempt log", result["selection_path"])
        print(result["routes_path"])
        print(result["instructions_path"])
        print(result["report_path"])
        print("Capture flags", "--return-to-start" if result["return_to_start"] else "(one-way)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
