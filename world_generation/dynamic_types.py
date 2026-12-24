"""Shared configuration for optional timed crossings (no game imports)."""

KINDS = ("rising_pillar", "rising_gate", "pendulum", "minecart")


def parse_dynamic(value):
    if value == "all":
        return KINDS
    if isinstance(value, str):
        value = tuple(k.strip() for k in value.split(","))
    if (not isinstance(value, (list, tuple)) or any(k not in KINDS for k in value)
            or len(set(value)) != len(value)):
        raise ValueError("dynamic_types requires distinct names from " + ", ".join(KINDS))
    return tuple(value)
