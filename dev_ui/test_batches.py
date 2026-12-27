import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .batches import batch, find_batch, list_batches, verify_args


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf8")
    return path


def link_folder(target, alias):
    if os.name == "nt":
        # Directory junctions work even without the Create Symbolic Links privilege.
        import _winapi
        _winapi.CreateJunction(str(target), str(alias))
    else:
        alias.symlink_to(target, target_is_directory=True)


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "staging"
        self.world = self.root / "ui/run_000001/map_42"
        self.folder = self.world / "routes/batch_000001"
        self.prompt = self.folder / "instructions/instructions.json"
        self.route = dict(route_id="route_1", world_id="map_42", num_steps=2,
                          path_world=[[0, 5, 0], [1, 5, 0], [2, 5, 0]],
                          anchor_ids=["a", "b"], edge_distances=[2])
        self.record = dict(route_id="route_1", world_id="map_42", events=[],
                           instructions=[dict(variant_id=0, text="Go forward.")])
        write(self.world / "manifest.json", {"buildings": []})
        write(self.folder / "routes.json", {"routes": [self.route]})
        (self.folder / ".complete").touch()
        write(self.prompt, {"routes": [self.record]})

    def test_do_not_mix_same_numbered_routes(self):
        newer = self.world / "routes/batch_000002"
        write(newer / "routes.json", [self.route])
        (newer / ".complete").touch()
        failed = self.world / "routes/batch_000003"
        write(failed / "generation_report.json", {"failure_reasons": {"too_short": 3}})
        items = {row["batch"]: row for row in list_batches(self.root)}
        self.assertEqual(items["batch_000001"]["status"], "ready")
        self.assertEqual(items["batch_000002"]["status"], "routes")
        self.assertEqual(items["batch_000003"]["status"], "incomplete")
        routes = batch(self.root, items["batch_000002"]["id"])
        self.assertEqual(routes["instructions"], [])
        failure = batch(self.root, items["batch_000003"]["id"])
        self.assertEqual(self.root / failure["id"], failed / "generation_report.json")
        self.assertEqual(failure["routes"], [])
        self.assertEqual(failure["report"]["failure_reasons"]["too_short"], 3)
        for item in (routes, failure):
            with self.assertRaises(ValueError):
                verify_args(self.root, item["id"])
        key = find_batch(self.root, self.prompt)
        args = verify_args(self.root, key)
        self.assertIn(str(self.folder / "routes.json"), args)
        self.assertIn(str(self.prompt.parent), args)
        self.assertNotIn("--return-to-start", args)

    def test_versioned_round_trip_expands_only_in_memory(self):
        path = self.folder / "instruction_versions/version_000001/return_to_start.json"
        record = dict(self.record, task="return_to_start", turnaround_index=2,
                      turnaround_anchor_id="b", start_anchor_id="a", goal_anchor_id="a",
                      num_steps=4, events=[dict(type="RETURN_TO_START", path_span=[2, 4])])
        write(path, {"routes": [record]})
        key = find_batch(self.root, path)
        detail = batch(self.root, key)
        self.assertEqual(detail["version"], "version_000001")
        self.assertTrue(detail["return_to_start"])
        route = detail["routes"][0]
        self.assertEqual(route["turnaround_index"], 2)
        self.assertEqual([p[0] for p in route["path_world"]], [0, 1, 2, 1, 0])
        self.assertEqual(batch(self.root, find_batch(self.root, self.prompt))["routes"], [self.route])
        args = verify_args(self.root, key)
        for arg in ("--return-to-start", "--verify-only", "--json-stdout", str(path.parent)):
            self.assertIn(arg, args)

    def test_map_as_root_and_legacy_output(self):
        write(self.world / "routes/routes.json", self.route)
        legacy = write(self.world / "instructions/instructions.json", {"routes": [self.record]})
        detail = batch(self.world, find_batch(self.world, legacy))
        self.assertEqual(detail["batch"], "legacy")
        self.assertEqual(detail["routes"], [self.route])
        self.assertEqual(detail["instructions"], [self.record])
        self.assertEqual(len(list_batches(self.world)), 2)

    def test_reject_mismatched_records_and_unsafe_ids(self):
        for changes in (dict(world_id="other"), dict(route_id="other")):
            write(self.prompt, {"routes": [dict(self.record, **changes)]})
            with self.assertRaises(ValueError):
                batch(self.root, find_batch(self.root, self.prompt))
        for key in ("../instructions.json", str(self.prompt), "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                batch(self.root, key)
        with self.assertRaises(ValueError):
            find_batch(self.root, self.root.parent / "instructions.json")

    def test_nested_map_is_discoverable_when_root_has_a_manifest(self):
        write(self.root / "manifest.json", {})
        self.assertEqual(len(list_batches(self.root)), 1)

    def test_skip_links_to_other_worlds_and_batches(self):
        outside = self.root.parent / "outside"
        write(outside / "manifest.json", {})
        write(outside / "routes/routes.json", [self.route])
        link_folder(outside, self.root / "alias")
        newer = self.world / "routes/batch_000002"
        write(newer / "routes.json", [self.route])
        (newer / ".complete").touch()
        link_folder(self.prompt.parent, newer / "instructions")
        records = list_batches(self.root)
        self.assertEqual([r["status"] for r in records], ["routes", "ready"])
        with self.assertRaises(ValueError):
            find_batch(self.root, newer / "instructions/instructions.json")

    def test_skip_file_links_at_read_or_verification(self):
        self.assertEqual(len(list_batches(self.root)), 1)
        key = find_batch(self.root, self.prompt)
        with patch.object(Path, "is_symlink", lambda p: p.name == "voxels.npz"):
            with self.assertRaises(ValueError):
                verify_args(self.root, key)
        with patch.object(Path, "is_symlink", lambda p: p == self.prompt):
            with self.assertRaises(ValueError):
                batch(self.root, key)
