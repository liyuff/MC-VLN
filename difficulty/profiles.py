"""Resolve all five axes before touching a map. Per-axis overrides win."""

from secrets import randbits

from instruction.config import ROAD_PRESETS, resolve_granularity
from common.interactions import KINDS, REMOTE
from world_generation.dynamic_types import parse_dynamic
from world_generation.trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE
from .environment import environment_limits, environment_options
from .obstacles import obstacle_options
from .path_levels import memory_options, path_limits, route_options

AXES = ("route", "instruction", "environment", "obstacle", "memory")
LEVELS = ("easy", "medium", "hard")

# Minimum landmark turns, minimum turns requiring a nearest-road comparison,
# and sentence boundaries. A second same-direction turn farther down a street
# is not required: two distinct exits here are already an actual choice.
_LANGUAGE = {
    "easy":   (0, 0, "anchor"),
    "medium": (1, 0, "anchor"),
    "hard":   (1, 1, "natural"),
}


def make_plan(difficulty="medium", *, overrides=None, seed=None, route_seed=None,
              instruction_seed=None, num_routes=1, num_variants=1, max_sampling_attempts=3000,
              route_diversity="prefer",
              bypass_side=None, obstacle_hint=None, obstacle_mode=None, granularity=None, style=None,
              road_relation_probability=None, min_road_relation_decisions=None,
              min_road_relation_turns=None, interaction_mode=None, interaction_types=None,
              button_side="random", min_interactions=None, max_interactions=None,
              required_interactions=(), interaction_hint="explicit",
              max_trigger_distance=DEFAULT_MAX_TRIGGER_DISTANCE, dynamic_types=None,
              min_dynamic_obstacles=None, ordinal_mode="off", ordinal_template=None, ordinal_count=None,
              block_layout="regular", terrain="flat", topology="plaza_grid", junction_mode="standard",
              bridge_mode="off", landmark_set="classic", wording_set="classic", require_feature=None):
    """Return a serializable plan, including effective defaults and actual seeds."""
    if difficulty not in LEVELS or set(overrides or {}) - set(AXES):
        raise ValueError("Invalid difficulty or unknown axis")
    levels = dict.fromkeys(AXES, difficulty)
    levels.update(overrides or {})
    if any(value not in LEVELS for value in levels.values()):
        raise ValueError("Each axis must be easy, medium or hard")
    if any(type(n) is not int or n < 1 for n in (num_routes, num_variants, max_sampling_attempts)):
        raise ValueError("Route count, variant count and attempt limit must be positive integers")
    if route_diversity not in ("prefer", "off"):
        raise ValueError("route_diversity must be prefer or off")
    seed = randbits(63) if seed is None else seed
    if any(type(n) is not int or not -2**63 <= n < 2**63
           for n in (seed, route_seed, instruction_seed) if n is not None):
        raise ValueError("Seeds must be signed 64-bit integers")
    route, language, environment, obstacle, memory = (levels[k] for k in AXES)
    world_obs, route_obs, prompt_obs = obstacle_options(obstacle, bypass_side, obstacle_mode)
    dynamic = parse_dynamic(() if dynamic_types is None else dynamic_types)
    minimum_dynamic = int(bool(dynamic)) if min_dynamic_obstacles is None else min_dynamic_obstacles
    if type(minimum_dynamic) is not int or not 0 <= minimum_dynamic <= len(dynamic):
        raise ValueError("min_dynamic_obstacles must be between zero and the number of enabled dynamic types")
    if dynamic:
        world_obs["dynamic_types"] = ",".join(dynamic)
        route_obs["min_dynamic_obstacles"] = minimum_dynamic
    if world_obs["obstacle_mode"] == "none" and (bypass_side is not None or
                                                (not dynamic and obstacle_hint not in (None, "off"))):
        raise ValueError("Easy obstacles are disabled. Select medium or hard for hints or sides.")
    if obstacle_hint is not None:
        if obstacle_hint not in ("on", "off", "mixed"):
            raise ValueError("Invalid obstacle_hint")
        prompt_obs["obstacle_hint"] = obstacle_hint
    if granularity is not None:
        granularity = resolve_granularity(granularity)
    if style not in (None, "desert", "plains", "snowy", "taiga"):
        raise ValueError("Invalid single-world style")
    turns, required_turns, default_granularity = _LANGUAGE[language]
    probability, minimum = ROAD_PRESETS[language]
    if road_relation_probability is not None:
        probability = road_relation_probability
    if min_road_relation_decisions is not None:
        minimum = min_road_relation_decisions
    if min_road_relation_turns is not None:
        required_turns = min_road_relation_turns
    if type(probability) not in (int, float) or not 0 <= probability <= 1:
        raise ValueError("road_relation_probability must be between 0 and 1")
    if type(minimum) is not int or type(required_turns) is not int or not 0 <= required_turns <= minimum:
        raise ValueError("Require 0 <= min_road_relation_turns <= min_road_relation_decisions")
    world = dict(seed=seed, road_geometry="orthogonal" if route == "easy" else "diagonal",
                 **environment_options(environment), **world_obs)
    # Omit all default options so existing world receipts and seeded runs still match.
    for key, value, choices in (
            ("block_layout", block_layout, ("regular", "irregular", "ring")),
            ("terrain", terrain, ("flat", "gentle", "rolling")),
            ("junction_mode", junction_mode, ("standard", "y")),
            ("bridge_mode", bridge_mode, ("off", "stream")),
            ("topology", topology, ("plaza_grid", "multi_cluster")),
            ("landmark_set", landmark_set, ("classic", "expanded"))):
        if value not in choices:
            raise ValueError(f"Invalid {key}")
        if value != choices[0]:
            world[key] = value
    if topology == "multi_cluster":
        if block_layout != "regular" or junction_mode != "standard" or route == "hard":
            raise ValueError("multi_cluster requires regular streets, standard junctions and easy or medium routes")
        world["road_geometry"] = "orthogonal"
    if wording_set not in ("classic", "expanded"):
        raise ValueError("Invalid wording_set")
    if style is not None:
        world["style"] = style
    if ordinal_mode not in ("on", "off"):
        raise ValueError("ordinal_mode must be on or off")
    world["ordinal_mode"] = ordinal_mode
    if ordinal_mode == "on":
        if ordinal_template is not None:
            if not isinstance(ordinal_template, str) or not ordinal_template.strip():
                raise ValueError("ordinal_template must be a template ID or a reviewed name")
            world["ordinal_template"] = ordinal_template
        if ordinal_count is not None:
            if type(ordinal_count) is not int or not 2 <= ordinal_count <= world["building_count"]:
                raise ValueError("ordinal_count must be between 2 and building_count")
            world["ordinal_count"] = ordinal_count
    elif ordinal_template is not None or ordinal_count is not None:
        raise ValueError("ordinal_template and ordinal_count require ordinal_mode=on")
    paths = dict(seed=seed if route_seed is None else route_seed, num_routes=num_routes,
                 max_sampling_attempts=max_sampling_attempts, route_diversity=route_diversity,
                 min_landmark_decisions=turns, min_landmark_dependent_junctions=0,
                 **route_options(route), **route_obs)
    text = dict(seed=seed if instruction_seed is None else instruction_seed, num_variants=num_variants,
                instruction_difficulty=language, granularity=granularity or default_granularity,
                landmark_mode="voxel", road_relation_probability=probability,
                min_road_relation_decisions=minimum, **prompt_obs, **memory_options(memory))
    if wording_set != "classic":
        text["wording_set"] = wording_set
    if interaction_mode not in (None, "on", "off"):
        raise ValueError("interaction_mode must be on or off")
    # Save only effective settings. An explicit off must match old worlds exactly,
    # including when the caller still passes gate counts, sides or prompt options.
    if interaction_mode == "on" or (interaction_mode is None and interaction_types):
        kinds = interaction_types or KINDS
        if isinstance(kinds, str):
            kinds = [v.strip() for v in kinds.split(",")]
        if (not isinstance(kinds, (list, tuple)) or any(k not in KINDS for k in kinds)
                or len(set(kinds)) != len(kinds) or button_side not in ("random", "left", "right")):
            raise ValueError("Unknown gate type or button side")
        if button_side != "random" and "button" not in kinds:
            raise ValueError("--button-side requires a button world")
        if interaction_hint not in ("explicit", "partial", "off", "mixed"):
            raise ValueError("Unknown interaction hint")
        if isinstance(required_interactions, str):
            required_interactions = [v.strip() for v in required_interactions.split(",")]
        required = tuple(dict.fromkeys(required_interactions or ()))
        lo = (0 if max_interactions == 0 else 1) if min_interactions is None else min_interactions
        if type(lo) is not int or lo < 0:
            raise ValueError("min_interactions must be a nonnegative integer")
        hi = max(2, lo, len(required)) if max_interactions is None else max_interactions
        if not set(required).issubset(kinds) or type(hi) is not int or hi < max(lo, len(required)):
            raise ValueError("Inconsistent interaction constraints")
        world.update(interaction_types=",".join(kinds), button_side=button_side)
        if any(kind in REMOTE for kind in kinds):
            if type(max_trigger_distance) is not int or max_trigger_distance < MIN_TRIGGER_DISTANCE:
                raise ValueError(f"max_trigger_distance must be an integer of at least {MIN_TRIGGER_DISTANCE} blocks")
            world["max_trigger_distance"] = max_trigger_distance
        paths.update(min_interactions=lo, max_interactions=hi, required_interactions=required)
        text.update(interaction_hint=interaction_hint)
    limits = path_limits(route, memory)
    if require_feature is not None:
        if require_feature not in ("slope", "fork", "bridge"):
            raise ValueError("Unknown required route feature")
        if require_feature == "slope" and terrain == "flat":
            raise ValueError("A required slope needs gentle or rolling terrain")
        if require_feature == "fork":
            if junction_mode != "y" or route == "easy":
                raise ValueError("A required fork needs Y junctions and medium or hard route geometry")
            paths["min_diagonal_segments"] = max(1, paths["min_diagonal_segments"])
        if require_feature == "bridge" and bridge_mode != "stream":
            raise ValueError("A required bridge needs stream bridge mode")
        limits["require_feature"] = require_feature
    return dict(levels=levels, world=world, route=paths, instruction=text,
                instruction_limits=dict(min_road_relation_turns=required_turns),
                path_limits=limits, environment_limits=environment_limits(environment))
