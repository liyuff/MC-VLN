"""Exercise the decision protocol without Minecraft or a network."""
import base64
import contextlib
import io
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from . import __main__ as cli, server
from capture import Observation, Pose


class Simulator:
    closed = False
    size = (854, 480)

    def reset_route(self, route, *, initial_yaw, initial_pitch):
        self.yaw, self.pitch = initial_yaw, initial_pitch
        self.x, self.y, self.z = route["path_world"][0]
        self.steps = 0
        return self.observe(None)

    def observe(self, action):
        image = Image.new("RGB", self.size, (50 * self.steps % 255, 0, 0))
        pose = Pose(self.x, self.y, self.z, self.yaw, self.pitch)
        return Observation(image, pose, self.steps, executed_action=action)

    def step(self, action):
        self.steps += 1
        self.yaw += action["camera"][1]
        self.x -= math.sin(math.radians(self.yaw)) * action["forward"]
        self.z += math.cos(math.radians(self.yaw)) * action["forward"]
        return self.observe(action)

    def close(self):
        self.closed = True


class RecordedMotion(Simulator):
    """Play a known per-tick motion while reporting controls applied by the backend."""

    def __init__(self, positions, *, ignore_jump=False):
        self.positions = iter(positions)
        self.ignore_jump = ignore_jump

    def step(self, action):
        self.steps += 1
        self.x, self.y, self.z = next(self.positions)
        if self.ignore_jump:
            action = dict(action, jump=0)
        return self.observe(action)


class ServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "results"
        self.flags = ["--out", str(self.out), "--episode", "episode_000001", "--model", "test"]
        self.sim = Simulator()
        self.route = dict(path_world=[[0, 5, 0], [0, 5, 1], [0, 5, 2]])
        self.sample = dict(world_dir=self.root, capture_dir=self.root, route=self.route,
                           instruction={"text": "Go forward and stop."},
                           capture={"config": {"warmup_steps": 230, "seed": 44, "backend_factory": "bad"}})
        self.wire = io.BytesIO()

    def exercise(self, moves, *flags, limit=None):
        args = server.parse_args(self.flags + ["--max-calls", str(limit or len(moves)), *flags])
        replies = io.BytesIO()
        for step, (action, ticks) in enumerate(moves, 1):
            reply = dict(id=f"{step:032x}", step=step, model=args.model, action=action,
                         ticks=ticks, mock=args.mock, elapsed_ms=10, usage={"prompt_tokens": 2})
            replies.write(server.line(reply).encode())
        replies.seek(0)
        with patch.object(server, "load_sample", return_value=self.sample), \
                patch.object(server, "create_backend", return_value=self.sim) as factory, \
                patch.object(server.secrets, "token_hex", side_effect=[f"{i+1:032x}" for i in range(len(moves))]):
            server.run(args, replies, self.wire)
        if args.replay:
            factory.assert_not_called()
        else:
            self.assertTrue(self.sim.closed)
            config = factory.call_args.args[0]
            self.assertEqual((config.seed, config.warmup_steps, config.backend_factory), (44, 230, None))
            self.assertEqual(config.world_dir, self.root.resolve() / "save")
        *requests, result = self.wire.getvalue().splitlines()
        self.assertTrue(result.startswith(b"MCVLN_RESULT "))
        self.requests = [json.loads(line.removeprefix(b"MCVLN ")) for line in requests]
        summary = json.loads(result.split(b" ", 1)[1])
        self.assertEqual(summary, json.loads((self.out / "summary.json").read_text()))
        self.assertEqual(summary["sr_version"], 2)
        return summary

    def test_live_api_default_size_independent_of_recording(self):
        self.sample["capture"]["config"].update(render_width=1920, render_height=1080, fov=85)
        with contextlib.ExitStack() as stack, patch.object(server, "create_backend", return_value=self.sim) as factory:
            server.initial_observation(self.sample, False, stack)
            config = factory.call_args.args[0]
            self.assertEqual((config.render_width, config.render_height, config.fov), (854, 480, 85))

    def test_resolution_presets_reach_renderer_and_jpeg(self):
        self.sample["capture"]["config"].update(render_width=320, render_height=180, fov=85)
        for mode, expected in [("360p", (640, 360)), ("480p", (854, 480)),
                               ("720p", (1280, 720)), ("1080p", (1920, 1080))]:
            with self.subTest(mode=mode):
                self.sim = Simulator()
                self.sim.size = expected
                args = server.parse_args(self.flags + ["--resolution", mode, "--mock"], direct=True)
                args.out = self.root / mode
                sent = []
                def exchange(req):
                    sent.append(req)
                    return cli.mock_exchange(req)
                with patch.object(server, "load_sample", return_value=self.sample), \
                        patch.object(server, "create_backend", return_value=self.sim) as factory:
                    result = server.evaluate(args, exchange)
                cfg = factory.call_args.args[0]
                self.assertEqual((cfg.render_width, cfg.render_height, cfg.fov), (*expected, 85))
                self.assertEqual((result["resolution"], result["frame_size"]), (mode, list(expected)))
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0]["instruction"], self.sample["instruction"]["text"])
                self.assertNotIn("resolution", sent[0])
                with Image.open(io.BytesIO(base64.b64decode(sent[0]["jpeg"]))) as im:
                    self.assertEqual(im.size, expected)
                with Image.open(args.out / "final.jpg") as im:
                    self.assertEqual(im.size, expected)

    def test_resolution_flags_and_replay(self):
        for direct in (True, False):
            self.assertEqual(server.parse_args(self.flags, direct=direct).resolution, "480p")
            self.assertEqual(server.parse_args(self.flags + ["--resolution", "720p"], direct=direct).resolution, "720p")
            for flags in (["--resolution", "4k"], ["--replay", "--mock", "--resolution", "720p"]):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    server.parse_args(self.flags + flags, direct=direct)

    def test_wrong_frame_size_fails_before_model_call(self):
        args = server.parse_args(self.flags + ["--resolution", "720p"])
        with patch.object(server, "load_sample", return_value=self.sample), \
                patch.object(server, "create_backend", return_value=self.sim), \
                self.assertRaisesRegex(ValueError, "Unexpected frame size"):
            server.evaluate(args, lambda req: self.fail("wrong frame sent"))
        self.assertTrue(self.sim.closed)
        self.assertEqual(json.loads((args.out / "summary.json").read_text())["resolution"], "720p")

    def test_rollout(self):
        result = self.exercise([("left", 9), ("right", 9), ("forward", 2), ("stop", 0)])
        self.assertTrue(result["success"])
        self.assertEqual(result["usage"], {"prompt_tokens": 8, "completion_tokens": 0})
        self.assertEqual(result["sim_steps"], 20)
        trace = [json.loads(s) for s in (self.out / "trajectory.jsonl").read_text().splitlines()]
        self.assertEqual(len(trace), 21)
        self.assertEqual((trace[9]["pose"]["yaw"], trace[18]["pose"]["yaw"]), (-90, 0))
        self.assertEqual(set(self.requests[0]), {"id", "step", "model", "instruction", "jpeg", "history"})
        self.assertEqual(self.requests[0]["history"], [])
        self.assertEqual(self.requests[1]["history"], [{"action": "left", "ticks": 9}])
        self.assertEqual(base64.b64decode(self.requests[-1]["jpeg"]), (self.out / "final.jpg").read_bytes())
        self.assertNotEqual(self.requests[0]["jpeg"], self.requests[-1]["jpeg"])
        self.assertNotIn("obstacle_passages", result)

    def test_interact_once_and_cross_instead_of_walking_past(self):
        from .client import _body
        from . import validate_action
        for ticks in (0,2,True):
            with self.assertRaises(ValueError):
                validate_action("interact",ticks)
        self.route.update(path_world=[[0,5,0],[0,5,2],[0,5,5]], interactions=[
            dict(interaction_id="gate", center=[0,5,2], direction=[0,1], path_index=1, kind="wooden_door")])
        self.sim = RecordedMotion([(.5,5,i/5) for i in range(26)])
        result = self.exercise([("interact",1),("forward",25),("stop",0)])
        self.assertTrue(result["success"])
        self.assertEqual(result["interaction_passages"][0]["use_frame"],0)
        trace = [json.loads(s) for s in (self.out / "trajectory.jsonl").read_text().splitlines()]
        self.assertEqual([r["use"] for r in trace[1:]],[1]+[0]*25)
        self.assertTrue(all("interactions" not in r for r in self.requests))
        for request in self.requests:
            self.assertEqual(request["interaction_mode"], "on")
            payload = json.loads(_body(request))
            self.assertIn("interact uses", payload["messages"][0]["content"])
            self.assertNotIn("wooden_door", str(payload))

    def test_disabled_interactions_preserve_ordinary_navigation(self):
        from .client import _body, PROMPT
        with self.assertRaisesRegex(ValueError,"Interaction mode is disabled"):
            self.exercise([("interact",1)])
        request = json.loads(self.wire.getvalue().splitlines()[0].removeprefix(b"MCVLN "))
        self.assertNotIn("interaction_mode", request)
        prompt = json.loads(_body(request))["messages"][0]["content"]
        self.assertEqual(prompt, PROMPT)
        self.assertNotIn("interact", prompt)
        self.assertNotIn("use", json.loads((self.out / "trajectory.jsonl").read_text()))

    def test_gate_required_even_when_stop_is_within_radius(self):
        self.route["interactions"] = [
            dict(interaction_id="gate", center=[0,5,1], direction=[0,1], path_index=1, kind="button")]
        result = self.exercise([("interact",1),("stop",0)])
        self.assertFalse(result["success"])
        self.assertFalse(result["interaction_passages"][0]["passed"])

    def test_diagonal_ticks(self):
        from .client import _body
        self.route["diagonal_segments"] = 1
        result = self.exercise([("left", 3), ("right", 6), ("stop", 0)], "--mock")
        self.assertEqual(result["turn_degrees"], 15)
        self.assertTrue(all(r.get("turn_degrees") == 15 for r in self.requests))
        self.assertIn(b"3 ticks for a slight 45-degree turn", _body(self.requests[0]))
        trace = [json.loads(s) for s in (self.out / "trajectory.jsonl").read_text().splitlines()]
        self.assertEqual((trace[3]["pose"]["yaw"], trace[9]["pose"]["yaw"]), (-45, 45))

    def obstacle_route(self, kind, *, hinted=False, returning=False):
        path = [[0, 5, z] for z in range(6)]
        ob = dict(obstacle_id="obs_012", kind=kind, center=[0, 5, 2], direction=[0, 1],
                  path_index=2, side="left", reference_side="left")
        self.route.update(path_world=path, obstacles=[ob])
        self.sample["instruction"]["obstacle_hint"] = hinted
        if returning:
            self.route.update(task="return_to_start", turnaround_index=5)
            path.extend(path[-2::-1])
            self.route["obstacles"].append(dict(ob, path_index=8, direction=[0, -1],
                                                side="right", reference_side="right"))

    @staticmethod
    def jump_motion():
        return [(0, 5 + max(0, min(1, (i-3)/3, (18-i)/3)), i/4) for i in range(1, 21)]

    def test_jump_scored_from_executed_ticks(self):
        self.obstacle_route("jump")
        self.sim = RecordedMotion(self.jump_motion())
        result = self.exercise([("jump_forward", 20), ("stop", 0)])
        self.assertTrue(result["success"])
        self.assertTrue(result["obstacle_passages"][0]["passed"])
        trace = [json.loads(row) for row in (self.out / "trajectory.jsonl").read_text().splitlines()]
        self.assertEqual([row["jump"] for row in trace], [None, 1] + [0]*19)
        self.assertEqual([row["forward"] for row in trace], [None] + [1]*20)
        self.assertEqual(self.requests[-1]["history"], [dict(action="jump_forward", ticks=20)])
        for request in self.requests:
            self.assertEqual(set(request), {"id", "step", "model", "instruction", "jpeg", "history"})
            self.assertEqual(request["instruction"], self.sample["instruction"]["text"])

    def test_ignored_jump_is_diagnostic_when_stopped_at_goal(self):
        self.obstacle_route("jump")
        self.sim = RecordedMotion(self.jump_motion(), ignore_jump=True)
        result = self.exercise([("jump_forward", 20), ("stop", 0)])
        self.assertEqual(result["final_distance"], 0)
        self.assertFalse(result["obstacle_passages"][0]["passed"])
        self.assertTrue(result["success"])

    def test_missed_jump_at_inclusive_radius_and_just_outside(self):
        self.obstacle_route("jump", hinted=True)
        for x, expected in ((1.5, True), (1.501, False)):
            with self.subTest(x=x):
                self.out = self.root / f"radius_{x}"
                self.flags[1] = str(self.out)
                self.wire = io.BytesIO()
                self.sim = RecordedMotion([(x, 7, 5)])
                result = self.exercise([("forward", 1), ("stop", 0)])
                self.assertEqual(result["final_distance"], math.hypot(x, 2))
                self.assertFalse(result["obstacle_passages"][0]["passed"])
                self.assertIs(result["success"], expected)

    def test_jump_and_goal_without_stop_still_fail(self):
        self.obstacle_route("jump")
        self.sim = RecordedMotion(self.jump_motion())
        result = self.exercise([("jump_forward", 19), ("forward", 1)])
        self.assertEqual((result["ending"], result["final_distance"]), ("budget", 0))
        self.assertTrue(result["obstacle_passages"][0]["passed"])
        self.assertIs(result["success"], False)

    def test_detour_to_goal_affects_rar_but_not_success(self):
        self.obstacle_route("jump")
        self.route.update(road_segment_ids=["road"], edge_distances=[5])
        segment = dict(segment_id="road", bbox_xz={"min": [-1, 0], "max": [1, 5]})
        (self.root / "manifest.json").write_text(json.dumps(dict(road_network=dict(segments=[segment]))))
        self.sim = RecordedMotion([(3, 5, 0), (3, 5, 5), (0, 5, 5)])
        result = self.exercise([("forward", 3), ("stop", 0)])
        self.assertEqual(result["rar"]["outbound"], dict(rar=4/11, inside=4., total=11.))
        self.assertFalse(result["obstacle_passages"][0]["passed"])
        self.assertTrue(result["success"])

    @staticmethod
    def bypass_motion(x):
        return [(x * min(1, i/5, (20-i)/5), 5, i/4) for i in range(21)]

    def test_hinted_wrong_side_is_diagnostic(self):
        self.obstacle_route("bypass", hinted=True)
        self.sim = RecordedMotion(self.bypass_motion(-.5)[1:])
        result = self.exercise([("forward", 20), ("stop", 0)])
        passage, = result["obstacle_passages"]
        self.assertEqual((passage["required_side"], passage["actual_side"]), ("left", "right"))
        self.assertFalse(passage["passed"])
        self.assertTrue(result["success"])
        self.assertIs(result["obstacle_success"], False)
        self.assertIs(result["strict_success"], False)
        self.assertEqual(result["sr_version"], 2)

    def test_protocol_summary_keeps_camera_and_joint_criterion_out_of_requests(self):
        self.obstacle_route("bypass", hinted=True)
        self.sample["capture"]["backend"] = {"fov": 70}
        self.sample["capture"]["config"]["fov"] = 100
        self.sample["instruction"].update(granularity="natural", landmark_planning={"vertical_fov": 100})
        self.sim = RecordedMotion(self.bypass_motion(1.5)[1:])
        result = self.exercise([("forward", 20), ("stop", 0)], "--eval-mode", "benchmark")
        self.assertEqual((result["fov"], result["planned_fov"], result["camera_matches_plan"]),
                         (70, 100, False))
        self.assertEqual(result["granularity"], "natural")
        self.assertIs(result["turnaround_radius"], None)
        self.assertTrue(result["strict_success"] and result["obstacle_success"])
        for request in self.requests:
            self.assertEqual(set(request), {"id", "step", "model", "instruction", "jpeg", "history"})

    def test_return_side_is_diagnostic_after_turnaround(self):
        self.obstacle_route("bypass", returning=True)
        outbound = self.bypass_motion(-.5)
        for x, expected in ((-.5, True), (1.5, False)):
            with self.subTest(same_lane=expected):
                self.out = self.root / f"return_{x}"
                self.flags[1] = str(self.out)
                self.wire = io.BytesIO()
                self.sim = RecordedMotion(outbound[1:] + self.bypass_motion(x)[-2::-1])
                result = self.exercise([("forward", 20), ("forward", 20), ("stop", 0)])
                first, back = result["obstacle_passages"]
                self.assertTrue(result["turnaround_reached"])
                self.assertEqual((first["actual_side"], back["required_side"]), ("right", "left"))
                self.assertTrue(first["passed"])
                self.assertIs(back["passed"], expected)
                self.assertTrue(result["success"])

    def test_return_with_missed_jumps_still_requires_turnaround(self):
        self.obstacle_route("jump", returning=True)
        for z, reached in ((4.25, True), (4.249, False)):
            with self.subTest(furthest=z):
                self.out = self.root / f"turn_{z}"
                self.flags[1] = str(self.out)
                self.wire = io.BytesIO()
                self.sim = RecordedMotion([(0, 5, z), (0, 5, 0)])
                result = self.exercise([("forward", 2), ("stop", 0)])
                self.assertEqual(result["final_distance"], 0)
                self.assertEqual([p["passed"] for p in result["obstacle_passages"]], [False, False])
                self.assertIs(result["turnaround_reached"], reached)
                self.assertIs(result["success"], reached)

    def test_mock_jump_remains_unscored(self):
        self.obstacle_route("jump")
        self.sim = RecordedMotion(self.jump_motion())
        result = self.exercise([("jump_forward", 20), ("stop", 0)], "--mock")
        self.assertTrue(result["obstacle_passages"][0]["passed"])
        self.assertIsNone(result["success"])
        self.assertFalse(result["scored"])

    def test_direct_mock_cli(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "ChatClient") as api, \
                patch.object(server, "load_sample", return_value=self.sample), \
                patch.object(server, "create_backend", return_value=self.sim), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main(self.flags[:-2] + ["--mock", "--max-calls", "3"])
            api.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual((result["calls"], result["sim_steps"], result["ending"]), (3, 14, "stop"))
        self.assertEqual(result["model"], "mock")
        self.assertEqual(result["eval_mode"], "daily")
        self.assertFalse(result["scored"])
        self.assertTrue(self.sim.closed)

    def test_direct_cli_eval_mode(self):
        args = server.parse_args(self.flags + ["--eval-mode", "benchmark"], direct=True)
        self.assertEqual(args.eval_mode, "benchmark")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            server.parse_args(self.flags + ["--eval-mode", "unknown"], direct=True)

    def test_direct_adapter_history_and_stop(self):
        args = server.parse_args(self.flags + ["--max-calls", "16"], direct=True)
        requests = []

        def exchange(req):
            requests.append(req)
            step = req["step"]
            action, ticks = ("forward", 2) if step == 1 else ("left", 1)
            if step == 14:
                action, ticks = "stop", 0
            return dict(id=req["id"], model=req["model"], step=step, mock=False,
                        action=action, ticks=ticks, elapsed_ms=1, usage={"completion_tokens": 2})

        with patch.object(server, "load_sample", return_value=self.sample), \
                patch.object(server, "create_backend", return_value=self.sim):
            summary = server.evaluate(args, exchange)
        self.assertEqual(len(requests), 14)
        self.assertEqual(requests[-1]["history"], [dict(action="left", ticks=1)] * 12)
        self.assertTrue(summary["success"])
        self.assertEqual(summary["usage"]["completion_tokens"], 28)
        self.assertTrue(self.sim.closed)

    def test_direct_misconfiguration_fails_before_rendering(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(server, "create_backend") as setup:
            with self.assertRaisesRegex(SystemExit, "MCVLN_API_URL"):
                cli.main(self.flags)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(self.flags[:-2])
            setup.assert_not_called()
            self.assertFalse(self.out.exists())

    def test_stop_at_inclusive_3d_goal_radius(self):
        self.sim = RecordedMotion([(1.5, 7, 2)])
        result = self.exercise([("forward", 1), ("stop", 0)])
        self.assertEqual(result["stop_radius"], 2.5)
        self.assertEqual(result["final_distance"], 2.5)
        self.assertTrue(result["success"])

    def test_stop_just_outside_goal_radius(self):
        self.sim = RecordedMotion([(1.5, 7.001, 2)])
        result = self.exercise([("forward", 1), ("stop", 0)])
        self.assertGreater(result["final_distance"], 2.5)
        self.assertFalse(result["success"])

    def test_turnaround_radius_is_independent_of_stop_radius(self):
        self.return_route()
        result = self.exercise([("forward", 1), ("stop", 0)])
        self.assertFalse(result["turnaround_reached"])
        self.assertFalse(result["success"])

    def test_budget_without_stop(self):
        result = self.exercise([("forward", 1), ("forward", 1)])
        self.assertEqual(result["ending"], "budget")
        self.assertEqual(result["final_distance"], 0)
        self.assertIs(result["success"], False)

    def test_daily_mn_uses_tick_minimum_before_requesting_next_frame(self):
        # Touch the goal mid-action. Only the three completed actions count
        # toward the window, although all four ticks update the minimum.
        self.sim = RecordedMotion([(0, 5, 2)] + [(21, 5, 2)] * 3)
        result = self.exercise([("forward", 2)] + [("forward", 1)] * 2, limit=8)
        self.assertEqual(result["eval_mode"], "daily")
        self.assertEqual(result["ending"], "mn_early_stop")
        self.assertTrue(result["scored"])
        self.assertIs(result["success"], False)
        self.assertEqual((result["calls"], result["sim_steps"]), (3, 4))
        self.assertEqual(result["usage"]["prompt_tokens"], 6)
        check = result["mn_stop"]
        self.assertTrue(check["enabled"] and check["triggered"])
        self.assertEqual((check["min_distance"], check["threshold_blocks"], check["window"]), (0, 20, 3))
        self.assertEqual(len(self.requests), 3)
        for request in self.requests:
            self.assertEqual(set(request), {"id", "step", "model", "instruction", "jpeg", "history"})
        self.assertEqual(len((self.out / "decisions.jsonl").read_bytes().splitlines()), 3)
        self.assertFalse((self.out / "step_000004.jpg").exists())
        self.assertTrue((self.out / "final.jpg").is_file())

    def test_legal_detour_can_move_away_from_goal_and_rejoin_after_a_bypass(self):
        # Travel 40 blocks away, then around the corner and head back.
        path = ([[x, 5, 0] for x in range(41)] + [[40, 5, z] for z in range(1, 5)]
                + [[x, 5, 4] for x in range(39, -1, -1)])
        self.route.update(path_world=path)
        motion = [(x, y, -3 if 24 <= x < 32 and z == 0 else z) for x, y, z in path[1:]]
        self.sim = RecordedMotion(motion)
        result = self.exercise([("forward", 4)] * 21 + [("stop", 0)])
        self.assertEqual((result["ending"], result["success"]), ("stop", True))
        self.assertEqual(result["mn_stop"]["reference_step"], len(path) - 1)
        self.assertGreater(result["mn_stop"]["progress_resets"], 0)
        self.assertIsNone(result["obstacle_success"])
        self.assertTrue(result["strict_success"])

    def test_progress_action_is_not_the_first_stalled_decision(self):
        # An actual short alignment step and a turn at a legal corner.
        path = ([[x, 5, 0] for x in range(33)] + [[32, 5, z] for z in range(1, 5)]
                + [[x, 5, 4] for x in range(31, -1, -1)])
        self.route.update(path_world=path)
        self.sim = RecordedMotion(path[1:32] + [(31.59, 5, 0), (31.81, 5, 0), (32.06, 5, 0)]
                                  + path[33:])
        moves = ([("forward", 8)] * 4 + [("forward", 1), ("right", 1), ("forward", 4)]
                 + [("forward", 8)] * 4 + [("stop", 0)])
        result = self.exercise(moves)
        self.assertEqual((result["ending"], result["success"]), ("stop", True))
        self.assertEqual(result["mn_stop"]["rule_version"], 3)

    def test_three_stalled_decisions_still_stop_after_progress(self):
        path = [[x, 5, 0] for x in range(41)] + [[40, 5, 5], [0, 5, 5]]
        self.route.update(path_world=path)
        self.sim = RecordedMotion(path[1:33] + [path[32]] * 3)
        result = self.exercise([("forward", 8)] * 4 + [("right", 1)] * 3, limit=9)
        self.assertEqual((result["ending"], result["calls"]), ("mn_early_stop", 7))
        self.assertEqual(result["mn_stop"]["reference_step"], 32)

    def test_daily_bypass_uses_actual_road_center_for_progress_only(self):
        path = ([[x, 5, 0] for x in range(45)] + [[44, 5, z] for z in range(1, 6)]
                + [[x, 5, 5] for x in range(43, -1, -1)])
        self.route.update(path_world=path, obstacles=[
            dict(obstacle_id="b", kind="bypass", center=[32, 5, 0], direction=[1, 0],
                 path_index=32, reference_side="left", side="either")])
        self.sample["instruction"]["obstacle_hint"] = False
        # Right of the physical block, on the side opposite the expert.
        self.sim = RecordedMotion(path[1:30] + [(30, 5, 1.4), (30, 5, 1.49)] +
                                  [(x / 2, 5, 1.53) for x in range(61, 71)] +
                                  [(35, 5, 1.53)] + path[36:])
        moves = ([("forward", 10)] * 3 + [("left", 1), ("forward", 8), ("forward", 2),
                  ("right", 1), ("forward", 9), ("forward", 5), ("forward", 22),
                  ("forward", 22), ("stop", 0)])
        result = self.exercise(moves)
        self.assertEqual((result["ending"], result["success"]), ("stop", True))
        self.assertTrue(result["obstacle_success"])
        self.assertEqual(result["obstacle_passages"][0]["actual_side"], "right")
        self.assertEqual(self.route["path_world"][32], [32, 5, 0])

    def test_repeating_old_positions_does_not_keep_a_wrong_way_rollout_alive(self):
        path = [[x, 5, 0] for x in range(41)] + [[40, 5, 5], [0, 5, 5]]
        self.route.update(path_world=path)
        self.sim = RecordedMotion(path[1:33] + [path[31], path[32]] * 3)
        result = self.exercise([("forward", 8)] * 4 + [("forward", 1)] * 6)
        self.assertEqual(result["ending"], "mn_early_stop")
        self.assertEqual(result["mn_stop"]["reference_step"], 32)
        self.assertFalse(result["strict_success"])

    def test_benchmark_allows_recovery_after_five_distant_actions(self):
        self.sim = RecordedMotion([(23, 5, 2)] * 5 + [(0, 5, 2)])
        result = self.exercise([("forward", 1)] * 6 + [("stop", 0)], "--eval-mode", "benchmark")
        self.assertEqual((result["eval_mode"], result["ending"], result["calls"]),
                         ("benchmark", "stop", 7))
        self.assertFalse(result["mn_stop"]["enabled"])
        self.assertFalse(result["mn_stop"]["triggered"])
        self.assertTrue(result["success"])

    def test_mn_equality_breaks_the_streak(self):
        # Initial distance is 2. The third decision lands exactly on 2 + 20.
        self.sim = RecordedMotion([(d, 5, 2) for d in (23, 23, 22, 23, 23)])
        result = self.exercise([("forward", 1)] * 5 + [("stop", 0)], "--eval-mode", "daily")
        self.assertEqual((result["ending"], result["calls"]), ("stop", 6))
        self.assertEqual(result["mn_stop"]["min_distance"], 2)
        self.assertFalse(result["mn_stop"]["triggered"])

    def test_mn_recovery_guard_slides_and_includes_one_block_boundary(self):
        # First window gains 2 blocks, the next window gains exactly 1.
        self.sim = RecordedMotion([(0, 5 + d, 2) for d in (27, 26, 25, 25)])
        result = self.exercise([("forward", 1)] * 4, "--mock", limit=5)
        self.assertEqual((result["ending"], result["calls"]), ("mn_early_stop", 4))
        self.assertFalse(result["scored"])
        self.assertIsNone(result["success"])

    def test_mn_new_best_mid_action_clears_previous_two_checks(self):
        self.sim = RecordedMotion([(24, 5, 2)] * 2 + [(0, 5, 2), (24, 5, 2)])
        result = self.exercise([("forward", 1)] * 2 + [("forward", 2), ("stop", 0)])
        self.assertEqual((result["ending"], result["calls"]), ("stop", 4))
        self.assertEqual(result["mn_stop"]["min_distance"], 0)

    def test_mn_does_not_override_exhausted_budget(self):
        self.sim = RecordedMotion([(23, 5, 2)] * 3)
        result = self.exercise([("forward", 1)] * 3)
        self.assertEqual((result["ending"], result["calls"]), ("budget", 3))
        self.assertFalse(result["mn_stop"]["triggered"])

    def test_mn_uses_turnaround_then_resets_for_return_within_action(self):
        path = [[0, 5, z] for z in range(31)]
        self.route.update(task="return_to_start", turnaround_index=30,
                          path_world=path + path[-2::-1])
        # The start is far away for five actions on each side of the turn.
        self.sim = RecordedMotion([(0, 5, 24)] * 5 + [(0, 5, 30)] + [(0, 5, 28)] * 5)
        moves = [("forward", 1)] * 5 + [("forward", 2)] + [("forward", 1)] * 4
        result = self.exercise(moves + [("stop", 0)])
        self.assertTrue(result["turnaround_reached"])
        self.assertEqual((result["ending"], result["calls"]), ("stop", 11))
        self.assertEqual(result["mn_stop"]["min_distance"], 28)
        self.assertFalse(result["mn_stop"]["triggered"])

    def test_single_call_not_scored(self):
        result = self.exercise([("forward", 2)])
        self.assertFalse(result["scored"])
        self.assertIsNone(result["success"])

    def test_mock_not_scored(self):
        result = self.exercise([("forward", 2), ("stop", 0)], "--mock")
        self.assertFalse(result["scored"])
        self.assertIsNone(result["success"])

    def return_route(self):
        self.route.update(task="return_to_start", turnaround_index=2)
        self.route["path_world"].extend([[0, 5, 1], [0, 5, 0]])

    def test_immediate_stop_does_not_pass_return(self):
        self.return_route()
        result = self.exercise([("stop", 0)], limit=4)
        self.assertFalse(result["turnaround_reached"])
        self.assertIs(result["success"], False)

    def test_summary_versions_auto_road_bounds(self):
        self.route.update(road_segment_ids=["road"], edge_distances=[2])
        segment = dict(segment_id="road", bbox_xz={"min": [-1, 0], "max": [1, 2]})
        (self.root / "manifest.json").write_text(json.dumps(dict(road_network=dict(segments=[segment]))))
        result = self.exercise([("forward", 4), ("stop", 0)])
        self.assertEqual(result["route_width_blocks"], "auto")
        self.assertEqual(result["rar_version"], 3)
        self.assertEqual(result["rar"]["outbound"], dict(rar=.75, inside=3., total=4.))

    def test_summary_counts_each_leg_but_never_sends_geometry(self):
        self.return_route()
        self.route.update(road_segment_ids=["road", "road"], edge_distances=[2, 2])
        segment = dict(segment_id="road", centerline=[[0, 5, 0], [0, 5, 2]], width=3)
        (self.root / "manifest.json").write_text(json.dumps(dict(road_network=dict(segments=[segment]))))
        moves = [("forward", 2), ("right", 9), ("right", 9), ("forward", 2), ("stop", 0)]
        result = self.exercise(moves, "--route-width-blocks", "2.5")
        self.assertEqual(result["route_width_blocks"], 2.5)
        self.assertEqual(result["rar_version"], 3)
        for key in ("outbound", "return"):
            self.assertEqual(result["rar"][key], dict(rar=1., inside=2., total=2.))
        for req in self.requests:
            self.assertEqual(set(req), {"id", "step", "model", "instruction", "jpeg", "history"})

    def test_turnaround_detected_within_action(self):
        self.return_route()
        result = self.exercise([("forward", 3), ("right", 9), ("right", 9), ("forward", 3), ("stop", 0)])
        self.assertTrue(result["turnaround_reached"])
        self.assertTrue(result["success"])

    def test_replay_only_first_frame(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            server.parse_args(self.flags + ["--replay"])
        (self.root / "frames").mkdir()
        Image.new("RGB", (10, 10)).save(self.root / "frames/000000.png")
        row = dict(frame_id=0, image_path="frames/000000.png", pose=Pose(0, 5, 0, 0, 0).to_dict())
        (self.root / "states.jsonl").write_text(server.line(row) + "never read this")
        result = self.exercise([("forward", 4)], "--mock", "--replay")
        self.assertEqual((result["resolution"], result["frame_size"]), ("recorded", [10, 10]))
        self.assertEqual((result["ending"], result["sim_steps"], result["success"]), ("replay", 0, None))

    def test_bad_action_closes_backend(self):
        with self.assertRaises(ValueError):
            self.exercise([("right", 10)])
        self.assertTrue(self.sim.closed)
        self.assertEqual(self.sim.steps, 0)
        self.assertNotIn(b"MCVLN_RESULT", self.wire.getvalue())
        failure = json.loads((self.out / "summary.json").read_text())
        self.assertEqual((failure["sr_version"], failure["ending"]), (2, "error"))
        self.assertFalse(failure["scored"])
        self.assertIsNone(failure["success"])

    def test_response_matching_and_limits(self):
        request = dict(id="a"*32, step=1, model="test")
        answer = dict(request, action="forward", ticks=25, mock=False, elapsed_ms=15,
                      usage={"prompt_tokens": None})
        for change in [dict(id="b"*32), dict(step=True), dict(mock=0), dict(model="other"),
                       dict(ticks=0), dict(ticks=True), dict(ticks=26), dict(action="chat"),
                       dict(action="stop", ticks=1), dict(action="left", ticks=10),
                       dict(usage={"prompt_tokens": -1}), dict(error="do not forward")]:
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                server.receive(io.BytesIO(server.line(dict(answer, **change)).encode()), request, False)
        reply = server.receive(io.BytesIO(server.line(answer).encode()), request, False)
        self.assertEqual(reply["usage"], {"prompt_tokens": 0, "completion_tokens": 0})


if __name__ == "__main__":
    unittest.main()
