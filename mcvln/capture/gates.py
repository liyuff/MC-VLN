"""Follow a fixed gate through its opening and check recorded crossings."""

from math import atan2, cos, degrees, dist, hypot, radians, sin

from .obstacles import relative


def requires_use(gate):
    return gate["kind"] == "button" or (
        gate["kind"] in ("wooden_door", "lever") and not gate.get("returning"))


def gate_targets(path, gates):
    """Center the player in the one-block opening without moving semantic anchors."""
    targets = list(path)
    active = {}
    for gate in gates:
        dx, dz = gate["direction"]
        branch = gate.get("branch_index")
        low, high = -5, 5
        if branch is not None:
            # Retrace the same detour off the main road on the return leg.
            low, high = min(low, branch-gate["path_index"]-1), max(high, branch-gate["path_index"]+1)
        for delta in range(low, high+1):
            i = gate["path_index"] + delta
            x, y, z = path[i]
            offset = .5 * min(1., (6-abs(delta))/3)
            if branch is not None:
                offset = max(offset, .5*min(1., (high+1-delta)/2, (delta-low+1)/2))
            targets[i] = (x + abs(dz)*offset, y, z + abs(dx)*offset)
            active[i] = gate
    return tuple(targets), active


def lever_target(gate):
    """The handle is attached to the back of its cell, facing the road."""
    x, y, z = gate["trigger"]
    vx, _, vz = gate["visit"]
    return x+.5+.35*(x-vx), y+.5, z+.5+.35*(z-vz)


def aim(gate, pose):
    """Aim at the exposed face of the wall button or the upper half of the door."""
    x, y, z = gate["center"]
    if gate["kind"] == "lever":
        a, b, c = lever_target(gate)
        x, y, z = a-.5, b-.5, c-.5
    elif gate["kind"] == "button":
        x, y, z = gate["button"]
        ax, az = gate["direction"]
        x += .43 * ax
        z += .43 * az
    else:
        y += 1
    dx, dz = x + .5 - pose.x, z + .5 - pose.z
    yaw = degrees(atan2(-dx, dz))
    pitch = degrees(atan2(pose.y + 1.62 - (y + .5), hypot(dx, dz)))
    return yaw, pitch


def _lever_aimed(gate, pos, view):
    """Check eye ray at the handle, including range and the approach side."""
    yaw, pitch = map(radians, view)
    x, y, z = pos
    a, b, c = lever_target(gate)
    dx, dy, dz = -sin(yaw)*cos(pitch), -sin(pitch), cos(yaw)*cos(pitch)
    tx, _, tz = gate["trigger"]
    vx, _, vz = gate["visit"]
    forward = (tx-vx)*dx + (tz-vz)*dz
    if forward <= 0:
        return False
    t = ((a-x)*(tx-vx) + (c-z)*(tz-vz)) / forward
    return (0 < t <= 4.5 and hypot(a-x-t*dx, c-z-t*dz) <= .21
            and abs(b-y-1.62-t*dy) <= .27)


def _activation(gate, positions, uses, views, start, stop):
    x, y, z = gate["trigger"]
    for i in range(start, stop):
        a, h, b = positions[i]
        if gate["kind"] == "pressure_plate":
            # A 0.6-wide player must intersect the plate's inset detection box.
            if max(abs(a-x-.5), abs(b-z-.5)) < .675 and -.02 <= h-y < .25:
                return i
        elif i < len(uses) and uses[i] and views is not None and i < len(views):
            if _lever_aimed(gate, positions[i], views[i]):
                return i
    return None


def _passage(gate, positions, uses, start, stop, views):
    """Use[t] generates positions[t+1]. Require a continuous walk through the opening."""
    contact = click = None
    remote = "trigger" in gate and not gate.get("returning")
    activated = None
    if remote:
        activated = _activation(gate, positions, uses, views, start, stop)
        if activated is None:
            return None
        start = activated
        if gate["kind"] == "lever":
            click = activated
    height = gate["center"][1]
    for i in range(start + 1, stop):
        prev, pos = positions[i-1], positions[i]
        a, b = relative(gate, prev)
        c, d = relative(gate, pos)
        if dist(prev, pos) > .6 or abs(pos[1]-height) > .25:
            if remote and dist(prev, pos) > .6:
                return None
            contact = click = None
            continue
        if not remote and i-1 < len(uses) and uses[i-1] and -4.5 <= a < 0 and abs(b) <= 1.5:
            click = i-1
        if a <= -.8 < c:
            contact = i
        if contact is None:
            continue
        # One-block opening minus the player's 0.30 half-width on each side.
        if c <= -.8 or abs(d) > .201 or abs(b) > .201:
            contact = None
            continue
        if c >= .8:
            if requires_use(gate) and click is None:
                contact = None
                continue
            result = dict(entry=contact, exit=i, use_frame=click)
            if remote:
                result["trigger_frame"] = activated
            return result
    return None


def check_gate_passages(route, positions, uses, *, turnaround=None, views=None):
    """Use world-space trajectories, not requested actions or distance to the goal."""
    cursor = 0
    results = []
    for gate in route.get("interactions", ()):
        returning = gate.get("returning", False)
        if returning:
            cursor = max(cursor, turnaround if turnaround is not None else len(positions))
        stop = len(positions) if returning or turnaround is None else turnaround+1
        hit = _passage(gate, positions, uses, cursor, stop, views)
        if hit:
            cursor = hit["exit"]
        results.append(dict(interaction_id=gate["interaction_id"], kind=gate["kind"],
                            path_index=gate["path_index"], phase="return" if returning else "outbound",
                            passed=bool(hit), **(hit or {})))
    return results
