"""Download one local generation batch. Never archive a whole user directory."""
from io import BytesIO
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from . import batches, replay


def export_batch(root: Path, batch_id: str) -> bytes:
    source = batches._lookup(root.resolve(), batch_id)
    if source.status != "ready" or not source.prompt:
        raise ValueError("仅能导出已完成且含指令的批次")
    # Resolve the association before collecting files. Routes and the current
    # instruction version may be stored in separate directories on old maps.
    batches.batch(root, batch_id)
    world = source.world
    label = world.name if re.fullmatch(r"map_[\w-]+", world.name) else "world"
    files = [world / "manifest.json", source.routes, source.prompt]
    optional = [world / "difficulty_world.json", world / "voxels.npz",
                world / "world" / "level.dat", source.report, source.folder / ".complete"]
    if source.prompt.parent.name.startswith("version_"):
        original = source.folder / "instructions" / source.prompt.name
        optional.extend([original, source.prompt.parent / ".complete"])
    region = replay._child(world, "world", "region")
    if region.is_dir():
        optional.extend(p for p in sorted(region.iterdir()) if re.fullmatch(r"r\.-?\d+\.-?\d+\.mca", p.name))
    files.extend(p for p in optional if p.is_file())
    with BytesIO() as buf:
        total = 0
        with ZipFile(buf, "w", compression=ZIP_DEFLATED, compresslevel=2) as archive:
            for file in dict.fromkeys(files):
                relative = file.relative_to(world)
                safe = replay._child(world, *relative.parts)
                total += safe.stat().st_size
                if total > 256 * 1024**2:
                    raise ValueError("此批次超过 256 MiB，请直接在本地目录查看")
                name = label + "/" + relative.as_posix()
                # Generation reports authenticate the entire instruction configuration.
                archive.write(safe, name)
        return buf.getvalue()
