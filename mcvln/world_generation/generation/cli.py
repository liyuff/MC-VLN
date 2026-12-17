"""从已导出的模板库生成和校验 Minecraft 1.16.5 地图。"""

import json
from pathlib import Path

from utils.cli import CommandParser, execute
from . import generate_world, verify_generated_map
from .spec import add_generate_args, from_args


def run(args):
    try:
        receipt = (generate_world(from_args(args)) if args.command == "generate"
                   else verify_generated_map(args.map_dir))
    except (TypeError, KeyError, IndexError) as exc:
        raise ValueError(f"无效的地图参数或数据字段：{exc}") from exc
    if getattr(args, "json_stdout", False):
        print(json.dumps(receipt, ensure_ascii=True))
    elif args.command == "generate":
        styles = "、".join(f"{name} {count} 栋" for name, count in receipt["building_styles"].items())
        print(f"地图生成完成，种子 {receipt['seed']}，共 {receipt['building_count']} 栋建筑（{styles}）")
        print(f"地图目录 {receipt['output_dir']}")
    else:
        print(f"地图校验通过：{receipt['building_count']} 栋建筑，目录 {args.map_dir}")


def add_commands(commands):
    generate = commands.add_parser("generate", help="从模板库生成 Minecraft 1.16.5 世界")
    generate.set_defaults(command="generate", active_parser=generate, run=run)
    add_generate_args(generate)
    check_map = commands.add_parser("verify-map", help="从磁盘校验地图、体素和语义清单")
    check_map.set_defaults(command="verify-map", active_parser=check_map, run=run)
    check_map.add_argument("--map-dir", required=True, type=Path)
    check_map.add_argument("--json-stdout", action="store_true")


def main():
    parser = CommandParser(description=__doc__)
    add_commands(parser.add_subparsers(dest="command", required=True))
    execute(parser)
