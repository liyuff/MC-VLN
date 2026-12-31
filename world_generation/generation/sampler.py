"""Seeded selection of reviewed or raw templates within one architectural style."""

import random
from collections import defaultdict
from dataclasses import dataclass

from catalog import reviewed_records as _selected
from .spec import STYLES, THEMES, TOPOLOGIES, canonical_style


# An external library can include paired homes that lack separate navigation targets.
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
    ordinal: bool = False

    @property
    def prop(self):
        return self.record["worldgen_tier"] == "prop"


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
        if not choices:
            raise ValueError(f"no single style satisfies quota {key!r} with style={spec.style!r}")
    return choices


def _sampling_ref(record):
    return (record.get("sampling_ref") or record.get("navigation_ref")
            or record.get("building_ref") or record["template_id"]).casefold()


def _reuse_pool(core, used, distinct):
    """Prefer unused names until the requested number of templates is reached."""
    selected = [r for r in core if used[r["template_id"]]]
    if len(selected) >= distinct or len(selected) == len(core):
        return selected

    names = {_sampling_ref(r) for r in selected}
    fresh = [r for r in core if not used[r["template_id"]]]
    return [r for r in fresh if _sampling_ref(r) not in names] or fresh


def _ordinal_candidates(spec, records):
    """Resolve the requested name before drawing a style, then pin one physical ID."""
    query = (spec.ordinal_template or "").strip()
    name = query.casefold().removeprefix("the ")
    pool = [r for r in records if r["navigation"]["can_be_ordinal"]
            and (not query or query == r["template_id"]
                 or name == r["navigation_ref"].casefold().removeprefix("the ")
                 or name == _sampling_ref(r).removeprefix("the "))]
    if not pool:
        raise ValueError(f"no eligible ordinal template for {query!r}")
    return pool


