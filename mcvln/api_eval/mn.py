"""Evaluation-only distance tracking. No navigation state goes to the model."""

from collections import deque
import math

EVAL_MODES = ("daily", "benchmark")
DEFAULT_EVAL_MODE = "daily"


class MnStop:
    """Track every simulation tick but check once per completed decision."""

    THRESHOLD = 20.0
    WINDOW = 5
    RECOVERY = 1.0

    def __init__(self, goal, mode=DEFAULT_EVAL_MODE):
        if mode not in EVAL_MODES:
            raise ValueError(f"Unknown evaluation mode: {mode!r}")
        self.goal = tuple(goal)
        self.enabled = mode == "daily"
        self.minimum = self.distance = math.inf
        self.window = deque(maxlen=self.WINDOW)
        self.triggered = False

    def observe(self, position):
        """Include the initial pose and intermediate ticks, even between photos."""
        self.distance = math.dist(position, self.goal)
        if not math.isfinite(self.distance):
            raise ValueError("Invalid distance to goal")
        if self.distance < self.minimum:
            self.minimum = self.distance
            self.window.clear()

    def check(self):
        """Called only if another model request would otherwise be made."""
        if not self.enabled:
            return False
        if self.distance <= self.minimum + self.THRESHOLD:
            self.window.clear()
            return False
        self.window.append(self.distance)
        # Roll the window while the agent is making progress back to the goal.
        self.triggered = (len(self.window) == self.WINDOW
                          and self.window[0] - self.window[-1] <= self.RECOVERY)
        return self.triggered

    def details(self):
        return dict(enabled=self.enabled, triggered=self.triggered,
                    min_distance=self.minimum, threshold_blocks=self.THRESHOLD,
                    window=self.WINDOW, recovery_blocks=self.RECOVERY,
                    distances=list(self.window))

