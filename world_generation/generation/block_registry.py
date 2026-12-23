"""Block IDs, properties, and heightmap behavior from the project's 1.16.5 Registry.BLOCK.

The snapshot groups blocks with identical legal property values, default waterlogging,
and vanilla MOTION_BLOCKING predicate (evaluated with waterlogged=false when applicable).
The generator and verifier use this snapshot for offline block-state checks.
"""

import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _registry():
    groups = json.loads(Path(__file__).with_name("blocks_1_16_5.json").read_text(encoding="utf-8"))
    return {"minecraft:" + name: group for group in groups for name in group["blocks"]}


def blocks_motion(name, props):
    definition = _registry().get(name)
    if definition is None:
        raise ValueError(f"unknown Minecraft 1.16.5 block: {name}")
    allowed = definition["properties"]
    for key, value in props.items():
        if value not in allowed.get(key, ()):
            raise ValueError(f"invalid Minecraft 1.16.5 property: {name}[{key}={value}]")
    wet = props.get("waterlogged", str(definition["waterlogged_default"]).lower())
    return definition["motion_blocking"] or wet == "true"
