"""Locations of map resources and generated data."""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "templates"
DATASET_ROOT = PROJECT_ROOT.parent.parent / "dataset"
