"""Physical movement targets and checks for road obstacles and gaps.

The integer route is a semantic centerline used for sentences and node indices.
Voxel (x, z) occupies [x,x+1] by [z,z+1]. Keep its half-cell offset local to
the obstacle instead of changing the route's start, finish or anchor positions.
"""

from math import dist, hypot

from world_generation.obstacles import gap_offsets


def relative(obstacle, position):
    x, _, z = position
    cx, _, cz = obstacle["center"]
    dx, dz = obstacle["direction"]
    x, z = x - cx - .5, z - cz - .5
    return x * dx + z * dz, z * dx - x * dz  # forward, right


def gap_edges(obstacle):
    """Near and far block faces in the player's forward coordinate system."""
    offsets = gap_offsets(obstacle)
    if not offsets:
        return None
    # A two-cell pit is asymmetric about the marked voxel. Reverse the
    # physical offsets on the return leg, without moving its world center.
    sign = sum(obstacle["direction"])
    along = [sign * value for value in offsets]
    return min(along) - .5, max(along) + .5


def motion_targets(path, obstacles, *, jump_path_version=2):
    """Keep point count and longitudinal positions. Leave enough space to realign."""
    targets = list(path)
    jump_at = {}
    for ob in obstacles:
        center = ob["path_index"]
        dx, dz = ob["direction"]
        lateral = 0
        if ob["kind"] == "bypass":
            lateral = {"right": 1, "left": -1}[ob["reference_side"]]
        elif ob["kind"] == "jump":
            gap = gap_offsets(ob)
            radius = 4 if gap else 3
            for j in range(center-radius, center+radius+1):
                jump_at[j] = ob
            if gap or jump_path_version >= 2:
                # Full-width jumps need no sideways movement. Preserve the
                # integer path through takeoff and landing. Keep the old
                # half-block shift only when replaying v1 solid obstacles.
                continue
        else:
            raise ValueError("Unknown obstacle kind")
        # Right in Minecraft XZ is (-dz, dx). The same physical lane is used
        # in reverse when both the direction and the relative side reverse.
        for delta in range(-5, 6):
            j = center + delta
            x, y, z = path[j]
            weight = min(1., (6-abs(delta))/4)
            targets[j] = (x + (abs(dz)*.5 - dz*lateral)*weight, y,
                          z + (abs(dx)*.5 + dx*lateral)*weight)
    return tuple(targets), jump_at


def _gap_passage(obstacle, edges, positions, jumps, start, stop):
    """Require a single on-road flight from the near lip to the far bank."""
    near, far = edges
    y = obstacle["center"][1]
    takeoff = None
    for i in range(start + 1, stop):
        prev, pos = positions[i-1], positions[i]
        a, b = relative(obstacle, prev)
        c, d = relative(obstacle, pos)
        # A vanilla sprint jump moves ~.48 horizontally and .42 vertically
        # in the first tick, longer than the .6 Euclidean limit for fences.
        if (max(abs(b), abs(d)) > 1.201 or hypot(c-a, d-b) > .55
                or abs(pos[1] - prev[1]) > .5 or pos[1] < y - .01):
            takeoff = None
            continue
        if takeoff is None:
            # A player's foot box extends .30 blocks beyond its center.
            # A jump may start with its center already slightly over the lip.
            if (a < near + .30 and abs(prev[1]-y) <= .01 and pos[1] > y + .01
                    and i-1 < len(jumps) and jumps[i-1]):
                takeoff = i
                peak = pos[1]
        elif pos[1] <= y + .01:
            # First touchdown ends this attempt. Falling into lava, climbing
            # back out or jumping again in the pit cannot complete the flight.
            if c > far - .30 and peak >= y + .9:
                return dict(entry=takeoff, exit=i, actual_side=None)
            takeoff = None
        else:
            peak = max(peak, pos[1])
    return None


def _passage(obstacle, positions, jumps, start, stop):
    """Find an actual forward crossing of the obstacle, never just a turn or proximity."""
    edges = gap_edges(obstacle)
    if edges is not None:
        return _gap_passage(obstacle, edges, positions, jumps, start, stop)
    # Player half-width .30 plus block half-width .50. On a three-block
    # road the player's center must fit within 1.20 of the centerline.
    edge = .8
    contact = None
    side = None
    _, y, _ = obstacle["center"]
    for i in range(start+1, stop):
        prev, pos = positions[i-1], positions[i]
        a, b = relative(obstacle, prev)
        c, d = relative(obstacle, pos)
        if dist(prev, pos) > .6:
            contact = None
            continue
        if a <= -edge and c > -edge:
            contact = i
            side = "left" if d < 0 else "right"
        if contact is None:
            continue
        if c <= -edge:
            contact = None
            continue
        if max(abs(b), abs(d)) > 1.201:
            contact = None
            continue
        if obstacle["kind"] == "bypass":
            if min(abs(b), abs(d)) < .799 or b*d <= 0 or abs(pos[1]-y) > .75:
                contact = None
                continue
        elif c < edge and pos[1] < y + .999:
            contact = None
            continue
        if c >= edge:
            if obstacle["kind"] == "jump":
                # Action[t] produced pose[t+1]. An automatic step or a
                # walk on the grass beside the barrier cannot earn a jump.
                if not any(jumps[max(start, contact-12):contact]):
                    contact = None
                    continue
                landing = next((j for j in range(i, stop)
                                if abs(positions[j][1]-y) <= .15), None)
                if landing is None:
                    return None
                return dict(entry=contact, exit=landing, actual_side=None)
            return dict(entry=contact, exit=i, actual_side=side)
    return None


def check_crossings(route, positions, jumps, *, hinted, turnaround=None, expert=False):
    """Report passage, side and return consistency in reference order.

    The expert must execute its saved reference. An unprompted model may
    choose either lane but must retrace its own outbound side on return.
    """
    turn = route.get("turnaround_index")
    outbound = {}
    cursor = 0
    results = []
    for ob in route.get("obstacles", []):
        back = turn is not None and ob["path_index"] > turn
        if back:
            cursor = max(cursor, turnaround if turnaround is not None else len(positions))
        end = len(positions) if back or turnaround is None else turnaround+1
        oid = ob["obstacle_id"]
        hit = _passage(ob, positions, jumps, cursor, end)
        expected = None
        if ob["kind"] == "bypass":
            if expert:
                expected = ob["reference_side"]
            elif back:
                expected = {"left": "right", "right": "left"}.get(outbound.get(oid))
            elif hinted and ob["side"] != "either":
                expected = ob["side"]
        actual = hit["actual_side"] if hit else None
        if hit:
            cursor = hit["exit"]
            if not back:
                outbound[oid] = actual
        results.append(dict(obstacle_id=oid, path_index=ob["path_index"], kind=ob["kind"],
                            phase="return" if back else "outbound", required_side=expected,
                            actual_side=actual, crossed=hit is not None,
                            passed=bool(hit and (expected is None or actual == expected))))
    return results
