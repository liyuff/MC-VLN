"""Plan landmark references before rendering and merge only safe straight runs."""
from pathlib import Path

from .intervals import can_merge, counted_run
from .landmarks import LandmarkPlanner
from .natural import phrase_directions, plural_reference


def build_planner(scene, manifest, settings, legacy, *, cache_ratios=False, world=None):
    """Pin the resolved mode for saved-file replay, even if the map moves."""
    if legacy or settings["landmark_mode"] == "legacy":
        settings["landmark_mode"] = "legacy"
        return None
    voxels = Path(settings["map_dir"]) / "voxels.npz"
    if settings["landmark_mode"] == "auto":
        settings["landmark_mode"] = "voxel" if scene.buildings and voxels.is_file() else "semantic"
    index = None
    if settings["landmark_mode"] == "voxel":
        if world is None:
            from common.world_context import WorldContext
            world = WorldContext(manifest, voxels.parent, scene=scene)
        index = world.visibility(settings["visibility"], cache_ratios=cache_ratios)
    return LandmarkPlanner(scene, settings["visibility"]["landmark_max_distance"], index)


def _straight_run(parts, events, *, natural=False):
    """Retain the landmarks in travel order and account for every junction."""
    refs = []
    steps = []
    for s in parts:
        slots = s["slots"]
        a, b = s["event_span"]
        junctions = [e for e in events[a:b] if e["type"] == "JUNCTION"]
        if len(junctions) != 1 or junctions[0]["route_index"] != s["path_span"][1]:
            return None
        if s["group_id"] == "KEEP_STRAIGHT" or slots.get("landmark_ref"):
            # An optional landmark on a straight approach can mark progress
            # without claiming the junction itself lies beside it.
            refs.append(slots.get("landmark_ref") or slots["approach_ref"])
            steps.append("past " + refs[-1])
        elif slots.get("approach_ref"):
            return None  # Don't lose a distinct second cue on the other side.
        elif slots.get("side_road"):
            steps.append("past the side road on your " + slots["side_road"])
        elif slots.get("junction_ref"):
            steps.append("through " + slots["junction_ref"])
        else:
            return None
    if not refs:
        if len(set(steps)) != 1:
            return None
        number = {2: "two", 3: "three"}[len(steps)]
        if steps[0].startswith("past the side road"):
            side = parts[0]["slots"]["side_road"]
            text = f"Go straight past the next {number} side roads on your {side}."
        elif steps[0].startswith("through "):
            noun = "crossroads" if natural and steps[0] == "through the next crossroads" else "junctions"
            text = f"Go straight through the next {number} {noun}."
        else:
            return None
    elif len(set(steps)) != len(steps):
        return None
    else:
        locations = [step.rpartition(" on your ") for step in steps]
        side = locations[0][2]
        if side in ("left", "right") and all(tail == side for _, _, tail in locations):
            names = [head.removeprefix("past ") for head, _, _ in locations]
            if len(names) == 2:
                text = f"Go straight past {names[0]} and then {names[1]}, both on your {side}."
            else:
                text = f"Go straight past {names[0]}, {names[1]}, and {names[2]}, all on your {side}."
        elif len(steps) == 2:
            first, second = locations
            if (first[1] and second[1] and first[0] == second[0]
                    and (not natural or not plural_reference(first[0]))):
                steps[1] = "past the one on your " + second[2]
            if natural and first[0] != second[0] and all(s.startswith("past ") for s in steps):
                text = "Head straight " + steps[0] + ", then " + steps[1].removeprefix("past ") + "."
            elif natural and "the one on your" not in steps[1]:
                text = "Head straight " + steps[0] + " and " + steps[1] + "."
            else:
                text = "Continue straight " + steps[0] + ", then " + steps[1] + "."
        else:
            text = f"Go straight {steps[0]}, {steps[1]}, and {steps[2]}."
    return _run_cue(parts, text, refs)


def _run_cue(parts, text, refs):
    return dict(group_id="STRAIGHT_RUN", template_id="straight_run", text=text,
                event_ids=[eid for s in parts for eid in s["event_ids"]],
                event_span=[parts[0]["event_span"][0], parts[-1]["event_span"][1]],
                path_span=[parts[0]["path_span"][0], parts[-1]["path_span"][1]],
                slots={"direction": "straight", "landmark_refs": refs})


def merge_straights(route, record, *, scene=None):
    """Keep one complete partition of the same events, including any return cue."""
    if not route.get("edge_distances"):
        raise ValueError(f"{record['granularity']} granularity requires anchor edge distances")
    events = record["events"]
    for variant in record["instructions"]:
        source = variant["sentences"]
        result = []
        cursor = 0
        while cursor < len(source):
            sentence = source[cursor]
            count = 1
            for n in (3, 2):
                if cursor + n > len(source):
                    continue
                parts = source[cursor:cursor+n]
                if can_merge(route, events, sentence["path_span"][0], parts[-1]["path_span"][1]):
                    merged = _straight_run(parts, events, natural=scene is not None)
                    if merged:
                        sentence, count = merged, n
                        break
            if scene is not None and count == 3 and not sentence["slots"]["landmark_refs"]:
                while cursor + count < len(source):
                    following = source[cursor+count]
                    if following["group_id"] not in ("SIDE_ROAD", "JUNCTION_STRAIGHT"):
                        break
                    text = counted_run(route, events, sentence["path_span"][0], following["path_span"][1])
                    if not text:
                        break
                    count += 1
                    sentence = _run_cue(source[cursor:cursor+count], text, [])
            result.append(sentence)
            cursor += count
        if scene is not None:
            phrase_directions(route, events, variant, result, scene)
        char = 0
        for i, sentence in enumerate(result, 1):
            end = char + len(sentence["text"])
            sentence.update(sentence_id=f"sentence_{i:04d}", char_span=[char, end])
            char = end + 1
        variant.update(sentences=result, text=" ".join(s["text"] for s in result),
                       template_ids=[s["template_id"] for s in result])
