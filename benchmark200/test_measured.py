"""Faults at the sampling boundary must not turn into a valid recording."""

import hashlib
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark200.verify_measured import confirm_pair, sampler_hash, server_check
from capture.backend import CaptureBackendError


def fixture():
    pose = dict(x=0.5, y=5.0, z=0.5, yaw=90.0, pitch=-3.0)
    state = dict(game_tick=245, pose=pose, dynamic_phases={"d": 0})
    row = dict(
        seq=3,
        tick=245,
        tick_end=245,
        world_time=6245,
        phases={"d": 0},
        client_pose=list(pose.values()),
        server_pose=list(pose.values()),
        hits=0,
        active={"d": 1},
        heights={},
    )
    prev = dict(tick=244, world_time=6244, phases={"d": 131})
    return row, dict(deepcopy(row), seq=4), 3, state, {"d": 132}, prev


def crossing(phase=67):
    road = dict(
        id="d", kind="rising_gate", path_index=4, center=[0, 5, 0], direction=[1, 0], period_ticks=132
    )
    trace = [
        dict(
            tick=i,
            phases={"d": i + phase},
            hits=0,
            active={"d": 1},
            heights={"d": 0},
            client_pose=[-0.7 + i * 0.2, 5, 0.5, -90, 0],
            server_pose=[-0.7 + i * 0.2, 5, 0.5, -90, 0],
        )
        for i in range(13)
    ]
    return {"dynamic_obstacles": [road]}, trace


class Sampling(unittest.TestCase):
    def test_reference_sampler_required(self):
        with self.assertRaises(RuntimeError):
            sampler_hash("relative/path")
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            sample = root / "qa_runtime" / "phase-classes" / "PhaseReader.class"
            with self.assertRaises(RuntimeError):
                sampler_hash(root)
            sample.parent.mkdir(parents=True)
            sample.write_bytes(b"")
            with self.assertRaises(RuntimeError):
                sampler_hash(root)
            sample.write_bytes(b"sample")
            self.assertEqual(sampler_hash(root), {"PhaseReader.class": hashlib.sha256(b"sample").hexdigest()})

    def test_wrap_and_full_turn(self):
        first, second, *rest = fixture()
        for row in (first, second):
            row["client_pose"][3] -= 360
        confirm_pair(first, second, *rest)

    def test_missing_bad_sequence_and_disagreement(self):
        a, b, *tail = fixture()
        for bad in (
            None,
            dict(b, seq=3),
            dict(b, tick=246),
            dict(b, phases={"d": 1}),
            dict(b, phases={"d": False}),
            dict(b, error="busy"),
            dict(b, hits=1),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                confirm_pair(a, bad, *tail)

    def test_clock_pose_and_phase_corruption(self):
        first, _, seq, state, periods, prev = fixture()
        for bad in (
            dict(tick_end=244),
            dict(world_time=6248),
            dict(error="lost"),
            dict(hits=1),
            dict(phases={"d": 132}),
            dict(phases={}),
            dict(client_pose=[0, 5, 0.5, 90, -3]),
            dict(client_pose=[0.5, 5, 0.5, 91, -3]),
            dict(server_pose=[float("nan"), 5, 0.5, 90, -3]),
        ):
            a = dict(first, **bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                confirm_pair(a, dict(a, seq=4), seq, state, periods, prev)

    def test_missing_tick_or_skipped_phase_even_if_the_pair_agrees(self):
        a, b, n, s, p, prev = fixture()
        for bad in (dict(prev, tick=240), dict(prev, phases={"d": 130})):
            with self.assertRaises(ValueError):
                confirm_pair(a, b, n, s, p, bad)
        with self.assertRaises(ValueError):
            confirm_pair(a, b, n, dict(s, dynamic_phases={"d": 1}), p, prev)
        with self.assertRaises(ValueError):
            confirm_pair(a, b, n, dict(s, game_tick=244), p, prev)

    def test_server_requires_passage_and_order(self):
        route, trace = crossing()
        self.assertTrue(server_check(route, trace, None)[0]["passed"])
        for candidate in (trace[:4], [], crossing(20)[1], crossing(105)[1]):
            with self.assertRaises(CaptureBackendError):
                server_check(route, candidate, None)
        for fault in (
            dict(hits=2),
            dict(server_pose=[2, 5, 0.5, 90, 0]),
            dict(server_pose=[0.4, 5, 2, 90, 0]),
            dict(heights={}),
            dict(heights={"d": 1}),
            dict(active={"d": 0}),
            dict(active={"d": True}),
            dict(client_pose=[0.4, 5, 2, 90, 0]),
        ):
            bad = deepcopy(trace)
            bad[6].update(fault)
            with self.assertRaises(CaptureBackendError):
                server_check(route, bad, None)

    def test_missing_counter_rejected_even_for_stable_sample_pairs(self):
        a, b, *tail = fixture()
        for row in (a, b):
            del row["hits"]
        with self.assertRaisesRegex(ValueError, "Missing"):
            confirm_pair(a, b, *tail)
        route, trace = crossing()
        del trace[0]["hits"]
        with self.assertRaisesRegex(CaptureBackendError, "hit count"):
            server_check(route, trace, None)

    def test_client_passage_must_also_be_clear_when_server_is_delayed(self):
        route, trace = crossing()
        for i, row in enumerate(trace):
            row["server_pose"][0] -= 0.35
        server_check(route, trace, None)
        trace[3]["heights"]["d"] = 2
        with self.assertRaisesRegex(CaptureBackendError, "barrier height"):
            server_check(route, trace, None)

    def test_roundtrip_both_sides(self):
        route, samples = crossing()
        route["turnaround_index"] = 6
        route["dynamic_obstacles"].append(
            dict(route["dynamic_obstacles"][0], path_index=8, direction=[-1, 0])
        )
        rows = samples + samples[::-1]
        self.assertEqual([p["phase"] for p in server_check(route, rows, 12)], ["outbound", "return"])
        for t in (None, 25):
            with self.assertRaises(CaptureBackendError):
                server_check(route, rows, t)
