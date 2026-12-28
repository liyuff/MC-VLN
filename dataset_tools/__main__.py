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
    verify = sub.add_parser("verify", help="逐条核验索引与数据集")
    verify.add_argument("directory", type=Path, nargs="?", default=DEFAULT_DATASET)
    verify.add_argument("--overlap", type=float, help="额外检查训练集和已见验证集之间的道路重合率上限")
    verify.add_argument("--audit", action="store_true", help="按采集视角汇总可见性、待复核事件及划分数量")
    split = sub.add_parser("split", help="按底图隔离未见场景，并将高重合去程分组。默认只预览")
    split.add_argument("directory", type=Path)
    split.add_argument("--val-unseen-worlds", type=int, required=True, help="留给 val_unseen 的独立底图数")
    split.add_argument("--test-worlds", type=int, required=True, help="留给 test 的独立底图数")
    split.add_argument("--seed", type=int, default=42)
    split.add_argument("--overlap", type=float, default=0.8, help="同一路段双向计数，达到此比例则分在同组")
    split.add_argument("--no-val-seen", action="store_true", help="不从训练地图中留出另一组路线")
    split.add_argument("--apply", action="store_true", help="备份当前 splits 并应用新划分")
    args = parser.parse_args()
    try:
        if args.command == "verify":
            print(json.dumps(verify_dataset(args.directory, overlap=args.overlap, audit=args.audit)))
            return
        if args.command == "split":
            from .partition import partition_dataset
            print(json.dumps(partition_dataset(args.directory, apply=args.apply, seed=args.seed,
                             val_unseen_worlds=args.val_unseen_worlds, test_worlds=args.test_worlds,
                             val_seen=not args.no_val_seen, overlap=args.overlap)))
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
