"""One MC-VLN rollout. The model sees only the instruction, past actions and current RGB."""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import secrets
import sys

from PIL import Image

from . import validate_action
from .adherence import RAR_VERSION, route_adherence
from capture import CaptureConfig, Observation, Pose, RouteFollower, create_backend
from capture.obstacles import check_crossings
from .defaults import DEFAULT_RESOLUTION, FRAME_SIZES
from capture.gates import check_gate_passages
from .mn import DEFAULT_EVAL_MODE, EVAL_MODES, MnStop, progress_reference
from dataset_tools import WorldPreflight, load_sample

SR_VERSION = 2
STOP_RADIUS = 2.5
TURNAROUND_RADIUS = 0.75
TOKEN_KEYS = ("prompt_tokens", "completion_tokens")


def _route_width(value):
    if value == "auto":
        return value
    try:
        width = float(value)
    except ValueError:
        width = math.nan
    if not math.isfinite(width) or width <= 0:
        raise argparse.ArgumentTypeError("expected auto or a positive total width in blocks")
    return width


def parse_args(argv=None, *, direct=False):
    parser = argparse.ArgumentParser(description=(
        "Run one MC-VLN episode with a vision model. Set MCVLN_API_URL and "
        "MCVLN_API_KEY, or use --mock to run offline." if direct else __doc__
    ))
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--episode", required=True)
    parser.add_argument("--out", type=Path, required=True, help="New directory outside the dataset")
    parser.add_argument("--model", required=not direct,
                        help="Model name (optional for offline mock)" if direct else "Model name")
    parser.add_argument("--eval-mode", choices=EVAL_MODES, default=DEFAULT_EVAL_MODE,
                        help="Daily enables distance early stopping (default). Benchmark disables it.")
    parser.add_argument("--max-calls", type=int, default=1, help="Decision limit, default 1 (unscored)")
    parser.add_argument("--resolution", choices=tuple(FRAME_SIZES),
                        help="Live first-person resolution (default 480p, 854x480). Replay uses recorded pixels.")
    parser.add_argument("--route-width-blocks", type=_route_width, default="auto",
                        help="RAR corridor: auto for road bounds or a positive total width")
    parser.add_argument("--mock", action="store_true", help="Use simulated replies without network access")
    parser.add_argument("--replay", action="store_true", help="Use only the first recorded frame with --mock")
    if direct:
        parser.add_argument("--memory", choices=("none", "visual", "semantic"), default="none",
                            help="Direct client history: single image, last 3 frames, or keyframes and notes")
        parser.add_argument("--timeout", type=float, default=90, help="HTTP socket timeout in seconds")
    args = parser.parse_args(argv)
    if args.model is None and args.mock:
        args.model = "mock"
    if not args.model or not args.model.strip():
        parser.error("--model is required for real requests")
    if args.max_calls < 1:
        parser.error("--max-calls must be positive")
    if args.replay and (not args.mock or args.max_calls != 1):
        parser.error("--replay requires --mock and --max-calls 1")
    if args.replay and args.resolution is not None:
        parser.error("--replay keeps the recorded frame size. Omit --resolution.")
    if not args.replay and args.resolution is None:
        args.resolution = DEFAULT_RESOLUTION
    if args.mock and getattr(args, "memory", "none") != "none":
        parser.error("The scripted mock does not use a model or its memory")
    if args.out.resolve().is_relative_to(args.dataset.resolve()):
        parser.error("--out must be outside the dataset")
    return args


def line(data):
    return json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n"


def send(stream, prefix, data):
    stream.write(prefix + line(data).encode("utf-8"))
    stream.flush()


def receive(stream, request, mock):
    raw = stream.readline(16385)
    if not raw.endswith(b"\n") or len(raw) > 16384:
        raise RuntimeError("Incomplete or oversized model response")
    return validate_reply(json.loads(raw), request, mock)


