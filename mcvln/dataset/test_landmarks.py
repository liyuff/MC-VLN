"""Frame ranges, expert evidence and review flags are independent of the text."""
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
import json

from .landmarks import measure_recording, quality


class CameraExposureTests(TestCase):
    def test_ignore_unplanned_legacy_capture(self):
        self.assertIsNone(measure_recording({"instruction": {}}))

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
            with patch("mcvln.instruction.visibility.VisibilityIndex") as factory:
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
