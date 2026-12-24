"""Soft, deterministic preferences between already feasible outward trajectories."""
from collections import Counter
from itertools import combinations

from instruction.events import PASS_DISTANCE
from instruction.house_ordinals import count_templates


class _Path:
    def __init__(self, route, scene):
        points = tuple(map(tuple, route["path_world"]))
        self.start, self.end = points[0], points[-1]
        self.steps = tuple(zip(points, points[1:]))
        self.edges = Counter(self.steps)
        self.turns = {(b, c) for a, b, c in zip(points, points[1:], points[2:])
                      if (b[0]-a[0], b[2]-a[2]) != (c[0]-b[0], c[2]-b[2])}
        self.ranks = {}
        self.tail = Counter()
        if scene is not None and scene.ordinal_mode == "on":
            # Use physical counting opportunities for standalone sampling too.
            # Shared approaches are allowed; look for different exits afterwards.
            last = None
            for at, bid, _, meta in count_templates([(x, z) for x, _, z in points], scene, PASS_DISTANCE):
                self.ranks[bid] = meta["building_ordinal"]
                last = at if last is None else max(last, at)
            if last is not None:
                self.tail.update(self.steps[last:])


def _coverage(a, b):
    if not a or not b:
        return 0.0
    return sum((a & b).values()) / min(a.total(), b.total())


def _contrast(a, b):
    """Preserve matched suffixes which count the same building from different origins."""
    if not any(a.ranks[k] != b.ranks[k] for k in a.ranks.keys() & b.ranks.keys()):
        return False
    n = min(len(a.steps), len(b.steps))
    return a.steps[-n:] == b.steps[-n:]


def _cost(path, others):
    """Lower is better. Equal costs keep the first draw, independent of hash iteration."""
    worst = total = 0.0
    for other in others:
        shared = _coverage(path.edges, other.edges)
        repeated = (path.start == other.start) + (path.end == other.end)
        turns = len(path.turns & other.turns) / max(1, min(len(path.turns), len(other.turns)))
        # An unavoidable ordinal approach is counted once; shared steps after
        # the last count also cost a second time, scaled to the shorter route.
        tail = sum((path.tail & other.tail).values()) / min(len(path.steps), len(other.steps))
        worst = max(shared, worst)
        total += shared + tail + 0.5 * (turns + repeated)
    return worst, total


def _summary(paths):
    peak = total = 0.0
    pairs = 0
    for a, b in combinations(paths, 2):
        overlap = _coverage(a.edges, b.edges)
        total += overlap
        peak = max(peak, overlap)
        pairs += 1
    return dict(starts=len({p.start for p in paths}), goals=len({p.end for p in paths}),
                pairs=pairs, mean_directed_overlap=round(total / max(1, pairs), 6),
                max_directed_overlap=round(peak, 6))


def diversify(routes, budgets, scene, draw):
    """Spend only unused per-slot attempts. Never remove a qualified route on failure."""
    paths = [_Path(r, scene) for r in routes]
    protected = {slot for i, j in combinations(range(len(paths)), 2)
                 if _contrast(paths[i], paths[j]) for slot in (i, j)}
    info = dict(before=_summary(paths), protected=[routes[i]["route_id"] for i in sorted(protected)],
                attempts=0, replaced=[], kept=[])
    rejected = Counter()
    for slot in range(1, len(routes)):
        if slot in protected:
            continue
        others = paths[:slot] + paths[slot+1:]
        old = paths[slot]
        starts = {p.start for p in others}
        goals = {p.end for p in others}
        worst, total = _cost(old, others)
        # Otherwise independent paths into the same destination are useful.
        # This is a search trigger only; it never disqualifies the current route.
        if not worst or (worst < 0.5 and old.start not in starts and old.end not in goals):
            continue
        budget = min(512, budgets[slot])
        if not budget:
            info["kept"].append(routes[slot]["route_id"])
            continue

        def improves(route):
            trial = _Path(route, scene)
            if any(trial.steps == p.steps for p in others):
                return False
            if old.start not in starts and trial.start in starts:
                return False
            if old.end not in goals and trial.end in goals:
                return False
            peak, score = _cost(trial, others)
            return peak <= worst and score < total

        candidate, failures = draw(slot, budget, improves)
        rejected.update(failures)
        info["attempts"] += sum(failures.values()) + int(candidate is not None)
        if candidate is None:
            info["kept"].append(routes[slot]["route_id"])
        else:
            routes[slot] = candidate
            paths[slot] = _Path(candidate, scene)
            info["replaced"].append(candidate["route_id"])
    return dict(info, after=_summary(paths), search_rejections=dict(rejected))
