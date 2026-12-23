"""Resolve the data directory at the repository root."""

from pathlib import Path

DEFAULT_DATASET = Path(__file__).resolve().parents[1] / "dataset"


def dataset_path(path=None):
    return DEFAULT_DATASET if path is None else Path(path).expanduser().resolve()
