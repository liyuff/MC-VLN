"""Build a split dataset from previously recorded batches, or validate it."""
import argparse
import json
from pathlib import Path

from . import build_dataset, merge_datasets, verify_dataset
from .paths import DEFAULT_DATASET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="导入已有采集批次")
    build.add_argument("--map-dir", type=Path, action="append", required=True)
    build.add_argument("--capture-dir", type=Path, action="append")
    build.add_argument("--output-dir", type=Path, default=DEFAULT_DATASET)
    build.add_argument("--append", action="store_true", help="向已有数据集追加采集记录")
    build.add_argument("--variant-id", type=int, default=0)
    merge = sub.add_parser("merge", help="合并已采集的新格式数据集")
    merge.add_argument("directories", nargs="+", type=Path)
    merge.add_argument("--output-dir", type=Path, default=DEFAULT_DATASET)
    sub.add_parser("verify", help="逐条核验索引与数据集").add_argument(
        "directory", type=Path, nargs="?", default=DEFAULT_DATASET)
    args = parser.parse_args()
    try:
        if args.command == "verify":
            print(json.dumps(verify_dataset(args.directory)))
            return
        if args.command == "build":
            rows = build_dataset(args.map_dir, args.output_dir, capture_dirs=args.capture_dir,
                                 variant_id=args.variant_id, append=args.append)
        else:
            rows = merge_datasets(args.directories, args.output_dir)
        print(json.dumps(dict(episodes=len(rows), index=str(args.output_dir / "index.jsonl"))))
    except (ValueError, KeyError, IndexError, OSError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
