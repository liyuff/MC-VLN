"""Optional, ordered world-seed fallbacks for incomplete route batches."""
import json
from pathlib import Path

from .pipeline import generate, InsufficientRoutes, _save


def _settings(plan):
    return {**plan, **{key: {k: v for k, v in plan[key].items() if k != "seed"}
                       for key in ("world", "route", "instruction")}}


def generate_with_reserves(directory, plans):
    """Never retry an I/O, configuration or validation error as a sampling shortfall."""
    plans = list(plans)
    seeds = [plan["world"]["seed"] for plan in plans]
    if not plans or len(set(seeds)) != len(seeds):
        raise ValueError("Pass at least one plan and use distinct world seeds")
    if any(_settings(plan) != _settings(plans[0]) for plan in plans[1:]):
        raise ValueError("Reserve plans may only change seeds")
    root = Path(directory).expanduser().absolute()
    if root.is_symlink() or (root.exists() and (not root.is_dir() or any(root.iterdir()))):
        raise FileExistsError(f"Reserve generation needs a new or empty directory: {root}")
    root.mkdir(parents=True, exist_ok=True)
    selection = root / "selection.json"
    attempts = []
    style = plans[0]["world"].get("style")
    for source in plans:
        name = f"map_{source['world']['seed']}"
        folder = root / name
        plan = source
        if style and "style" not in source["world"]:
            plan = dict(source, world=dict(source["world"], style=style))
        record = dict(map=name, seed=plan["world"]["seed"], route_seed=plan["route"]["seed"],
                      instruction_seed=plan["instruction"]["seed"], requested=plan["route"]["num_routes"])
        try:
            receipt = generate(folder, plan)
        except InsufficientRoutes as error:
            if not style:
                style = json.loads((folder / "manifest.json").read_bytes())["spec"]["style"]
            attempts.append(dict(record, status="shortfall", generated=error.generated,
                                 failure_reasons=error.rejections,
                                 report=error.path.relative_to(root).as_posix()))
            continue
        attempts.append(dict(record, status="complete", generated=receipt["num_routes"],
                             report=Path(receipt["report_path"]).relative_to(root).as_posix()))
        _save(selection, dict(seeds=seeds, attempts=attempts, selected=name))
        return dict(receipt, selection_path=str(selection))
    _save(selection, dict(seeds=seeds, attempts=attempts, selected=None))
    raise ValueError(f"No complete route batch in {len(attempts)} attempts. See {selection}")
