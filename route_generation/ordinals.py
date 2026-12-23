"""Guide the existing constrained path search through repeated frontages."""
from instruction.config import VISIBILITY_DEFAULTS


def approach_prefixes(scene, graph):
    """Return both travel directions. These are search hints, never proof of a cue."""
    row = {scene.frontages[k] for k, b in scene.buildings.items()
           if b.get("ordinal_member") and k in scene.frontages}
    required = scene.ordinal_count or 2
    if len(row) < required:
        return ()
    axis = 0 if len({p[1] for p in row}) == 1 else 1
    fixed = next(iter(row))[1-axis]
    line = sorted((a.world_pos[2*axis], aid) for aid, a in graph.anchors.items()
                  if a.source_kind == "road_node" and a.world_pos[2*(1-axis)] == fixed)
    fronts = {pos[axis] for pos in row}
    approaches = []
    for order in (line, line[::-1]):
        for i, (start, _) in enumerate(order):
            hits = [j for j in range(i+1, len(order)) if order[j][0] in fronts]
            if len(hits) < required or abs(order[hits[0]][0] - start) <= VISIBILITY_DEFAULTS["min_visible_distance"]:
                continue
            for j in hits[required-1:]:
                approach = tuple(aid for _, aid in order[i:j+1])
                if all(any(other == b for other, _ in graph.neighbors(a)) for a, b in zip(approach, approach[1:])):
                    approaches.append(approach)
                if scene.ordinal_count is not None:
                    break
    return tuple(approaches)