def sample(spec, records, rng):
    records = [r for r in records if r["template_id"] not in DOUBLE_HOUSES]
    reviewed = spec.template_selection is not None
    if reviewed:
        records = _selected(records, spec.template_selection)
    records = sorted(templates_for_generation(records), key=lambda r: r["template_id"])
    ordinal = spec.ordinal_mode == "on"
    if ordinal:
        if any("navigation" not in r for r in records):
            raise ValueError("ordinal_mode=on requires a reviewed template selection with names")
        records = [r for r in records if not r["navigation"]["ordinary_house"]
                   and r["navigation_ref"].casefold() != "the house"]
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
        # Tiny maps still exclude multi_cluster. Keep the template/layout RNG
        # untouched so the resolved topology also reproduces the same world.
        topology = ("plaza_grid" if spec.building_count < 6
                    else random.Random(f"topology:{spec.seed}").choice(TOPOLOGIES))
    quotas = []
    for key, count in sorted(spec.quota.items()):
        if count:
            pool = [r for r in regular if key in r["keywords"]]
            if not pool and regular is not records:
                pool = [r for r in records if key in r["keywords"]]
            if not pool:
                raise ValueError(f"no templates match quota keyword {key!r}")
            quotas.append((len(pool), key, count, pool))
    theme = spec.theme
    full_quota = sum(spec.quota.values()) == spec.building_count
    choices = _styles(single_pool)
    if theme == "frontier_abandoned":
        choices = [s for s in available if s in core_styles]
        if not choices or (spec.style is not None and spec.style not in choices):
            raise ValueError(f"frontier_abandoned requires abandoned templates for style {spec.style!r}")
    elif theme == "landmark_expedition":
        choices = core_styles
    if ordinal:
        candidates = _ordinal_candidates(spec, single_pool if theme in ("auto", "single_style") else cores)
        choices = [s for s in choices if s in _styles(candidates)]
        if spec.style is not None and spec.style not in choices:
            raise ValueError(f"no ordinal template {spec.ordinal_template!r} for style {spec.style!r}")
    choices = _single_styles(spec, choices, quotas)
    if not choices:
        raise ValueError(f"{theme} has no eligible templates for style={spec.style!r}")
    # Select once per world, without advancing the layout RNG.
    style = random.Random(f"style:{spec.seed}").choice(choices)
    abandoned = [r for r in abandoned if r["style"] == style]
    local_landmarks = [r for r in landmarks if r["style"] == style]
    if not local_landmarks and regular is records:
        # Vanilla-only libraries have unstyled special structures.
        local_landmarks = [r for r in landmarks if r["style"] is None]
    if theme == "auto":
        has_core = style in core_styles
        weights = (35, 15 if has_core and abandoned and not full_quota else 0,
                   20 if has_core and local_landmarks else 0)
        theme = rng.choices(THEMES, weights=weights)[0]
    frontier = theme == "frontier_abandoned"
    picks = []
    used = defaultdict(list)
    target = None
    if ordinal:
        eligible = [r for r in candidates if r["style"] == style]
        # A keyword quota can already request the repeated object. Do not draw
        # a second model with the same spoken name to fill that quota.
        if not spec.ordinal_template:
            repeated = [r for r in eligible if any(count >= 2 and r in pool
                        for _, _, count, pool in quotas)]
            eligible = repeated or eligible
        target = random.Random(f"ordinal:{spec.seed}").choice(eligible)
        target_ref = target["navigation_ref"].casefold()
        target_group = _sampling_ref(target)

    def compatible(record):
        return record is target or (_sampling_ref(record) != target_group
                                    and record["navigation_ref"].casefold() != target_ref)

    def choose(pool):
        # Explicit quotas may include a special structure without a style.
        pool = [r for r in pool if r["style"] in (style, None)]
        if target is not None:
            pool = [r for r in pool if compatible(r)]
        if not pool:
            raise ValueError("template library lacks candidates for requested theme/style or ordinal target")
        def priority(r):
            return (len(used[r["template_id"]]), r["style"] is None,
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
        if frontier and full_quota and not any(p.record["abandoned"] for p in picks):
            compatible = [r for r in abandoned if key in r["keywords"]]
            if compatible:
                choose(compatible)
                count -= 1
        for _ in range(count):
            if target is not None and target in pool and len(used[target["template_id"]]) < (spec.ordinal_count or 4):
                choose([target])
            else:
                choose(pool)

    slots = spec.building_count - sum(not p.prop for p in picks)
    if target is not None:
        matching = [p for p in picks if p.record is target]
        count = spec.ordinal_count or min(4, len(matching) + slots)
        if count < 2 or count > slots + len(matching):
            raise ValueError("ordinal group and template quotas exceed the available building slots")
        for _ in range(count - len(matching)):
            choose([target])
            matching.append(picks[-1])
            slots -= 1
        for pick in matching[:count]:
            pick.ordinal = True
            pick.palette_index = matching[0].palette_index
    main_pool = single_pool if theme == "single_style" else cores
    core = [r for r in main_pool if r["style"] == style]
    if target is not None:
        core = [r for r in core if compatible(r)]
    if slots and theme == "single_style" and topology == "plaza_grid" and not any(
        p.record["subcategory"] == "town_center" for p in picks
    ):
        centers = [r for r in core if r["subcategory"] == "town_center"]
        if centers:
            choose(centers)
            slots -= 1
    if slots and theme == "landmark_expedition":
        existing = [p for p in picks if p.record["worldgen_tier"] == "special_landmark"]
        for _ in range(min(slots, max(0, rng.randint(1, 2) - len(existing)))):
            if not local_landmarks:
                raise ValueError("landmark_expedition requires an eligible special landmark")
            choose(local_landmarks)
            slots -= 1
        camp = [r for r in regular if r["worldgen_tier"] == "special_landmark"
                and r["structure_kind"] == "camp_component" and r["style"] in (style, None)]
        if camp and any("watchtower" in p.record["keywords"] for p in picks):
            for _ in range(min(slots, rng.randint(1, 2))):
                choose(camp)
                slots -= 1
    needs_abandoned = frontier and not any(p.record["abandoned"] for p in picks)
    if needs_abandoned and not slots:
        raise ValueError("quota leaves no room for a frontier_abandoned building")
    # Optional single-style profile. Quotas and plaza anchors stay mandatory.
    # Reserve a fraction of the total for repeats. A small template pool can
    # force more repeats, which is measured separately from the requested ratio.
    if spec.template_reuse is not None:
        distinct = max(1, spec.building_count - round(spec.building_count * spec.template_reuse))

    for remaining in range(slots, 0, -1):
        if frontier and (not core or rng.random() < 0.3 or (remaining == 1 and needs_abandoned)):
            choose(abandoned)
            needs_abandoned = False
        elif spec.template_reuse is not None:
            choose(_reuse_pool(core, used, distinct))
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
