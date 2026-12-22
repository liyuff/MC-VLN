"""Seeded selection with explicit keyword quotas ahead of theme preferences."""

import json
import random
import re
from collections import defaultdict
from dataclasses import dataclass

from .spec import STYLES, THEMES, LEGACY_TOPOLOGIES, canonical_style


# Each of these structures shows two separate homes. Keep the source NBTs
# for reproducible library rebuilds, but never count or place them as one.
DOUBLE_HOUSES = {
    "minecraft:village/savanna/houses/savanna_medium_house_1",
    "minecraft:village/savanna/zombie/houses/savanna_medium_house_1",
}


def templates_for_generation(records):
    """Group source templates before quotas, theme selection and prop sampling.

    Template IDs and structure paths stay unchanged for lookups and old maps.
    Never mutate the source index, which is shared by successive requests.
    """
    for record in records:
        style = canonical_style(record["style"])
        merged = dict(record, style=style, source_style=record.get("source_style", record["style"]))
        if style == record["style"]:
            yield merged
            continue
        merged["keywords"] = sorted({canonical_style(k) for k in record["keywords"]})
        if "suitable_environments" in record:
            merged["suitable_environments"] = sorted({canonical_style(s) for s in record["suitable_environments"]})
        yield merged


def district(record):
    """Keep all variants and street furniture with their source collection."""
    return "urban" if record["template_id"].startswith("mcvln:") else "rural"


@dataclass
class Pick:
    record: dict
    palette_index: int

    @property
    def prop(self):
        return self.record["worldgen_tier"] == "prop"


def _selected(records, path):
    """Validate the complete review before sampling, including IDs outside this map's style."""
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
    if "names" not in data:
        return selected
    names = data["names"]
    if not isinstance(names, dict) or set(names) != ids:
        raise ValueError("names must contain exactly the template IDs in keep")
    for tid, ref in names.items():
        if (not isinstance(ref, str) or len(ref) > 80
                or not re.fullmatch(r"the [A-Za-z]+(?:[ -][A-Za-z]+)*", ref)):
            raise ValueError(f"invalid navigation name for {tid}: {ref!r}")
    return [dict(r, navigation_ref=names[r["template_id"]]) for r in selected]


def _styles(pool):
    present = {r["style"] for r in pool}
    return [s for s in STYLES if s in present]


def _single_styles(spec, styles, quotas):
    """List styles able to supply buildings and every requested decoration."""
    choices = [s for s in styles if spec.style in (None, s)]
    for _, key, _, pool in quotas:
        # Legacy landmarks without a style are available only via explicit quotas.
        allowed = {r["style"] for r in pool}
        if None not in allowed:
            choices = [s for s in choices if s in allowed]
        if not choices and spec.theme == "single_style":
            raise ValueError(f"no single style satisfies quota {key!r} with style={spec.style!r}")
    return choices


