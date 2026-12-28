"""Instruction 模块的命令行入口。

从仓库根目录运行::

    python -m instruction --map-dir dataset/.staging/maps/map_42

从包含 instruction/ 的目录运行::

    python -m instruction --map-dir path/to/map --seed 42 --json-stdout

默认先验收再写入，--verify-only 只读复核已有文件。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional, Sequence

from .config import (GRANULARITIES, InstructionConfig, ROAD_DEFAULTS, ROAD_PRESETS,
                     VISIBILITY_DEFAULTS, WORDING_SETS, resolve_granularity)
from .generator import generate_instructions
from .verify import verify_instructions


__all__ = ["main"]


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _probability(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number between 0 and 1") from None
    if not 0.0 <= number <= 1.0:
        raise argparse.ArgumentTypeError("must be a number between 0 and 1")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate and validate English navigation instructions, or verify existing output.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--map-dir", required=True,
        help="Map directory; a relative path is resolved from the current working directory.",
    )
    parser.add_argument(
        "--routes-path", default=None,
        help="Routes JSON relative to map-dir or absolute. Defaults to the latest complete batch or legacy routes.",
    )
    parser.add_argument(
        "--manifest-path", default=None,
        help="Manifest JSON path, relative to map-dir unless absolute; default: manifest.json.",
    )
    parser.add_argument(
        "--templates-path", default=None,
        help="Template JSON path, relative to map-dir unless absolute; default: bundled templates.json.",
    )
    parser.add_argument(
        "--output-dir", default=None,
        help="Directory relative to map-dir or absolute. Rewrites of published difficulty batches "
             "default to a new instruction_versions/version_N/ directory. Verification defaults to the original.",
    )
    parser.add_argument(
        "--seed", type=int, default=None,
        help="Base random seed; omitted values are generated once and reported in the result.",
    )
    parser.add_argument(
        "--wording-set", choices=WORDING_SETS, default="classic",
        help="English wording bank. Expanded cycles through concise, natural and grounded styles.",
    )
    parser.add_argument(
        "--num-variants", type=_positive_int, default=1,
        help="Number of language variants per route; must be positive.",
    )
    parser.add_argument(
        "--combine-probability", type=_probability, default=0.5,
        help="Combination probability for legacy routes without anchor intervals only.",
    )
    parser.add_argument(
        "--granularity", type=resolve_granularity, choices=GRANULARITIES, default="anchor",
        help="Use one cue per anchor interval or contextual, rule-based directions.",
    )
    roads = parser.add_argument_group("Road comparisons")
    roads.add_argument("--instruction-difficulty", "--difficulty", choices=tuple(ROAD_PRESETS),
                       help="Road cue probability and minimum count per route: easy 0/0, "
                            "medium 0.3/1, hard 0.7/2. Omit to keep the original instructions.")
    roads.add_argument("--road-relation-probability", type=_probability,
                       help="Override sampling probability at eligible decisions, subject to the minimum.")
    roads.add_argument("--min-road-relation-decisions", type=int,
                       help="Override required road comparisons per route. Use 0 to allow any count.")
    roads.add_argument("--road-min-distance-gap", type=float, default=ROAD_DEFAULTS["road_min_distance_gap"],
                       help="Minimum distance advantage over the second closest road in blocks.")
    roads.add_argument("--road-max-landmark-distance", type=float, default=ROAD_DEFAULTS["road_max_landmark_distance"],
                       help="Maximum gap between the nearest road and the building footprint in blocks.")
    parser.add_argument("--ordinal-mode", choices=("off", "on"),
                        help="Check the map's ordinal setting. Defaults to inheriting the map.")
    parser.add_argument("--landmark-mode", choices=("auto", "voxel", "semantic"), default="auto",
                        help="Use voxels.npz when present, require it, or check semantics alone.")
    for key, default in VISIBILITY_DEFAULTS.items():
        flag = key if key not in ("width", "height", "pitch", "vertical_fov") else "visibility_" + key
        parser.add_argument("--" + flag.replace("_", "-"), dest=key, default=default,
                            type=_positive_int if key in ("width", "height", "visibility_sample_step") else float,
                            help="Camera or landmark filter parameter in blocks, pixels or degrees.")
    parser.add_argument(
        "--interaction-hint", choices=("explicit", "partial", "off", "mixed"), default="explicit",
        help="Describe door controls, mention only doors, omit both, or choose a seeded level per route.",
    )
    parser.add_argument(
        "--obstacle-hint", choices=("off", "on", "mixed"), default="off",
        help="Mention jumps and bypasses on no routes, all routes, or a seeded sample of routes.",
    )
    parser.add_argument(
        "--hint-probability", type=_probability, default=0.5,
        help="Probability that a route gets obstacle cues with --obstacle-hint mixed.",
    )
    parser.add_argument(
        "--return-to-start", action="store_true",
        help="Add a single cue to retrace the outbound route. Write instructions/return_to_start.json.",
    )
    parser.add_argument(
        "--verify-only", action="store_true",
        help="Verify the saved file using its original seed, variants and granularity. Do not write files.",
    )
    parser.add_argument(
        "--json-stdout", action="store_true",
        help="Print one JSON receipt with num_routes, num_instructions, seed and output_path.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """运行生成命令；成功返回 0，运行错误返回 1，参数错误由 argparse 返回 2。"""
    args = _build_parser().parse_args(argv)
    try:
        config = InstructionConfig(
            map_dir=args.map_dir,
            routes_path=args.routes_path,
            manifest_path=args.manifest_path,
            templates_path=args.templates_path,
            output_dir=args.output_dir,
            seed=args.seed,
            num_variants=args.num_variants,
            wording_set=args.wording_set,
            combine_probability=args.combine_probability,
            return_to_start=args.return_to_start,
            obstacle_hint=args.obstacle_hint,
            interaction_hint=args.interaction_hint,
            hint_probability=args.hint_probability,
            granularity=args.granularity,
            landmark_mode=args.landmark_mode, ordinal_mode=args.ordinal_mode,
            visibility={key: getattr(args, key) for key in VISIBILITY_DEFAULTS},
            **{key: getattr(args, key) for key in ROAD_DEFAULTS},
        )
        if args.verify_only:
            receipt = verify_instructions(config)
        else:
            result = generate_instructions(config)
            receipt = {
                "num_routes": result.num_routes,
                "num_instructions": result.num_instructions,
                "seed": result.config["seed"],
                "output_path": str(result.output_path),
            }
            if result.config["routes_path"] != str(config.routes_path):
                receipt["resampled"] = True
                receipt["routes_path"] = result.config["routes_path"]
            if result.revision is not None:
                receipt.update(routes_path=result.config["routes_path"], revision=True,
                               levels=result.revision["levels"])
        receipt["validation"] = "passed"
        if args.json_stdout:
            print(json.dumps(receipt, ensure_ascii=False))
        else:
            print("已有指令校验通过（只读）" if args.verify_only else "指令校验通过，已保存")
            print("Routes: {}".format(receipt["num_routes"]))
            print("Instructions: {}".format(receipt["num_instructions"]))
            print("Seed: {}".format(receipt["seed"]))
            if receipt.get("resampled"):
                print("已补采并另存新批次，请使用配套路线：{}".format(receipt["routes_path"]))
            if receipt.get("revision"):
                print("已保留原难度批次，新指令另存。采集此版本请使用 --instructions-path 指定下方文件。")
            print("Output: {}".format(receipt["output_path"]))
    except Exception as error:
        print("instruction: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
