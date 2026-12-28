"""Evaluation-only distance tracking. No navigation state goes to the model."""

from collections import deque
import math

from .defaults import MN_WINDOW

EVAL_MODES = ("daily", "benchmark")
DEFAULT_EVAL_MODE = "daily"


def progress_reference(route):
    """Center the progress check on the physical road through a bypass."""
    path = route["path_world"]
    reference = list(path)
    for obstacle in route.get("obstacles", ()):
        if obstacle["kind"] != "bypass":
            continue
        center = obstacle["path_index"]
        dx, dz = obstacle["direction"]
        # The same six-block approach as capture.obstacles.motion_targets,
        # retaining both possible lanes regardless of expert or hinted side.
        for i in range(max(1, center - 5), min(len(path) - 1, center + 6)):
            if i == route.get("turnaround_index"):
                continue
            x, y, z = path[i]
            offset = .5 * min(1., (6 - abs(i - center)) / 4)
            reference[i] = (x + abs(dz) * offset, y, z + abs(dx) * offset)
    return reference


def _project(reference, step, position):
    """Fractional step on the closest adjacent segment, preferring the earlier one."""
    x, _, z = reference[step]
    px, _, pz = position
    best, result = 0., float(step)
    for i in (step - 1, step + 1):
        if not 0 <= i < len(reference):
            continue
        a, _, b = reference[i]
        dx, dz = a - x, b - z
        length = math.hypot(dx, dz)
        if length:
            along = ((px - x) * dx + (pz - z) * dz) / length
            if along > best:
                best = along
                result = step + (i - step) * min(1., along / length)
    return result


class MnStop:
    """Track every simulation tick but check once per completed decision."""

    THRESHOLD = 20.0
    WINDOW = MN_WINDOW
    RECOVERY = 1.0
    TRACK_RADIUS = 1.5
    MIN_ADVANCE = .1

    def __init__(self, goal, mode=DEFAULT_EVAL_MODE, *, reference=None):
        if mode not in EVAL_MODES:
            raise ValueError(f"Unknown evaluation mode: {mode!r}")
        self.goal = tuple(goal)
        self.enabled = mode == "daily"
        self.minimum = self.distance = math.inf
        self.window = deque(maxlen=self.WINDOW)
        self.triggered = False
        self.reference = reference if self.enabled else None
        self.progress = 0
        self.progress_resets = 0
        self.credited = self.checked_progress = 0.
        self.on_track = False
        self.last_position = None
        self.travel = 0.

    def _advance(self, position):
        # Legitimate detours can move away from the goal for a long time.
        # Track only nearby, ordered reference steps on the current leg.
        # Visits to a distant crossing, standing still, and circling back
        # over already credited steps must not reset the window.
        if not self.reference:
            return
        xz = position[0], position[2]
        if self.last_position is not None:
            self.travel += math.dist(xz, self.last_position)
        self.last_position = xz
        # A bypass can temporarily leave the corridor. Allow re-entry in
        # proportion to actual travel, bounded by the distance threshold.
        # Pure rotation or an idle frame cannot increase the search range.
        reach = int(min(self.THRESHOLD, self.travel + self.TRACK_RADIUS))
        start = self.progress
        stop = min(start + reach + 1, len(self.reference))
        distance, step = min((math.dist(position, self.reference[i]), i)
                             for i in range(start, stop))
        self.on_track = distance <= self.TRACK_RADIUS
        if not self.on_track:
            return
        if step > start:
            self.progress = step
            self.travel = 0.
        # A one-tick move can be much shorter than a grid step. Credit
        # new terrain only, accumulating small movements past a fixed mark.
        projected = _project(self.reference, step, position)
        if projected >= self.credited + self.MIN_ADVANCE:
            self.credited = projected
            if self.window:
                self.progress_resets += 1
                self.window.clear()

    def observe(self, position):
        """Include the initial pose and intermediate ticks, even between photos."""
        self.distance = math.dist(position, self.goal)
        if not math.isfinite(self.distance):
            raise ValueError("Invalid distance to goal")
        if self.distance < self.minimum:
            self.minimum = self.distance
            self.window.clear()
        self._advance(position)

    def check(self):
        """Called only if another model request would otherwise be made."""
        if not self.enabled:
            return False
        advanced = self.credited > self.checked_progress
        self.checked_progress = self.credited
        if self.distance <= self.minimum + self.THRESHOLD:
            self.window.clear()
            return False
        # Do not count an advancing decision as the first stalled one.
        # If it passed a reference point but finished off the route, the
        # current endpoint must still count toward the distance window.
        if advanced and self.on_track:
            return False
        self.window.append(self.distance)
        # Roll the window while the agent is making progress back to the goal.
        self.triggered = (len(self.window) == self.WINDOW
                          and self.window[0] - self.window[-1] <= self.RECOVERY)
        return self.triggered

    def details(self):
        return dict(enabled=self.enabled, triggered=self.triggered,
                    rule_version=3, ordered_progress_guard=bool(self.reference),
                    reference_step=self.progress if self.reference else None,
                    min_advance_steps=self.MIN_ADVANCE,
                    credited_step=self.credited if self.reference else None,
                    progress_resets=self.progress_resets, track_radius=self.TRACK_RADIUS,
                    min_distance=self.minimum, threshold_blocks=self.THRESHOLD,
                    window=self.WINDOW, recovery_blocks=self.RECOVERY,
                    distances=list(self.window))

