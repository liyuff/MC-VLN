"""Join reviewed semantics and immutable structure data by template ID.

This module also runs in the stand-alone world generator. It deliberately has
no dependencies on the layout, the Minecraft runtime or the instruction code.
"""
import json
import re
from pathlib import Path


DEFAULT_REVIEW = Path(__file__).with_name("recognizable.json")
_FLAGS = ("ordinary_house", "can_be_landmark", "can_be_destination", "can_be_ordinal")
_ENTRANCES = {"door", "street", "virtual", "none"}


def validate_attributes(record, navigation, visual):
    tid = record["template_id"]
    prop = record["worldgen_tier"] == "prop"
    if (not isinstance(navigation, dict)
            or any(type(navigation.get(k)) is not bool for k in _FLAGS)
            or navigation.get("entrance_type") not in _ENTRANCES
            or (navigation["entrance_type"] == "none") != prop
            or (prop and (navigation["can_be_destination"] or navigation["ordinary_house"]))
            or (navigation["can_be_ordinal"] and (
                prop or navigation["ordinary_house"] or not navigation["can_be_landmark"]))):
        raise ValueError(f"{tid}: inconsistent navigation attributes")
    if (not isinstance(visual, dict)
            or visual.get("distinctiveness") not in (None, "low", "medium", "high")
            or (visual.get("main_color") is not None and not isinstance(visual["main_color"], str))
            or not isinstance(visual.get("features"), list)
            or not all(isinstance(f, str) and f for f in visual["features"])):
        raise ValueError(f"{tid}: invalid visual attributes")
    marker = visual.get("required_marker")
    if marker is not None and (not isinstance(marker, dict)
                               or not isinstance(marker.get("block"), str)
                               or type(marker.get("count")) is not int or marker["count"] < 1):
        raise ValueError(f"{tid}: invalid required marker")


def _legacy_attributes(record, ref):
    """Compatibility for user-provided keep/names files without a review."""
    prop = record["worldgen_tier"] == "prop"
    ordinary = not prop and ref.casefold() == "the house"
    return dict(navigation=dict(ordinary_house=ordinary, can_be_landmark=True,
                                can_be_destination=not prop, can_be_ordinal=not prop and not ordinary,
                                entrance_type="none" if prop else "street"),
                visual=dict(distinctiveness=None, main_color=None, features=[]))


def reviewed_records(records, path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    keep = data.get("keep") if isinstance(data, dict) else None
    if not isinstance(keep, list) or not keep or not all(isinstance(t, str) and t.strip() for t in keep):
        raise ValueError("template selection requires a nonempty keep list of template IDs")
    ids = set(keep)
    if len(ids) != len(keep):
        raise ValueError("duplicate template IDs in selection keep list")
    unknown = ids.difference(r["template_id"] for r in records)
    if unknown:
        raise ValueError(f"unknown template IDs in selection: {sorted(unknown)}")
    selected = [r for r in records if r["template_id"] in ids]
    if "names" not in data and "attributes" not in data:
        return selected
    names = data.get("names")
    if not isinstance(names, dict) or set(names) != ids:
        raise ValueError("names must contain exactly the template IDs in keep")
    attributes = data.get("attributes")
    if "attributes" in data and (not isinstance(attributes, dict) or set(attributes) != ids):
        raise ValueError("attributes must contain exactly the template IDs in keep")
    result = []
    for record in selected:
        tid = record["template_id"]
        ref = names[tid]
        if (not isinstance(ref, str) or len(ref) > 80
                or not re.fullmatch(r"the [A-Za-z]+(?:[ -][A-Za-z]+)*", ref)):
            raise ValueError(f"invalid navigation name for {tid}: {ref!r}")
        item = attributes[tid] if attributes is not None else _legacy_attributes(record, ref)
        if not isinstance(item, dict):
            raise ValueError(f"{tid}: invalid template review")
        validate_attributes(record, item.get("navigation"), item.get("visual"))
        result.append(dict(record, navigation_ref=ref, navigation=item["navigation"], visual=item["visual"]))
    return result
