"""Frame ranges, expert evidence and review flags are independent of the text."""
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
import json

from .landmarks import measure_recording, quality, RecordingAudit


class RecordingAuditTests(TestCase):
    def test_legacy_pair_check_compares_both_features_without_altering_the_report(self):
        from instruction.paired import PAIRED_TEMPLATES
        template = sorted(PAIRED_TEMPLATES)[0]
        original = dict(role="decision", event_id="e1", building_id="pair",
                        sustained=True, visible_frame_spans=[[2, 9]], visible_before_decision=True)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "manifest.json").write_text(json.dumps(dict(buildings=[
                dict(template_id=template, instance_id="pair")])))
            planning = dict(mode="voxel", vertical_fov=100)
            sample = dict(index=dict(episode_id="one"), world_dir=root,
                          capture=dict(config=dict(render_width=854, render_height=480),
                                       backend=dict(fov=100), reference_version=2),
                          instruction=dict(landmark_planning=planning),
                          alignment=dict(landmark_visibility=[original]))
            report = dict(num_frames=11, num_actions=10, landmark_quality=quality([original]))
            audit = RecordingAudit()
            with patch("dataset_tools.landmarks.measure_recording",
                       return_value=[dict(original, sustained=False)]) as recheck:
                audit.add(sample, report)
                updated = recheck.call_args.args[0]["instruction"]["landmark_planning"]
                self.assertEqual(updated["feature_version"], 2)
                self.assertNotIn("feature_version", planning)
                self.assertEqual(report["landmark_quality"]["sustained"], 1)
                self.assertEqual(audit.summary()["review"][0]["flags"], ["paired_feature_not_sustained"])
                self.assertEqual(audit.summary()["legacy_pair_rechecks"][0]["review_event_ids"], ["e1"])
                audit.add(dict(sample, instruction=dict(landmark_planning=updated, duplicate_of=0)), report)
                recheck.assert_called_once()
                self.assertEqual(audit.summary()["review"][-1]["flags"], ["duplicate_wording"])

    def test_unassessed_and_older_ordinals_are_explicit_and_do_not_count_as_success(self):
        audit = RecordingAudit()
        sample = dict(capture=dict(config=dict(render_width=854, render_height=480)),
                      instruction={}, index=dict(episode_id="old"))
        report = dict(num_frames=101, num_actions=100)
        audit.add(sample, report)
        sample["instruction"]["landmark_planning"] = dict(mode="voxel", vertical_fov=100)
        sample["capture"]["backend"] = dict(fov=70)
        sample["alignment"] = dict(events=[dict(metadata=dict(building_ordinal=3))])
        sample["index"] = dict(episode_id="partial")
        report["landmark_quality"] = dict(mentions=2, sustained=1, review_event_ids=["e3"])
        audit.add(sample, report)
        result = audit.summary()
        self.assertEqual(result["cameras"][0]["assessed"], 0)
        self.assertEqual(result["cameras"][1]["assessed"], 1)
        first, second = result["review"]
        self.assertEqual(first["flags"], ["no_voxel_review", "unknown_recorded_fov"])
        self.assertEqual(second["flags"], ["brief_or_missing_view", "legacy_ordinal_not_measured",
                                           "fov_mismatch"])
        self.assertEqual(second["events"], ["e3"])

    def test_totals_by_camera_include_all_recordings_not_just_distinct_routes(self):
        audit = RecordingAudit()
        sample = dict(capture=dict(config=dict(render_width=854, render_height=480),
                                   reference_version=2, backend=dict(fov=100)),
                      instruction=dict(landmark_planning=dict(mode="voxel", vertical_fov=100)))
        for _ in range(2):
            audit.add(sample, dict(num_frames=81, num_actions=80, landmark_quality=dict(
                mentions=3, sustained=3, decisions=1, visible_before_decision=1, counted_buildings=3,
                counted_visible=3, counted_sustained=3, review_event_ids=[])))
        camera, = audit.summary()["cameras"]
        self.assertEqual((camera["episodes"], camera["assessed"], camera["flagged"]), (2, 2, 0))
        self.assertEqual((camera["actions"], camera["frames"]), (160, 162))
        self.assertEqual((camera["mentions"], camera["counted_sustained"]), (6, 6))
        self.assertFalse(audit.summary()["review"])
        sample["instruction"]["landmark_planning"]["feature_version"] = 2
        audit.add(sample, dict(num_frames=81, num_actions=80, landmark_quality=dict(review_event_ids=[])))
        self.assertEqual([c["landmark_feature_version"] for c in audit.summary()["cameras"]], [1, 2])


