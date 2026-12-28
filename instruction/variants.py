"""Keep route-level wording variants distinct without re-sampling the route."""

import re

from .language import _make_rng, render_instruction
from .obstacles import add_obstacle_hints
from .planner import merge_straights
from .return_to_start import add_return_cue

MAX_WORDING_RETRIES = 12


def finish_wording(route, record, config, planned, scene):
    """Finalize the wording before comparing it, including any merged cues."""
    if config.return_to_start:
        add_return_cue(route, record)
    add_obstacle_hints(route, record, config, planned=planned)
    if config.granularity in ("natural", "decision"):
        merge_straights(route, record, scene=scene if config.granularity == "natural" else None)


def _words(text):
    return tuple(re.findall(r"\w+", text.casefold()))


def _meaning(variant):
    # Preserve the cue boundaries, selected landmarks, directions and all
    # slots except the literal sentence used to join an approach to a turn.
    return [(s["group_id"], s["event_ids"], s["path_span"],
             {k: v for k, v in s["slots"].items() if k != "maneuver"})
            for s in variant["sentences"]]


def diversify_wording(route, record, config, scene, events, templates):
    """Retry only repeated final text. Keep stable IDs and the original seed."""
    seen = {}
    world, rid = record["world_id"], record["route_id"]
    for item in record["instructions"]:
        vid = item["variant_id"]
        key = _words(item["text"])
        if key in seen:
            rng = _make_rng(config.seed, world, rid, vid)
            meaning = _meaning(item)
            for attempt in range(1, MAX_WORDING_RETRIES + 1):
                result = render_instruction(
                    events, templates, world_id=world, route_id=rid, seed=rng.getrandbits(64),
                    variant_id=vid, combine_probability=config.combine_probability)
                alt = dict(result.to_dict(), instruction_id=item["instruction_id"],
                           granularity=config.granularity)
                sample = dict(world_id=world, route_id=rid, events=[e.to_dict() for e in events],
                              granularity=config.granularity, instructions=[alt])
                finish_wording(route, sample, config, True, scene)
                candidate = _words(alt["text"])
                if candidate in seen or _meaning(alt) != meaning or sample["events"] != record["events"]:
                    continue
                # Only these fields can change. All normal alignment, ordinal,
                # landmark and obstacle checks still run on the selected text.
                item.update(text=alt["text"], template_ids=alt["template_ids"],
                            sentences=alt["sentences"], wording_attempt=attempt)
                key = candidate
                break
            else:
                # Very short routes and custom templates can have just one
                # valid wording. Keep the task and flag the duplicate explicitly.
                item["duplicate_of"] = seen[key]
        seen.setdefault(key, vid)