def validate_reply(reply, request, mock):
    if (not isinstance(reply, dict) or type(reply.get("step")) is not int
            or reply.get("mock") is not mock
            or any(reply.get(k) != request[k] for k in ("id", "step", "model"))):
        raise ValueError("Mismatched model response")
    if "error" in reply:
        # Never copy raw provider errors, which can include private details.
        raise RuntimeError(f"Worker reported an error at step {request['step']}")
    action, ticks = reply.get("action"), reply.get("ticks")
    validate_action(action, ticks)
    if action == "interact" and request.get("interaction_mode") != "on":
        raise ValueError("Interaction mode is disabled")
    usage = reply.get("usage")
    if usage is None:
        usage = {}
    if not isinstance(usage, dict):
        raise ValueError("Invalid usage")
    tokens = {k: 0 if usage.get(k) is None else usage[k] for k in TOKEN_KEYS}
    if any(type(v) is not int or v < 0 for v in tokens.values()):
        raise ValueError("Invalid token count")
    elapsed = reply.get("elapsed_ms")
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
        raise ValueError("Invalid elapsed_ms")
    return dict(action=action, ticks=ticks, usage=tokens, elapsed_ms=elapsed)


def save_image(obs, path, *, expected_size=None):
    image = obs.rgb if isinstance(obs.rgb, Image.Image) else Image.fromarray(obs.rgb)
    if image.mode != "RGB":
        raise ValueError("Expected an RGB observation")
    if expected_size is not None and image.size != expected_size:
        raise ValueError(f"Unexpected frame size {image.size}, expected {expected_size}")
    image.save(path, "JPEG", quality=90)
    return image.size


def _recorded_fov(capture):
    # Older recordings used 70 degrees. Actual backend metadata takes
    # precedence over requests, consistently with landmark reprojection.
    return capture.get("backend", {}).get("fov", capture.get("config", {}).get("fov", 70.0))


def initial_observation(sample, replay, stack, *, resolution=DEFAULT_RESOLUTION):
    if replay:
        folder = sample["capture_dir"]
        with (folder / "states.jsonl").open(encoding="utf-8") as states:
            first = json.loads(states.readline())
        if first["frame_id"] != 0 or first["image_path"] != "frames/000000.png":
            raise ValueError("Invalid first recorded frame")
        with Image.open(folder / "frames/000000.png") as image:
            return None, Observation(image.copy(), Pose(**first["pose"]), 0)

    # Set the renderer's native output size without changing the recorded camera or world.
    if resolution not in FRAME_SIZES:
        raise ValueError(f"Unknown live resolution: {resolution!r}")
    width, height = FRAME_SIZES[resolution]
    capture = sample["capture"]
    recorded = dict(capture["config"])
    recorded["fov"] = _recorded_fov(capture)
    fields = ("seed", "fov", "time_of_day", "weather",
              "initial_pitch", "warmup_steps", "arrival_radius", "height_tolerance")
    config = CaptureConfig(sample["world_dir"], world_dir="save",
                           render_width=width, render_height=height,
                           **{k: recorded[k] for k in fields if k in recorded})
    route = sample["route"]
    yaw = RouteFollower(route["path_world"], config).initial_yaw
    backend = create_backend(config)
    stack.callback(backend.close)
    return backend, backend.reset_route(route, initial_yaw=yaw, initial_pitch=config.initial_pitch)


def record(stream, obs, decision, *, interactive=False):
    action = obs.executed_action
    jump = int(action.get("jump", 0)) if action is not None else None
    stream.write(line(dict(step=decision, sim_step=obs.sim_step, pose=obs.pose.to_dict(),
                           forward=int(action["forward"]) if action is not None else None,
                           jump=jump,
                           **({"use": int(action.get("use", 0)) if action is not None else None}
                              if interactive else {}),
                           camera=list(map(float, action["camera"])) if action is not None else None,
                           terminated=obs.terminated, truncated=obs.truncated)))
    if obs.terminated or obs.truncated:
        raise RuntimeError("Environment ended unexpectedly")
    return jump