class CameraExposureTests(TestCase):
    def test_ignore_unplanned_legacy_capture(self):
        self.assertIsNone(measure_recording({"instruction": {}}))

    def test_counted_instances_have_separate_approach_windows(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "manifest.json").write_text("{}")
            poses = [dict(x=i, y=2, z=0, yaw=0, pitch=0) for i in range(19)]
            (folder / "states.jsonl").write_text("".join(json.dumps({"pose": p}) + "\n" for p in poses))
            points = [dict(arrival_frame=i, departure_frame=i) for i in range(19)]
            points[2]["departure_frame"] = 3
            meta = dict(count_from_index=2, building_ordinal=4, counted_building_ids=list("abcd"),
                        counted_building_indices=[5, 9, 13, 17])
            events = [dict(event_id="turn", type="JUNCTION", slots=dict(direction="left"), route_index=2),
                      dict(event_id="count", type="PASS_BUILDING", route_index=17, metadata=meta)]
            mention = dict(event_id="count", building_id="d", role="decision")
            sample = dict(world_dir=folder, capture_dir=folder,
                          capture=dict(config=dict(render_width=640, render_height=360), backend=dict(fov=100)),
                          instruction=dict(landmark_planning=dict(mode="voxel", vertical_fov=100),
                                           sentences=[dict(sentence_id="s", landmark_mentions=[mention])]),
                          route=dict(path_world=[[i, 2, 0] for i in range(19)]),
                          alignment=dict(events=events, route_points=points))
            with patch("instruction.visibility.VisibilityIndex") as factory:
                index = factory.return_value
                index.min_ratio, index.min_distance, index.lookahead = 0.25, 3, 6

                def project(key, point, yaw, pitch, *, rays=None):
                    # Frames before departure or after arrival must not count.
                    visible = {"a": point[0] <= 2 or point[0] >= 5, "b": point[0] == 8,
                               "c": True, "d": True}
                    if rays is not None and (key != "b" or visible[key]):
                        rays["clear" if visible[key] else "blocked"] = 1
                    return (1, [0, 0, 10, 10]) if visible[key] else (0, None)

                index.measure.side_effect = project
                row, = measure_recording(sample)
                members = row["counted_buildings"]
                self.assertEqual([b["checked_frame_span"] for b in members],
                                 [[3, 5], [3, 9], [7, 13], [11, 17]])
                self.assertEqual([b["visible_frames"] for b in members], [0, 1, 6, 6])
                self.assertEqual([b["longest_distance"] for b in members], [0, 0, 5, 5])
                self.assertEqual(members[0]["occlusion"]["frames_all_rays_blocked"], 2)
                self.assertEqual(members[1]["occlusion"]["frames_in_view"], 1)
                self.assertEqual(row["visible_frame_spans"], members[-1]["visible_frame_spans"])
                self.assertTrue(row["visible_before_decision"])
                report = quality([row])
                self.assertEqual(report["mentions"], 1)
                self.assertEqual(report["counted_buildings"], 4)
                self.assertEqual(report["counted_visible"], 3)
                self.assertEqual(report["counted_sustained"], 2)
                self.assertEqual(report["review_event_ids"], ["count"])
                self.assertEqual([(r["rank"], r["reason"]) for r in report["ordinal_review"]],
                                 [(1, "no_visible_frames"), (2, "brief_view")])
                old, = measure_recording(sample, include_ordinals=False)
                self.assertNotIn("counted_buildings", old)
                self.assertEqual(quality([old])["review_event_ids"], [])
                meta["counted_building_indices"].pop()
                with self.assertRaisesRegex(ValueError, "ordinal target"):
                    measure_recording(sample)

    def test_turn_cutoff_gaps_and_camera_parameters(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "manifest.json").write_text("{}")
            poses = [dict(x=i, y=2, z=0, yaw=90, pitch=7) for i in range(10)]
            (folder / "states.jsonl").write_text("".join(json.dumps({"pose": p}) + "\n" for p in poses))
            mention = dict(event_id="e", building_id="tower", role="decision")
            sample = dict(world_dir=folder, capture_dir=folder,
                          capture=dict(config=dict(render_width=512, render_height=288), backend=dict(fov=80)),
                          instruction=dict(landmark_planning=dict(mode="voxel", vertical_fov=70),
                                           sentences=[dict(sentence_id="s", landmark_mentions=[mention])]),
                          route=dict(path_world=[[i, 2, 0] for i in range(10)]),
                          alignment=dict(events=[dict(event_id="e", type="PASS_BUILDING", route_index=8)],
                                         route_points=[dict(arrival_frame=i) for i in range(10)]))
            with patch("instruction.visibility.VisibilityIndex") as factory:
                camera = factory.return_value
                camera.min_ratio, camera.min_distance, camera.lookahead = 0.25, 3, 6

                def project(key, point, yaw, pitch):
                    self.assertEqual((key, yaw, pitch), ("tower", 90, 7))
                    return (0.9, [20, 20, 40, 60]) if point[0] != 5 else (0, None)

                camera.measure.side_effect = project
                rows = measure_recording(sample)
                self.assertEqual(factory.call_args.kwargs, dict(width=512, height=288, vertical_fov=80))
                self.assertEqual(rows[0]["visible_frame_spans"], [[2, 5], [6, 8]])
                self.assertEqual(rows[0]["longest_distance"], 2)
                self.assertEqual(quality(rows)["review_event_ids"], ["e"])
                camera.measure.side_effect = lambda key, p, yaw, pitch: (1 if p[0] >= 8 else 0, None)
                row, = measure_recording(sample)
                self.assertFalse(row["visible_before_decision"])
                self.assertIsNone(row["best_frame"])
                camera.measure.side_effect = None
                camera.measure.return_value = (0.85, [0, 30, 100, 110])
                row, = measure_recording(sample)
                self.assertTrue(row["sustained"])
                self.assertEqual(row["best_frame"]["frame_id"], 2)
                self.assertEqual(quality([row])["review_event_ids"], [])
