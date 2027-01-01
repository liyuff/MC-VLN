"""Read-only verification of saved, template-generated navigation instructions."""

from dataclasses import replace
from pathlib import Path

from .config import InstructionConfig, ROAD_DEFAULTS
from .batches import verify_profile
from .generator import InstructionGenerationError, _read_json, generate_from_data
from .language import load_templates


def _compare(expected, actual, location):
    """Identify the first mismatch without printing the whole batch."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key, value in expected.items():
            if key not in actual:
                raise ValueError(f"{location}.{key}: missing field")
            _compare(value, actual[key], f"{location}.{key}")
        if actual.keys() != expected.keys():
            raise ValueError(f"{location}: unexpected fields {sorted(actual.keys() - expected.keys())}")
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            raise ValueError(f"{location}: expected {len(expected)} entries, found {len(actual)}")
        for i, (left, right) in enumerate(zip(expected, actual)):
            _compare(left, right, f"{location}[{i}]")
    elif type(expected) is not type(actual) or expected != actual:
        raise ValueError(f"{location}: mismatch, expected {repr(expected)[:100]}, got {repr(actual)[:100]}")


def verify_instructions(config: InstructionConfig, *, anchors=None, _publishing=False) -> dict:
    """Reproduce the selected file in memory, ignoring machine-specific paths in it."""
    saved = _read_json(config.output_path)
    if not isinstance(saved, dict) or not isinstance(saved.get("config"), dict):
        raise ValueError("Missing instruction document or config")
    settings = saved["config"]
    seed, count = settings.get("seed"), settings.get("num_variants")
    probability = settings.get("combine_probability")
    if (type(seed) is not int or type(count) is not int or count < 1
            or type(probability) not in (int, float) or not 0 <= probability <= 1):
        raise ValueError("Invalid saved seed, num_variants or combine_probability")
    if settings.get("return_to_start", False) is not config.return_to_start:
        raise ValueError("Instruction task does not match --return-to-start")
    records = saved.get("routes")
    if not isinstance(records, list) or not records:
        raise ValueError("Missing or empty instruction routes")
    for i, row in enumerate(records):
        if (not isinstance(row, dict) or not isinstance(row.get("instructions"), list)
                or len(row["instructions"]) != count):
            raise ValueError(f"routes[{i}]: expected {count} instruction variants")

    # Do not take file names from an untrusted instruction document. Use the
    # paths already resolved for this map/batch, including any CLI overrides.
    if config.ordinal_mode is not None and config.ordinal_mode != settings.get("ordinal_mode"):
        raise ValueError("Ordinal mode does not match the saved instructions")
    replay = replace(config, seed=seed, num_variants=count, combine_probability=probability,
                     ordinal_mode=settings.get("ordinal_mode"),
                     landmark_mode=settings.get("landmark_mode", "legacy"),
                     visibility=settings.get("visibility"),
                     granularity=settings.get("granularity", "anchor"),
                     obstacle_hint=settings.get("obstacle_hint", "off"),
                     road_choice_version=settings.get("road_choice_version", 1),
                     spur_turn_version=settings.get("spur_turn_version", 1),
                     endpoint_version=settings.get("endpoint_version", 1),
                     connector_turn_version=settings.get("connector_turn_version", 1),
                     variant_version=settings.get("variant_version", 1),
                     feature_version=settings.get("feature_version", 1),
                     wording_set=settings.get("wording_set", "classic"),
                     wording_version=settings.get("wording_version", 1),
                     count_prompt_version=settings.get("count_prompt_version", 1),
                     interaction_hint=settings.get("interaction_hint", "explicit"),
                     hint_probability=settings.get("hint_probability", 0.5),
                     **{key: settings.get(key, default) for key, default in ROAD_DEFAULTS.items()})
    # New commands accept the old spelling as an alias. Archived labels must
    # still replay under their original renderer and original granularity ID.
    if settings.get("granularity") == "decision":
        replay.granularity = "decision"
    # The bundled library keeps the v1 groups. Replay pre-granularity
    # batches with those groups and the original event extraction rules.
    legacy = "granularity" not in settings and saved.get("template_version") == "v1"
    templates = load_templates(replay.templates_path, version=saved.get("template_version"))
    if legacy and replay.templates_path == Path(__file__).with_name("templates.json").resolve():
        templates.pop("edge_templates", None)
        templates["template_version"] = "v1"
    try:
        # Recompute every observation independently, including repeated poses.
        manifest, routes = _read_json(replay.manifest_path), _read_json(replay.routes_path)
        result = generate_from_data(manifest, routes,
                                    replay, anchors=anchors, templates=templates, legacy=legacy,
                                    cache_ratios=False)
    except (InstructionGenerationError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(f"Invalid source data: {exc}") from exc

    if "ordinal_mode" in result.config or "ordinal_mode" in settings:
        _compare(result.config.get("ordinal_mode"), settings.get("ordinal_mode"), "ordinal_mode")
    for key, value in (("schema_version", 1), ("language", result.language),
                       ("template_version", result.template_version), ("num_routes", result.num_routes),
                       ("num_instructions", result.num_instructions)):
        _compare(value, saved.get(key), key)
    if len(records) != result.num_routes:
        raise ValueError(f"Expected {result.num_routes} routes, found {len(records)}")
    for expected, actual in zip(result.routes, records):
        if legacy:
            expected.pop("granularity")
            for variant in expected["instructions"]:
                variant.pop("granularity")
        _compare(expected, actual, f"{expected['world_id']}/{expected['route_id']}")
    verify_profile(replay.routes_path, config.output_path, manifest, routes, saved, publishing=_publishing)
    return dict(num_routes=result.num_routes, num_instructions=result.num_instructions,
                seed=seed, output_path=str(Path(config.output_path)))
