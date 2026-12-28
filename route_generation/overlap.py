"""Shared road usage. Opposite travel directions still expose the same street."""
from collections import Counter
from itertools import pairwise


def road_edges(points):
    """Count undirected grid steps with multiplicity, including diagonal steps."""
    return Counter((a, b) if a <= b else (b, a) for a, b in pairwise(map(tuple, points)))


def coverage(a, b):
    """Fraction of the shorter walk covered by both edge multisets."""
    return sum((a & b).values()) / min(a.total(), b.total()) if a and b else 0.0
