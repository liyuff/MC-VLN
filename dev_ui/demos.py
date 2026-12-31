"""Read the optional Studio demonstration gallery, never executing its scripts."""
import json
from pathlib import Path
import re

from .replay import _child


TITLES = {
    "landmark": ("地标选路", "绿顶亭与温室"),
    "clear": ("序数地标", "第四处瀑布"),
    "barrier": ("障碍导航", "绕过南瓜，跳过木障"),
    "pair": ("对照实验", "灯塔与瀑布互换"),
    "roundtrip": ("往返记忆", "沿原路返回起点"),
}


def asset(project: Path, name: str, kind: str) -> Path:
    if name not in TITLES or kind not in ("mp4", "jpg"):
        raise ValueError("未知示例或文件类型")
    path = _child(project, ".cache", "studio", "demos", "media", f"{name}.{kind}")
    if not path.is_file() or not 0 < path.stat().st_size <= (128 if kind == "mp4" else 4) * 1024**2:
        raise FileNotFoundError("找不到对应的演示文件")
    return path


def catalog(project: Path) -> list[dict]:
    try:
        path = _child(project, ".cache", "studio", "demos", "tasks.js")
        if not path.is_file() or path.stat().st_size > 1024**2:
            return []
        prefix, _, body = path.read_text(encoding="utf-8-sig").partition("=")
        if prefix.strip() != "window.scenes":
            return []
        decoded = json.loads(body.strip().removesuffix(";"))
    except (OSError, ValueError, RecursionError):
        return []
    items = []
    for name, (category, title) in TITLES.items():
        try:
            entry = decoded[name]
            frames, distance, lines = entry["frames"], entry["dist"], entry["subtitle"]
            if (type(frames) is not int or frames < 1 or not isinstance(distance, str) or
                    not isinstance(lines, list) or not 0 < len(lines) <= 128):
                continue
            start = 0
            for row in lines:
                if (not isinstance(row, list) or len(row) != 4 or type(row[0]) is not int or
                        type(row[1]) is not int or row[0] != start or row[1] <= start or
                        not all(isinstance(v, str) for v in row[2:])):
                    raise ValueError("演示字幕不连续")
                start = row[1]
            if start != frames:
                continue
            for kind in ("mp4", "jpg"):
                asset(project, name, kind)
            items.append(dict(id=name, category=category, title=title, distance=distance,
                              frames=frames, lines=lines))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return items


def byte_range(value, size):
    """Normalize one HTTP byte range, inclusive at both ends."""
    if value is None:
        return 0, size - 1
    match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", value)
    if not match or not any(match.groups()):
        raise ValueError("无效的媒体区间")
    left, right = match.groups()
    if left:
        start, end = int(left), min(int(right), size - 1) if right else size - 1
    else:
        start, end = max(0, size - int(right)), size - 1
    if not 0 <= start <= end:
        raise ValueError("媒体区间超出范围")
    return start, end
