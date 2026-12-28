"""Defaults shared by live API rendering and distance-based early stopping."""

FRAME_SIZES = {
    "360p": (640, 360),
    "480p": (854, 480),
    "720p": (1280, 720),
    "1080p": (1920, 1080),
}
DEFAULT_RESOLUTION = "480p"
FRAME_SIZE = FRAME_SIZES[DEFAULT_RESOLUTION]  # Backward-compatible default (width, height).
MN_WINDOW = 3  # completed decisions
