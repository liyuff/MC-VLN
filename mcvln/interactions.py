"""Derive gate encounters from a fixed world, never from instruction text."""

if __package__:
    from .world_generation.trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE
else:
    from world_generation.trigger_limits import DEFAULT_MAX_TRIGGER_DISTANCE, MIN_TRIGGER_DISTANCE

KINDS = ("wooden_door", "pressure_plate", "button", "lever")
REMOTE = ("pressure_plate", "lever")


def _remote(item, trigger, path, max_trigger_distance):
    """A gate can only be approached from the side with its unique control."""
    if not isinstance(trigger, (list, tuple)) or len(trigger) != 3 or any(type(n) is not int for n in trigger):
        raise ValueError("Missing remote control position")
    x, y, z = item["center"]
    dx, dz = item["direction"]
    tx, ty, tz = trigger
    gap = (x - tx)*dx + (z - tz)*dz
    lateral = (tz - z)*dx - (tx - x)*dz
    lever = item["kind"] == "lever"
    if not (type(max_trigger_distance) is int and MIN_TRIGGER_DISTANCE <= gap <= max_trigger_distance
            and abs(lateral) == 2 and ty == y + int(lever)):
        raise ValueError("Control must be beside the road and within the configured approach distance")
    branch = item["path_index"] - gap
    if branch < 2 or any(tuple(path[j]) != (x - (item["path_index"]-j)*dx, y,
                                               z - (item["path_index"]-j)*dz)
                         for j in range(branch-2, item["path_index"])):
        raise ValueError("No straight approach to remote control")
    # A lever is mounted on the near face of its post. Stand in the next cell.
    sign = (1 if lateral > 0 else -1) if lever else 0
    item.update(trigger=list(trigger), branch_index=branch,
                visit=[tx + dz*sign, y, tz - dx*sign])


def reference_path(path, gates):
    """Expand each side trip without changing the road indices used by instructions."""
    visits = {g["branch_index"]: g["visit"] for g in gates if "branch_index" in g}
    result = []
    for i, point in enumerate(path):
        result.append(list(point))
        if i not in visits:
            continue
        x, y, z = point
        tx, _, tz = visits[i]
        n = abs(tx-x) + abs(tz-z)
        if not n or (x != tx and z != tz):
            raise ValueError("Invalid remote approach")
        dx, dz = (tx-x)//n, (tz-z)//n
        for step in (*range(1, n+1), *range(n-1, -1, -1)):
            result.append([x+step*dx, y, z+step*dz])
    return result


def _button(item, button, opposite):
    x, y, z = item["center"]
    dx, dz = item["direction"]
    a, h, b = button
    lateral = (b-z)*dx - (a-x)*dz
    if h != y+1 or (a-x)*dx + (b-z)*dz != -1 or abs(lateral) != 1:
        raise ValueError("Button must face the approach and adjoin the door")
    item.update(button=list(button), reverse_button=list(opposite),
                side="left" if lateral < 0 else "right")


def mirror_interactions(items, turnaround):
    """Return crossings in execution order. A wooden door is already open on return."""
    result = list(items)
    for item in reversed(items):
        reverse = dict(item, path_index=2*turnaround-item["path_index"],
                       direction=[-v for v in item["direction"]], returning=True)
        if item["kind"] == "button":
            _button(reverse, item["reverse_button"], item["button"])
        if "branch_index" in item:
            reverse["branch_index"] = 2*turnaround - item["branch_index"]
        result.append(reverse)
    return result


def encounters(route, gates, *, max_trigger_distance=DEFAULT_MAX_TRIGGER_DISTANCE):
    if not gates:
        return []
    lookup = {tuple(g["center"]): g for g in gates}
    if len(lookup) != len(gates):
        raise ValueError("Overlapping gates")
    path = route["path_world"]
    turn = route.get("turnaround_index")
    if turn is not None:
        path = path[:turn+1]
    found = []
    for i, point in enumerate(path):
        g = lookup.get(tuple(point))
        if g is None:
            continue
        if i < 6 or i+6 >= len(path):
            raise ValueError("Insufficient approach or runout for gate")
        x, y, z = point
        dx, dz = x-path[i-1][0], z-path[i-1][2]
        if (abs(dx)+abs(dz) != 1 or g["axis"] != ("x" if dx else "z") or
                any(tuple(path[i+j]) != (x+j*dx,y,z+j*dz) for j in range(-6,7))):
            raise ValueError("Gate requires a straight crossing")
        item = dict(interaction_id=g["interaction_id"], kind=g["kind"], center=list(point),
                    path_index=i, direction=[dx,dz])
        if item["kind"] not in KINDS:
            raise ValueError("Unsupported interaction")
        if item["kind"] in REMOTE:
            _remote(item, g.get("trigger"), path, max_trigger_distance)
        if item["kind"] == "button":
            front, back = sorted(g["buttons"], key=lambda b: dx*(b[0]-x)+dz*(b[2]-z))
            _button(item, front, back)
            _button(dict(item, direction=[-dx,-dz]), back, front)
        if any(other["interaction_id"] == item["interaction_id"] for other in found):
            raise ValueError("Unexpected repeated gate on outbound route")
        if any(abs(ob["path_index"]-i)<12 for ob in route.get("obstacles",())):
            raise ValueError("Obstacle too close to gate")
        found.append(item)
    return found if turn is None else mirror_interactions(found,turn)


def validate_interactions(route, manifest):
    expected = encounters(route, manifest.get("interactions", ()),
                          max_trigger_distance=manifest.get("spec", {}).get("max_trigger_distance", DEFAULT_MAX_TRIGGER_DISTANCE))
    if route.get("interactions", []) != expected:
        raise ValueError("Interaction labels do not match world and path")
    if any("branch_index" in g for g in expected) or "reference_path_world" in route:
        if route.get("reference_path_world") != reference_path(route["path_world"], expected):
            raise ValueError("Reference path must visit remote controls in route order")


def limits(config, gates):
    lo,hi = config.min_interactions,config.max_interactions
    if lo is None:
        lo = int(bool(gates) and hi != 0)
    if hi is None:
        hi = max(2, lo, len(config.required_interactions))
    return lo,hi


def annotate(route, config, gates, *, max_trigger_distance=DEFAULT_MAX_TRIGGER_DISTANCE):
    lo,hi = limits(config,gates)
    if not gates:
        return "missing_interactions" if lo or config.required_interactions else None
    try:
        items = encounters(route, gates, max_trigger_distance=max_trigger_distance)
    except ValueError:
        return "invalid_interaction_crossing"
    if not lo <= len(items) <= hi:
        return "interaction_count"
    if not set(config.required_interactions).issubset({g["kind"] for g in items}):
        return "required_interaction_missing"
    if items:
        route["interactions"] = items
        if any("branch_index" in g for g in items):
            route["reference_path_world"] = reference_path(route["path_world"], items)
    return None