def sample(spec, records, rng):
    records = [r for r in records if r["template_id"] not in DOUBLE_HOUSES]
    reviewed = spec.template_selection is not None
    if reviewed:
        records = _selected(records, spec.template_selection)
    records = sorted(templates_for_generation(records), key=lambda r: r["template_id"])
    # In the expanded library, keep legacy special structures available on
    # request without changing ordinary quotas or the automatic landmark pool.
    regular = records
    if any(district(r) == "urban" for r in records):
        regular = [r for r in records if not r["abandoned"]
                   and r["category"] not in {"ruined_portal", "shipwreck"}
                   and r["structure_kind"] != "camp_component"]
    abandoned = [r for r in records if r["worldgen_tier"] == "abandoned_building" and r["abandoned"]]
    available = _styles(abandoned)
    landmarks = [r for r in regular if r["worldgen_tier"] == "special_landmark"
                 and r["structure_kind"] != "camp_component"]
    cores = [r for r in records if r["worldgen_tier"] == "core_building"]
    core_styles = _styles(cores)
    # Reviewed landmarks can be ordinary waypoints in single-style maps. Unstyled
    # structures still need an explicit quota there, just as in the raw library.
    single_pool = cores
    if reviewed:
        single_pool = cores + [r for r in landmarks if r["style"] is not None]
    topology = spec.topology
    if topology == "auto":
        # Keep existing auto requests reproducible, including their random draw order.
        topology = rng.choice(LEGACY_TOPOLOGIES[:2] if spec.building_count < 6 else LEGACY_TOPOLOGIES)
    quotas = []
    for key, count in sorted(spec.quota.items()):
        if count:
            pool = [r for r in regular if key in r["keywords"]]
            if not pool and regular is not records:
                pool = [r for r in records if key in r["keywords"]]
            if not pool:
                raise ValueError(f"no templates match quota keyword {key!r}")
            quotas.append((len(pool), key, count, pool))
    single_styles = _single_styles(spec, _styles(single_pool), quotas)
    theme = spec.theme
    full_quota = sum(spec.quota.values()) == spec.building_count
    if theme == "auto":
        can_abandon = available and (spec.style is None or spec.style in available) and not full_quota
        has_core = bool(core_styles) and spec.style in (*core_styles, None)
        can_mix = has_core and len(core_styles) >= 2 and spec.building_count >= 2
        weights = (35 if single_styles else 0, 30 if can_mix else 0,
                   15 if can_abandon else 0, 20 if has_core and landmarks else 0)
        if not any(weights):
            raise ValueError("no theme satisfies the selected templates, style and quota")
        theme = rng.choices(THEMES, weights=weights)[0]
    frontier = theme == "frontier_abandoned"
    if frontier and (not available or (spec.style and spec.style not in available)):
        raise ValueError(f"frontier_abandoned requires abandoned templates for style {spec.style!r}")
    if theme == "single_style":
        if not single_styles:
            raise ValueError(f"no core building templates for style={spec.style!r}")
        # Replaying with the reported style must not shift the layout RNG.
        style = random.Random(f"style:{spec.seed}").choice(single_styles)
    else:
        candidates = available if frontier else core_styles
        if not candidates or (spec.style is not None and spec.style not in candidates):
            raise ValueError(f"{theme} has no eligible templates for style={spec.style!r}")
        style = spec.style or rng.choice(candidates)
    abandoned = [r for r in abandoned if r["style"] == style]
    styles = [style]
    if theme == "mixed_style":
        if len(core_styles) < 2:
            raise ValueError("mixed_style requires at least two distinct generation styles")
        styles.append(rng.choice([s for s in core_styles if s != style]))
    picks = []
    used = defaultdict(list)

    def choose(pool):
        if not pool:
            raise ValueError("template library lacks candidates for requested theme/style")
        def priority(r):
            return (len(used[r["template_id"]]), r["style"] not in styles,
                    r["abandoned"] and theme != "frontier_abandoned")
        best = min(map(priority, pool))
        r = rng.choice([r for r in pool if priority(r) == best])
        history = used[r["template_id"]]
        variants = list(range(r["palette_count"]))
        least = min(history.count(i) for i in variants)
        index = rng.choice([i for i in variants if history.count(i) == least]) if len(variants) > 1 else 0
        history.append(index)
        picks.append(Pick(r, index))
        return r

    for _, key, count, pool in sorted(quotas):
        if theme == "single_style":
            pool = [r for r in pool if r["style"] in (style, None)]
        if frontier and full_quota and not any(p.record["abandoned"] for p in picks):
            compatible = [r for r in abandoned if key in r["keywords"]]
            if compatible:
                choose(compatible)
                count -= 1
        for _ in range(count):
            choose(pool)

    slots = spec.building_count - sum(not p.prop for p in picks)
    main_pool = single_pool if theme == "single_style" else cores
    core = [r for r in main_pool if r["style"] in styles]
    if slots and theme == "single_style" and topology in ("plaza_hub", "plaza_grid") and not any(
        p.record["subcategory"] == "town_center" for p in picks
    ):
        centers = [r for r in core if r["subcategory"] == "town_center"]
        if centers:
            choose(centers)
            slots -= 1
    if slots and theme == "landmark_expedition":
        existing = [p for p in picks if p.record["worldgen_tier"] == "special_landmark"]
        for _ in range(min(slots, max(0, rng.randint(1, 2) - len(existing)))):
            if not landmarks:
                raise ValueError("landmark_expedition requires an eligible special landmark")
            choose(landmarks)
            slots -= 1
        camp = [r for r in regular if r["worldgen_tier"] == "special_landmark"
                and r["structure_kind"] == "camp_component"]
        if camp and any("watchtower" in p.record["keywords"] for p in picks):
            for _ in range(min(slots, rng.randint(1, 2))):
                choose(camp)
                slots -= 1
    if theme == "mixed_style":
        present = {p.record["style"] for p in picks if not p.prop}
        for missing in [s for s in styles if s not in present][:slots]:
            choose([r for r in core if r["style"] == missing])
            slots -= 1
    needs_abandoned = frontier and not any(p.record["abandoned"] for p in picks)
    if needs_abandoned and not slots:
        raise ValueError("quota leaves no room for a frontier_abandoned building")
    for remaining in range(slots, 0, -1):
        if frontier and (not core or rng.random() < 0.3 or (remaining == 1 and needs_abandoned)):
            choose(abandoned)
            needs_abandoned = False
        else:
            choose(core)
    # Automatic decorations must not create a second district on their own.
    districts = {district(p.record) for p in picks if not p.prop}
    props = [r for r in records if r["worldgen_tier"] == "prop" and r["style"] == style
             and district(r) in districts]
    if props:
        for _ in range(min(8, max(2, spec.building_count // 3))):
            if reviewed:
                props = [r for r in props if not used[r["template_id"]]]
                if not props:
                    break
            choose(props)
    return topology, theme, picks
