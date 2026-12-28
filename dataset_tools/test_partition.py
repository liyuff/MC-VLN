"""Partition tests cover physical layout identity and single/return path leakage."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .partition import layout_key, plan, _components, _install, outbound_edges
from .validation import _verify_splits
from route_generation.overlap import road_edges


def layout():
    return dict(seed=123, buildings=[{"footprint_xz": {"min": [2, 1], "max": [5, 4]}}],
                road_network={"segments": [
                    {"segment_id": "A", "width": 3, "centerline": [[0, 5, 0], [8, 5, 0]]},
                    {"segment_id": "B", "width": 3, "centerline": [[8, 5, 0], [8, 5, 8]]}]})


def line(start, stop, z=0):
    return [[x, 5, z] for x in range(start, stop + 1)]


class PartitionTests(unittest.TestCase):
    def test_same_geometry_ignores_renumbering_road_direction_and_dynamic_state(self):
        a = layout()
        b = deepcopy(a)
        b["seed"] += 1
        b["dynamic_obstacles"] = [{"kind": "minecart"}]
        segments = b["road_network"]["segments"]
        segments[0].update(segment_id="alias")
        segments[0]["centerline"].reverse()
        segments.reverse()
        self.assertEqual(layout_key(a, "a"), layout_key(b, "b"))
        keyed = dict(b, buildings={"entry": b["buildings"][0]},
                     road_network=dict(segments={s["segment_id"]: s for s in segments}))
        self.assertEqual(layout_key(a, "a"), layout_key(keyed, "alias"))
        b["buildings"][0]["footprint_xz"]["max"][0] += 1
        self.assertNotEqual(layout_key(a, "a"), layout_key(b, "b"))

    def test_return_path_covers_only_outward_edges_and_clusters_are_transitive(self):
        path = line(0, 10)
        trip = path + path[-2::-1]
        edges = outbound_edges(dict(task="return_to_start", turnaround_index=10, path_world=trip))
        self.assertEqual(edges, road_edges([p[::2] for p in path]))
        def one_way(points):
            return outbound_edges(dict(num_steps=len(points)-1, path_world=points))
        self.assertEqual(edges, one_way([[x, 12, z] for x, _, z in path]))
        paths = {"a": edges, "b": one_way(line(2, 12)[::-1]),
                 "c": one_way(line(4, 14)), "d": one_way(line(0, 10, 1))}
        self.assertEqual(_components(paths, .8), [{"a", "b", "c"}, {"d"}])

    def test_repeated_captures_and_reverse_variants_stay_together(self):
        rows = [dict(route_id=rid, world_id="w", episode_id=str(i)) for i, rid in enumerate("aabcd")]
        paths = {rid: road_edges(path) for rid, path in zip(
            "abcd", [line(0, 10), line(0, 10)[::-1], line(1, 8), line(0, 10, 2)])}
        kwargs = dict(seed=42, val_unseen_worlds=0, test_worlds=0)
        groups, missing = plan(rows, {"w": "layout"}, paths.get, **kwargs)
        self.assertFalse(missing)
        self.assertEqual(groups["val_seen"], ["4"])
        self.assertEqual(groups["train"], list("0123"))
        for invalid in (0, -0.5, 1.01, float("nan")):
            with self.assertRaisesRegex(ValueError, "overlap"):
                plan(rows, {"w": "layout"}, paths.get, overlap=invalid, **kwargs)

    def test_only_one_layout_per_holdout_and_sampling_is_order_independent(self):
        rows = [dict(route_id=wid, world_id=wid, episode_id=wid) for wid in "abcd"]
        layouts = dict(a="A", b="A", c="B", d="C")
        def split(data, count):
            return plan(data, layouts, lambda _: road_edges(line(0, 10)), seed=0,
                        val_unseen_worlds=1, test_worlds=count)
        forward, missing = split(rows, 1)
        backwards, _ = split(rows[::-1], 1)
        self.assertEqual(len(missing), 1)
        self.assertEqual(forward["val_seen"], [])
        for split_name, group in forward.items():
            self.assertEqual(set(group), set(backwards[split_name]))
            self.assertEqual("a" in group, "b" in group)
        with self.assertRaisesRegex(ValueError, "training layout"):
            split(rows, 2)

    def test_verify_guards_against_layout_aliases_and_optional_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            samples = {key: dict(route_id=key, world_id=key) for key in ("x", "y")}
            for key in samples:
                w = root / "worlds" / key
                w.mkdir(parents=True)
                (w / "manifest.json").write_text(json.dumps(layout()), encoding="utf8")
                r = root / "routes" / key
                r.mkdir(parents=True)
                path = line(0, 10) if key == "x" else line(2, 15)[::-1]
                (r / "route.json").write_text(json.dumps(dict(path_world=path, num_steps=len(path)-1)))
            groups = dict(train=["x"], val_seen=[], val_unseen=[], test=["y"])
            with self.assertRaisesRegex(ValueError, "layout leakage"):
                _verify_splits(root, samples, dict(x="a", y="b"), groups=groups)
            groups["val_seen"] = groups.pop("test")
            groups["test"] = []
            samples["y"]["world_id"] = "x"
            _verify_splits(root, samples, dict(x="a", y="b"), groups=groups)
            with self.assertRaisesRegex(ValueError, "overlap"):
                _verify_splits(root, samples, dict(x="a", y="b"), groups=groups, overlap=.8)

    def test_split_publish_failure_restores_previous_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "dataset"
            splits = dest / "splits"
            splits.mkdir(parents=True)
            proposed = dict(train=["x"], val_seen=[], val_unseen=[], test=[])
            for name in proposed:
                (splits / (name + ".json")).write_text("[]")
            rename = Path.rename

            def fail_new(path, target):
                if path.parent.name.startswith(".split-plan-"):
                    raise PermissionError("failed to publish")
                return rename(path, target)

            with patch.object(Path, "rename", fail_new), self.assertRaises(PermissionError):
                _install(dest, proposed)
            self.assertEqual(len(list(splits.iterdir())), 4)
            self.assertEqual((splits / "train.json").read_text(), "[]")