def rollout(args, decide, *, preflight=None):
    sample = load_sample(args.dataset, args.episode,
                         preflight=preflight if preflight is not None else WorldPreflight())
    route = sample["route"]
    path = route["path_world"]
    is_return = route.get("task") == "return_to_start"
    turnaround = path[route["turnaround_index"]] if is_return else None
    turnaround_frame = None
    eval_mode = getattr(args, "eval_mode", DEFAULT_EVAL_MODE)
    reference = progress_reference(route) if eval_mode == "daily" else path
    outbound = reference[:route["turnaround_index"]+1] if is_return else reference
    mn = MnStop(turnaround if is_return else path[-1], eval_mode, reference=outbound)
    history = []
    tokens = dict.fromkeys(TOKEN_KEYS, 0)
    turn_degrees = 15 if route.get("diagonal_segments") else 10
    interactive = bool(route.get("interactions"))
    ending = "budget"
    with ExitStack() as stack:
        trace = stack.enter_context((args.out / "trajectory.jsonl").open("x", encoding="utf-8", buffering=1))
        decisions = stack.enter_context((args.out / "decisions.jsonl").open("x", encoding="utf-8", buffering=1))
        resolution = getattr(args, "resolution", DEFAULT_RESOLUTION)
        backend, obs = initial_observation(sample, args.replay, stack, resolution=resolution)
        expected_size = None if args.replay else FRAME_SIZES[resolution]
        record(trace, obs, 0, interactive=interactive)
        positions = [obs.pose.position]
        views = [(obs.pose.yaw, obs.pose.pitch)]
        mn.observe(obs.pose.position)
        jumps = []
        uses = []
        for step in range(1, args.max_calls + 1):
            frame = args.out / f"step_{step:06d}.jpg"
            save_image(obs, frame, expected_size=expected_size)
            request = dict(id=secrets.token_hex(16), step=step, model=args.model,
                           instruction=sample["instruction"]["text"], history=history[-12:],
                           jpeg=base64.b64encode(frame.read_bytes()).decode("ascii"))
            if turn_degrees == 15:
                request["turn_degrees"] = turn_degrees
            if interactive:
                request["interaction_mode"] = "on"
            decision = decide(request)
            decisions.write(line(dict(id=request["id"], step=step, sim_step=obs.sim_step,
                                      frame=frame.name, **decision)))
            for key in TOKEN_KEYS:
                tokens[key] += decision["usage"][key]
            action, ticks = decision["action"], decision["ticks"]
            if args.replay or action == "stop":
                ending = "replay" if args.replay else "stop"
                break
            dyaw = {"left": -turn_degrees, "right": turn_degrees}.get(action, 0.0)
            forward = int(action in ("forward", "jump_forward"))
            for tick in range(ticks):
                controls = {"forward": forward, "camera": [0.0, dyaw]}
                if action == "jump_forward":
                    controls["jump"] = int(tick == 0)
                elif action == "interact":
                    controls["use"] = 1
                obs = backend.step(controls)
                if obs.executed_action is None:
                    raise RuntimeError("Missing executed action")
                jump = record(trace, obs, step, interactive=interactive)
                positions.append(obs.pose.position)
                jumps.append(jump)
                if interactive:
                    views.append((obs.pose.yaw, obs.pose.pitch))
                    uses.append(int(obs.executed_action.get("use", 0)))
                if is_return and turnaround_frame is None and math.dist(obs.pose.position, turnaround) <= TURNAROUND_RADIUS:
                    turnaround_frame = len(positions) - 1
                    # The return leg has its own goal, minimum and decision window.
                    mn = MnStop(path[-1], eval_mode, reference=reference[route["turnaround_index"]:])
                mn.observe(obs.pose.position)
            history.append(dict(action=action, ticks=ticks))
            if step < args.max_calls and mn.check():
                ending = "mn_early_stop"
                break
        frame_size = save_image(obs, args.out / "final.jpg", expected_size=expected_size)

    distance = math.dist(obs.pose.position, path[-1])
    scored = not args.mock and args.max_calls > 1
    reached = (turnaround_frame is not None) if is_return else None
    success = ending == "stop" and distance <= STOP_RADIUS and (not is_return or reached)
    fov = _recorded_fov(sample["capture"])
    planned = sample["instruction"].get("landmark_planning", {}).get("vertical_fov")
    summary = dict(episode=args.episode, model=args.model, mock=args.mock, replay=args.replay,
                   fov=fov, planned_fov=planned, camera_matches_plan=fov == planned if planned is not None else None,
                   turnaround_radius=TURNAROUND_RADIUS if is_return else None,
                   granularity=sample["instruction"].get("granularity"),
                   resolution="recorded" if args.replay else resolution, frame_size=list(frame_size),
                   max_calls=args.max_calls, calls=step, sim_steps=obs.sim_step, usage=tokens,
                   sr_version=SR_VERSION, stop_radius=STOP_RADIUS, final_distance=distance, turnaround_reached=reached,
                   ending=ending, scored=scored, out=str(args.out),
                   eval_mode=eval_mode, mn_stop=mn.details())
    if turn_degrees == 15:
        summary["turn_degrees"] = turn_degrees
    if hasattr(args, "memory"):
        summary["memory_mode"] = args.memory
    # Scoring runs only after the rollout. Never include map data in model requests.
    if scored and route.get("road_segment_ids"):
        manifest = json.loads((sample["world_dir"] / "manifest.json").read_text(encoding="utf-8"))
        width = getattr(args, "route_width_blocks", "auto")
        summary["route_width_blocks"] = width
        summary["rar_version"] = RAR_VERSION
        summary["rar"] = route_adherence(route, manifest, positions, width=width,
                                         turnaround_frame=turnaround_frame)
    if route.get("obstacles"):
        # Keep jump and bypass diagnostics independent of navigation success.
        summary["obstacle_passages"] = check_crossings(
            route, positions, jumps, hinted=sample["instruction"]["obstacle_hint"],
            turnaround=turnaround_frame)
    if interactive:
        passages = check_gate_passages(route, positions, uses, turnaround=turnaround_frame, views=views)
        summary["interaction_passages"] = passages
        success = success and all(p["passed"] for p in passages)
    summary["success"] = success if scored else None
    # Report the historical joint criterion separately. Ordinary obstacle
    # compliance must not change navigation SR v2.
    obstacles = summary.get("obstacle_passages", [])
    passed = all(item["passed"] for item in obstacles)
    summary["obstacle_success"] = passed if scored and obstacles else None
    summary["strict_success"] = success and passed if scored else None
    return summary


