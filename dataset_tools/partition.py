"""Prepare a deterministic split without separating recordings of the same walk."""
from collections import defaultdict
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import tempfile

from route_generation.overlap import coverage, road_edges


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def layout_key(manifest, world_id):
    """Compare the fixed street layout, not save files, road IDs or obstacle state."""
    streets = []
    segments = manifest.get("road_network", {}).get("segments", ())
    for segment in segments.values() if isinstance(segments, dict) else segments:
        line = tuple((p[0], p[-1]) for p in segment.get("centerline", ()))
        if line:
            streets.append((min(line, line[::-1]), segment.get("width", 0)))
    buildings = []
    entries = manifest.get("buildings", ())
    for building in entries.values() if isinstance(entries, dict) else entries:
        box = building.get("footprint_xz") or building.get("bbox")
        if box:
            buildings.append(tuple((box[k][0], box[k][-1]) for k in ("min", "max")))
    if not streets and not buildings:
        # Pre-manifest geometry fixtures cannot establish equivalence.
        return "legacy:" + world_id
    return _digest((sorted(streets), sorted(buildings)))


def layouts(root, worlds):
    from .validation import read
    return {wid: layout_key(read(root / "worlds" / wid / "manifest.json"), wid)
            for wid in sorted(worlds)}


def _components(paths, threshold):
    """Return connected groups, including A–B–C when A and C barely intersect."""
    parent = {rid: rid for rid in paths}

    def find(rid):
        while rid != parent[rid]:
            parent[rid] = parent[parent[rid]]
            rid = parent[rid]
        return rid

    for a, b in combinations(paths, 2):
        if coverage(paths[a], paths[b]) >= threshold:
            parent[find(a)] = find(b)
    groups = defaultdict(set)
    for rid in paths:
        groups[find(rid)].add(rid)
    return list(groups.values())


def outbound_edges(route):
    last = route["turnaround_index"] if route.get("task") == "return_to_start" else route["num_steps"]
    # The layout is superflat. Different save elevations still show the same streets.
    return road_edges((p[0], p[-1]) for p in route["path_world"][:last+1])


def check_threshold(value):
    if not 0 < value <= 1:
        raise ValueError("Road overlap must be greater than zero and at most one")


def check_overlap(root, samples, groups, layout, threshold):
    """Optional publication check on top of the ordinary dataset checks."""
    from .validation import read
    check_threshold(threshold)
    by_layout = defaultdict(dict)
    for split in ("train", "val_seen"):
        for eid in groups[split]:
            row = samples[eid]
            by_layout[layout[row["world_id"]]][row["route_id"]] = split
    for assignments in by_layout.values():
        if len(set(assignments.values())) < 2:
            continue
        edges = {rid: outbound_edges(read(root / "routes" / rid / "route.json")) for rid in assignments}
        for a, b in combinations(edges, 2):
            if assignments[a] != assignments[b] and coverage(edges[a], edges[b]) >= threshold:
                raise ValueError(f"Train/val_seen road overlap at or above {threshold}: {a}, {b}")


def plan(rows, layout, route_edges, *, seed, val_unseen_worlds, test_worlds,
         overlap=0.8, val_seen=True):
    """Reserve complete layouts. Use one independent route group per eligible training layout."""
    from .validation import SPLITS
    check_threshold(overlap)
    if any(type(n) is not int or n < 0 for n in (val_unseen_worlds, test_worlds)):
        raise ValueError("Held-out world counts must be non-negative integers")
    by_layout = defaultdict(dict)
    for row in rows:
        wid = row["world_id"]
        by_layout[layout[wid]][row["route_id"]] = wid
    order = sorted(by_layout, key=lambda key: _digest((seed, key)))
    if test_worlds + val_unseen_worlds >= len(order):
        raise ValueError("Reserve at least one training layout")
    decisions = {}
    no_seen = []
    for i, key in enumerate(order):
        worlds = by_layout[key]
        if i < test_worlds:
            name = "test"
        elif i < test_worlds + val_unseen_worlds:
            name = "val_unseen"
        else:
            name = "train"
        decisions.update(dict.fromkeys(worlds, name))
        if name != "train" or not val_seen:
            continue
        paths = {rid: route_edges(rid) for rid in worlds}
        groups = _components(paths, overlap)
        # A training recording must remain for each actual val_seen world ID.
        eligible = [g for g in groups if {worlds[r] for r in g} <= {worlds[r] for r in worlds if r not in g}]
        if not eligible:
            no_seen.append(sorted(set(worlds.values())))
            continue

        def rank(group):
            # Prefer small groups. Repeated captures/wordings should not tip the balance.
            signatures = sorted({_digest(sorted(paths[rid].items())) for rid in group})
            return len(signatures), _digest((seed, key, signatures))

        decisions.update(dict.fromkeys(min(eligible, key=rank), "val_seen"))
    result = {name: [] for name in SPLITS}
    for row in rows:
        result[decisions[row["route_id"]]].append(row["episode_id"])
    return result, no_seen


def _install(root, groups):
    """Install four checked JSON files together. Keep the previous directory for rollback."""
    from .writer import _dump
    dest = root / "splits"
    if dest.is_symlink() or any(not f.is_file() or f.is_symlink() for f in dest.iterdir()):
        raise ValueError("Expected a regular splits directory")
    if {p.name for p in dest.iterdir()} != {n + ".json" for n in groups}:
        raise ValueError("The splits directory has extra or missing files")
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".split-plan-") as tmp:
        fresh = Path(tmp) / "splits"
        fresh.mkdir()
        for name, ids in groups.items():
            _dump(fresh / (name + ".json"), ids)
        backup = Path(tempfile.mkdtemp(dir=root.parent, prefix=root.name + "-previous-")) / "splits"
        dest.rename(backup)
        try:
            fresh.rename(dest)
        except BaseException:
            backup.rename(dest)
            raise
    return backup


def partition_dataset(directory, *, apply=False, **options):
    """Preview unless explicitly asked to publish. Do not copy frames or renumber the index."""
    from .validation import _rows, _verify_splits, outbound_key, read, verify_dataset
    from .writer import dataset_lock
    root = Path(directory).resolve(strict=True)
    with dataset_lock(root):
        verify_dataset(root)
        rows = list(_rows(root))
        layout = layouts(root, {r["world_id"] for r in rows})
        routes = {r["route_id"]: r["world_id"] for r in rows}

        def load(rid):
            return read(root / "routes" / rid / "route.json")

        groups, missing = plan(rows, layout, lambda rid: outbound_edges(load(rid)), **options)
        samples = {r["episode_id"]: r for r in rows}
        _verify_splits(root, samples, {rid: outbound_key(load(rid)) for rid in routes},
                       groups=groups, overlap=options.get("overlap", 0.8))
        report = dict(applied=False, options=options, layouts=len(set(layout.values())),
                      episodes={k: len(v) for k, v in groups.items()}, no_val_seen=missing,
                      assignment_sha256=_digest(groups))
        if apply and any(read(root / "splits" / (k + ".json")) != v for k, v in groups.items()):
            backup = _install(root, groups)
            report.update(applied=True, previous_splits=str(backup))
        return report
