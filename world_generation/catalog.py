"""Join reviewed semantics and immutable structure data by template ID.

This module also runs in the stand-alone world generator. It deliberately has
no dependencies on the layout, the Minecraft runtime or the instruction code.
"""
import hashlib
import json
import re
from pathlib import Path


DEFAULT_REVIEW = Path(__file__).with_name("recognizable.json")
LANDMARK_SETS = ("classic", "expanded")
EXPANSION_ID = "mcvln:local_landmarks/"
_EXPANDED = re.compile(re.escape(EXPANSION_ID) + r"(snowy|desert)/([a-z][a-z_0-9]*)")
_NAME = re.compile(r"the [A-Za-z]+(?:[ -][A-Za-z]+)*")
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


def landmark_records(spec, records):
    """Add opt-in assets without changing the source index or archived selections."""
    selected = getattr(spec, "landmark_set", "classic")
    if selected == "classic":
        return records
    if selected != "expanded":
        raise ValueError("landmark_set must be classic or expanded")
    root = Path(spec.library).resolve()
    source = root / "expanded_landmarks.json"
    if not source.is_file():
        raise ValueError(f"expanded landmark catalog missing in {root}")
    catalog = json.loads(source.read_text(encoding="utf-8"))
    if (not isinstance(catalog, dict) or type(catalog.get("schema_version")) is not int
            or catalog["schema_version"] != 1
            or catalog.get("minecraft_version") != "1.16.5"
            or not isinstance(catalog.get("entries"), list) or not catalog["entries"]):
        raise ValueError("invalid expanded landmark catalog")
    result = list(records)
    used = {r["template_id"] for r in records}
    spoken = set()
    for item in catalog["entries"]:
        if not isinstance(item, dict) or not isinstance(item.get("record"), dict):
            raise ValueError("invalid expanded landmark entry")
        r = item["record"]
        tid = r.get("template_id")
        match = _EXPANDED.fullmatch(tid) if isinstance(tid, str) else None
        if not match or tid in used or match[1] != r.get("style"):
            raise ValueError(f"invalid or duplicate expanded landmark ID: {tid}")
        used.add(tid)
        rel = "structures/" + tid.replace(":", "/") + ".nbt"
        file = (root / rel).resolve()
        if (r.get("structure_path") != rel or not file.is_relative_to(root) or not file.is_file()
                or hashlib.sha256(file.read_bytes()).hexdigest() != item.get("structure_sha256")):
            raise ValueError(f"{tid}: incorrect expanded landmark file or digest")
        ref = item.get("navigation_ref")
        if (not isinstance(ref, str) or len(ref) > 80 or ref.casefold() in spoken
                or not _NAME.fullmatch(ref) or r.get("building_ref") != ref or r.get("name_en") != ref[4:]):
            raise ValueError(f"{tid}: invalid or repeated landmark name")
        spoken.add(ref.casefold())
        size = r.get("size")
        if (r.get("worldgen_tier") != "special_landmark" or r.get("structure_kind") != "standalone_landmark"
                or r.get("allowed_rotations") != [0, 90, 180, 270] or r.get("placement_ground_y") != 1
                or not isinstance(size, list) or len(size) != 3
                or any(type(s) is not int or not 1 <= s <= 48 for s in size)
                or not isinstance(r.get("keywords"), list) or match[2] not in r["keywords"]
                or not isinstance(r.get("entrances"), list) or len(r["entrances"]) != 1):
            raise ValueError(f"{tid}: invalid expanded landmark placement")
        validate_attributes(r, item.get("navigation"), item.get("visual"))
        nav, entrance = item["navigation"], r["entrances"][0]
        if (nav["ordinary_house"] or not nav["can_be_landmark"] or nav["entrance_type"] != "street"
                or not isinstance(entrance, dict) or entrance.get("outdoor_facing") != "south"
                or entrance.get("pos") != [size[0] // 2, 1, size[2] - 1]):
            raise ValueError(f"{tid}: invalid expanded landmark entrance")
        # Make labels available for raw-library quotas as well as reviewed worlds.
        result.append(dict(r, _expanded_review=True, navigation_ref=ref, navigation=nav, visual=item["visual"]))
    return result


def reviewed_records(records, path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    keep = data.get("keep") if isinstance(data, dict) else None
    if not isinstance(keep, list) or not keep or not all(isinstance(t, str) and t.strip() for t in keep):
        raise ValueError("template selection requires a nonempty keep list of template IDs")
    # Only the built-in review is extended. A custom whitelist must remain exact.
    builtin = Path(path).resolve() == DEFAULT_REVIEW.resolve()
    if builtin:
        for record in records:
            if not record.get("_expanded_review"):
                continue
            tid = record["template_id"]
            keep.append(tid)
            data["names"][tid] = record["navigation_ref"]
            data["attributes"][tid] = dict(navigation=record["navigation"], visual=record["visual"])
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
                or not _NAME.fullmatch(ref)):
            raise ValueError(f"invalid navigation name for {tid}: {ref!r}")
        item = attributes[tid] if attributes is not None else _legacy_attributes(record, ref)
        if not isinstance(item, dict):
            raise ValueError(f"{tid}: invalid template review")
        validate_attributes(record, item.get("navigation"), item.get("visual"))
        # Keep seed-based layout and legacy --ordinal-template queries independent
        # from the more detailed names spoken in newly generated worlds.
        sampling_ref = item.get("sampling_ref", ref)
        if builtin and item["navigation"]["ordinary_house"]:
            sampling_ref = "the house"
        if not isinstance(sampling_ref, str) or len(sampling_ref) > 80 or not _NAME.fullmatch(sampling_ref):
            raise ValueError(f"{tid}: invalid sampling reference")
        reviewed = dict(record, navigation_ref=ref, navigation=item["navigation"], visual=item["visual"])
        if sampling_ref != ref:
            reviewed["sampling_ref"] = sampling_ref
        result.append(reviewed)
    return result
