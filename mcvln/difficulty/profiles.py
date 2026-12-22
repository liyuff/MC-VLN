"""Resolve all five axes before touching a map. Per-axis overrides win."""

from secrets import randbits

from ..instruction.config import ROAD_PRESETS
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
    "hard":   (1, 1, "decision"),
}


def make_plan(difficulty="medium", *, overrides=None, seed=None, route_seed=None,
              instruction_seed=None, num_routes=1, num_variants=1, max_sampling_attempts=3000,
              bypass_side=None, obstacle_hint=None, granularity=None, style=None,
              road_relation_probability=None, min_road_relation_decisions=None,
              min_road_relation_turns=None):
    """Return a serializable plan, including effective defaults and actual seeds."""
    if difficulty not in LEVELS or set(overrides or {}) - set(AXES):
        raise ValueError("Invalid difficulty or unknown axis")
    levels = dict.fromkeys(AXES, difficulty)
    levels.update(overrides or {})
    if any(value not in LEVELS for value in levels.values()):
        raise ValueError("Each axis must be easy, medium or hard")
    if any(type(n) is not int or n < 1 for n in (num_routes, num_variants, max_sampling_attempts)):
        raise ValueError("Route count, variant count and attempt limit must be positive integers")
    seed = randbits(63) if seed is None else seed
    if any(type(n) is not int or not -2**63 <= n < 2**63
           for n in (seed, route_seed, instruction_seed) if n is not None):
        raise ValueError("Seeds must be signed 64-bit integers")
    route, language, environment, obstacle, memory = (levels[k] for k in AXES)
    world_obs, route_obs, prompt_obs = obstacle_options(obstacle, bypass_side)
    if obstacle == "easy" and (bypass_side is not None or obstacle_hint not in (None, "off")):
        raise ValueError("Easy obstacles are disabled. Select medium or hard for hints or sides.")
    if obstacle_hint is not None:
        if obstacle_hint not in ("on", "off", "mixed"):
            raise ValueError("Invalid obstacle_hint")
        prompt_obs["obstacle_hint"] = obstacle_hint
    if granularity not in (None, "anchor", "decision"):
        raise ValueError("Invalid granularity")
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
    if style is not None:
        world["style"] = style
    paths = dict(seed=seed if route_seed is None else route_seed, num_routes=num_routes,
                 max_sampling_attempts=max_sampling_attempts,
                 min_landmark_decisions=turns, min_landmark_dependent_junctions=0,
                 **route_options(route), **route_obs)
    text = dict(seed=seed if instruction_seed is None else instruction_seed, num_variants=num_variants,
                instruction_difficulty=language, granularity=granularity or default_granularity,
                landmark_mode="voxel", road_relation_probability=probability,
                min_road_relation_decisions=minimum, **prompt_obs, **memory_options(memory))
    return dict(levels=levels, world=world, route=paths, instruction=text,
                instruction_limits=dict(min_road_relation_turns=required_turns),
                path_limits=path_limits(route, memory), environment_limits=environment_limits(environment))