def _evaluate(args, decide, *, preflight=None):
    args.out.mkdir(parents=True, exist_ok=False)
    try:
        summary = rollout(args, decide, preflight=preflight)
    except Exception as exc:
        failure = dict(episode=args.episode, model=args.model, mock=args.mock, replay=args.replay,
                       sr_version=SR_VERSION, ending="error", error=type(exc).__name__, scored=False, success=None)
        if hasattr(args, "memory"):
            failure["memory_mode"] = args.memory
        failure["eval_mode"] = getattr(args, "eval_mode", DEFAULT_EVAL_MODE)
        failure["resolution"] = "recorded" if args.replay else getattr(args, "resolution", DEFAULT_RESOLUTION)
        (args.out / "summary.json").write_text(line(failure), encoding="utf-8")
        raise
    (args.out / "summary.json").write_text(line(summary), encoding="utf-8")
    return summary


def evaluate(args, exchange, *, preflight=None):
    """Run a callable model adapter with the same checks as the stream interface."""
    def decide(request):
        return validate_reply(exchange(request), request, args.mock)
    return _evaluate(args, decide, preflight=preflight)


def run(args, reader, writer, *, preflight=None):
    """Read one bounded reply for each observation on the standard I/O transport."""
    def decide(request):
        send(writer, b"MCVLN ", request)
        return receive(reader, request, args.mock)
    summary = _evaluate(args, decide, preflight=preflight)
    send(writer, b"MCVLN_RESULT ", summary)


def main():
    args = parse_args()
    # Keep the original pipes private. Native libraries and Java inherit only
    # null stdin and stderr, even when they bypass Python's stream objects.
    with os.fdopen(os.dup(0), "rb") as reader, os.fdopen(os.dup(1), "wb") as writer:
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
        os.dup2(2, 1)
        run(args, reader, writer)


if __name__ == "__main__":
    main()
