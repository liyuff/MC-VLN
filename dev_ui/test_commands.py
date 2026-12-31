"""Exercise the public command builder without starting a game or calling a model."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from difficulty.__main__ import main as difficulty_cli
from difficulty.profiles import make_plan
from route_generation.config import RouteConfig
from .commands import Commands, catalog
from .runner import Runner


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf8")
    return path


def arg(cmd, name):
    return cmd.argv[cmd.argv.index("--" + name) + 1]


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve() / "developer's work"
        self.dataset, self.runs = root / "dataset", root / "runs"
        self.staging = self.dataset / ".staging"
        self.map_id = "maps/map_42"
        self.world = self.staging / self.map_id
        self.folder = self.world / "routes/batch_000001"
        write(self.world / "manifest.json", {"seed": 42})
        route = dict(route_id="route_000001", world_id="map_42", path_world=[[1, 5, 2], [2, 5, 2]])
        self.routes = write(self.folder / "routes.json", dict(routes=[route]))
        (self.folder / ".complete").touch()
        record = dict(route, events=[], instructions=[dict(variant_id=0, text="Go.")])
        self.prompt = write(self.folder / "instructions/instructions.json", dict(routes=[record]))
        self.batch_id = self.prompt.relative_to(self.staging).as_posix()
        self.episode = "episode_000003"
        self.index = dict(episode_id=self.episode, world_id="world_000005",
                          route_id=route["route_id"], capture_id="capture_000009")
        write(self.dataset / "index.jsonl", self.index)
        self.commands = Commands(self.staging, self.dataset, self.runs)

    def test_context_and_reuse_match_the_actual_difficulty_plan(self):
        plain = write(self.staging / "maps/plain/manifest.json", {})
        seed = 2**63 - 1
        opts = make_plan(seed=seed, style="desert", overrides={"environment": "hard"},
                         dynamic_types="minecart", interaction_mode="on",
                         interaction_types="lever", max_trigger_distance=12)["world"]
        write(self.world / "difficulty_world.json", {"options": opts})
        context = self.commands.context()
        maps = {m["id"]: m for m in context["maps"]}
        self.assertEqual(maps[self.map_id]["options"]["seed"], str(seed))
        self.assertTrue(maps[self.map_id]["reusable"])
        self.assertFalse(maps[plain.parent.relative_to(self.staging).as_posix()]["reusable"])
        self.assertIn(self.batch_id, [r["id"] for r in context["batches"]])
        self.assertIn(self.episode, [r["id"] for r in context["episodes"]])
        params = dict(reuse_world=True, map_dir=self.map_id, instruction_seed="-17")
        cmd = self.commands.build("difficulty", params.copy())
        self.assertEqual(cmd.argv[:4], [sys.executable, "-B", "-m", "difficulty"])
        self.assertIn("--reuse-world", cmd.argv)
        self.assertIn("--json-stdout", cmd.argv)
        self.assertEqual(Path(arg(cmd, "map-dir")), self.world)
        self.assertEqual(arg(cmd, "seed"), str(seed))
        self.assertEqual(arg(cmd, "instruction-seed"), "-17")
        self.assertEqual(arg(cmd, "style"), "desert")
        self.assertEqual(arg(cmd, "environment-difficulty"), "hard")
        self.assertEqual(arg(cmd, "dynamic-types"), "minecart")
        self.assertEqual(arg(cmd, "interaction-types"), "lever")
        # The real parser must reconstruct exactly the persisted world options.
        with redirect_stdout(StringIO()) as stream:
            self.assertEqual(difficulty_cli([*cmd.argv[4:], "--plan-only"]), 0)
        self.assertEqual(json.loads(stream.getvalue())["world"], opts)
        for conflict in [dict(map_dir="maps/plain"), dict(style="plains"), dict(seed="1"),
                         dict(environment_difficulty="easy"), dict(ordinal_mode="on")]:
            with self.subTest(conflict=conflict), self.assertRaises(ValueError):
                self.commands.build("difficulty", dict(params, **conflict))

    def test_flat_presets_preview_cli_and_world_reuse_agree(self):
        for style, seed, feature in (("snowy", 95304, "fork"), ("desert", 95307, "bridge")):
            params = dict(difficulty="easy", route_difficulty="medium", style=style,
                          seed=str(seed), block_layout="irregular", junction_mode="y",
                          bridge_mode="stream", landmark_set="expanded", wording_set="expanded",
                          require_feature=feature, granularity="natural", num_routes=4, num_variants=3)
            cmd = self.commands.build("difficulty", params.copy())
            self.assertNotIn("--terrain", cmd.argv)
            with redirect_stdout(StringIO()) as stream:
                self.assertEqual(difficulty_cli([*cmd.argv[4:], "--plan-only"]), 0)
            plan = json.loads(stream.getvalue())
            self.assertEqual(plan["path_limits"]["require_feature"], feature)
            self.assertEqual(plan["instruction"]["wording_set"], "expanded")
            self.assertNotIn("terrain", plan["world"])
            write(self.world / "difficulty_world.json", {"options": plan["world"]})
            locked = self.commands.context()["maps"][0]["locked"]
            reuse = dict(reuse_world=True, map_dir=self.map_id, require_feature=feature)
            new = self.commands.build("difficulty", reuse.copy())
            for key in ("block_layout", "junction_mode", "bridge_mode", "landmark_set"):
                self.assertEqual(locked[key], params[key])
                self.assertEqual(arg(new, key.replace("_", "-")), params[key])
            for key, wrong in (("bridge_mode", "off"), ("landmark_set", "classic"),
                               ("block_layout", "regular"), ("junction_mode", "standard")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    self.commands.build("difficulty", dict(reuse, **{key: wrong}))

    def test_multi_cluster_reuse_supports_medium_without_diagonal_streets(self):
        opts = make_plan("medium", seed=42, topology="multi_cluster")["world"]
        write(self.world / "difficulty_world.json", {"options": opts})
        cmd = self.commands.build("difficulty", dict(reuse_world=True, map_dir=self.map_id))
        self.assertEqual(arg(cmd, "route-difficulty"), "medium")
        self.assertEqual(arg(cmd, "topology"), "multi_cluster")

    def test_legacy_hills_are_viewable_but_not_new_generation_options(self):
        opts = dict(make_plan("medium", seed=42)["world"], terrain="rolling")
        write(self.world / "difficulty_world.json", {"options": opts})
        info = self.commands.context()
        self.assertFalse(info["maps"][0]["reusable"])
        self.assertEqual(info["batches"][0]["status"], "ready")
        args = dict(map_dir=self.map_id, batch_id=self.batch_id)
        verify = self.commands.build("instruction_gen", dict(args, mode="verify"))
        self.assertIn("--verify-only", verify.argv)
        rewrite = self.commands.build("instruction_gen", dict(args, wording_set="expanded"))
        self.assertEqual(arg(rewrite, "wording-set"), "expanded")
        for command, params in (("difficulty", dict(terrain="flat")),
                                ("difficulty", dict(require_feature="slope")),
                                ("world_gen", dict(terrain="rolling")),
                                ("world_gen", dict(block_layout="ring", building_count=25)),
                                ("world_gen", dict(junction_mode="y", max_diagonal_roads=1))):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.commands.build(command, params)
        cmd = self.commands.build("world_gen", dict(landmark_set="expanded", junction_mode="y",
                                                    block_layout="ring", bridge_mode="stream"))
        self.assertEqual(arg(cmd, "block-layout"), "ring")
        self.assertEqual(arg(cmd, "landmark-set"), "expanded")
        self.assertEqual(arg(cmd, "bridge-mode"), "stream")
        self.assertEqual(arg(cmd, "junction-mode"), "y")

    def test_reserve_seeds_keep_precision_order_and_per_world_defaults(self):
        values = ["-4", str(2**63-1), "0"]
        params = dict(seed="42", reserve_seeds="-4，9223372036854775807 0")
        preview = self.commands.preview("difficulty", params.copy())
        cmd = self.commands.build("difficulty", preview["params"])
        self.assertEqual(cmd.params["reserve_seeds"], values)
        self.assertEqual(cmd.outputs, [Path(arg(cmd, "map-dir"))])
        self.assertNotIn("--route-seed", cmd.argv)
        self.assertNotIn("--instruction-seed", cmd.argv)
        with redirect_stdout(StringIO()) as stream:
            self.assertEqual(difficulty_cli([*cmd.argv[4:], "--plan-only"]), 0)
        self.assertEqual(json.loads(stream.getvalue())["reserve_seeds"], list(map(int, values)))
        fixed = self.commands.build("difficulty", dict(params, route_seed=7, instruction_seed=8))
        self.assertEqual(arg(fixed, "route-seed"), "7")
        self.assertEqual(arg(fixed, "instruction-seed"), "8")
        for bad in ("42", "-4,-04", "1, --help", "1.0", [True], str(2**63)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.commands.build("difficulty", dict(params, reserve_seeds=bad))
        write(self.world / "difficulty_world.json", {"options": make_plan(seed=42)["world"]})
        with self.assertRaisesRegex(ValueError, "备用世界种子"):
            self.commands.build("difficulty", dict(params, reuse_world=True, map_dir=self.map_id))

    def test_reserve_receipt_selects_completed_map_or_last_failed_attempt(self):
        cmd = self.commands.build("difficulty", dict(seed=101, reserve_seeds="103,102"))
        root, = cmd.outputs
        attempts = [{"map": "map_" + str(n)} for n in (101,103,102)]
        for item in attempts:
            write(root / item["map"] / "manifest.json", {})
            report = write(root / item["map"] / "routes/batch_000001/generation_report.json", {})
        write(root / "selection.json", {"attempts": attempts, "selected": None})
        failed = cmd.finish("", "no complete batch", 2)
        self.assertEqual(failed["batch_id"], report.relative_to(self.staging).as_posix())
        write(report.parent / "routes.json", {})
        (report.parent / ".complete").touch()
        path = write(report.parent / "instructions/instructions.json", {})
        write(root / "selection.json", {"attempts": attempts, "selected": "map_102"})
        result = cmd.finish(json.dumps(dict(instructions_path=str(path))), "", 0)
        self.assertEqual(result["batch_id"], path.relative_to(self.staging).as_posix())
        self.assertEqual(result["receipt"]["selection"]["selected"], "map_102")

    def test_reuse_refuses_invalid_options_even_if_supplied_by_local_map(self):
        opts = make_plan(ordinal_mode="on", ordinal_template="--reuse-world")["world"]
        for invalid in (opts, dict(opts, ordinal_template="windmill", road_geometry="unknown")):
            write(self.world / "difficulty_world.json", {"options": invalid})
            self.assertFalse(self.commands.context()["maps"][0]["reusable"])
            with self.assertRaises(ValueError):
                self.commands.build("difficulty", dict(reuse_world=True, map_dir=self.map_id))

    def test_world_generation_and_verification(self):
        params = dict(seed=str(-(2**63)), style="plains", building_count=12,
                      output_name="demo", all_templates=True)
        cmd = self.commands.build("world_gen", params)
        self.assertEqual(cmd.argv[:5], [sys.executable, "-B", "-m", "world_generation", "generate"])
        self.assertEqual(arg(cmd, "seed"), str(-(2**63)))
        self.assertEqual(arg(cmd, "building-count"), "12")
        self.assertIn("--all-templates", cmd.argv)
        self.assertIn("--json-stdout", cmd.argv)
        self.assertNotIn("--overwrite", cmd.argv)
        self.assertEqual(Path(arg(cmd, "output-dir")), self.staging / "ui/run_000001/demo")
        self.assertEqual(cmd.env, {})
        self.assertEqual(shlex.split(cmd.bash), cmd.argv)
        self.assertIn("developer''s work", cmd.powershell)
        verify = self.commands.build("world_verify", {"map_dir": self.map_id})
        self.assertEqual(verify.argv[:5], cmd.argv[:4] + ["verify-map"])
        self.assertEqual(Path(arg(verify, "map-dir")), self.world)
        self.assertIn("--json-stdout", verify.argv)
        self.assertEqual(verify.finish('{"status":"ok"}', "", 0)["receipt"]["status"], "ok")

    def test_sampling_failure_finds_new_incomplete_batch(self):
        write(self.world / "difficulty_world.json", dict(options=make_plan(seed=42)["world"]))
        write(self.world / "routes/batch_000002/generation_report.json", {"failed_routes": 3})
        cmd = self.commands.build("difficulty", dict(reuse_world=True, map_dir=self.map_id))
        self.assertIsNone(cmd.finish("", "bad settings", 2)["batch_id"])
        report = write(self.world / "routes/batch_000003/generation_report.json", {"failed_routes": 1})
        result = cmd.finish("", "sampling failed", 2)
        self.assertEqual(result["batch_id"], report.relative_to(self.staging).as_posix())
        self.assertEqual(result["receipt"]["failed_routes"], 1)

    def test_reuse_gap_mode_keeps_obstacle_density(self):
        for level in ("easy", "medium", "hard"):
            with self.subTest(obstacle_difficulty=level):
                opts = make_plan(seed=42, obstacle_mode="gaps", overrides={"obstacle": level})["world"]
                write(self.world / "difficulty_world.json", dict(options=opts))
                cmd = self.commands.build("difficulty", dict(reuse_world=True, map_dir=self.map_id))
                self.assertEqual(arg(cmd, "obstacle-difficulty"), level)
                self.assertEqual(arg(cmd, "obstacle-mode"), "gaps")

    def test_route_bounds_show_implicit_values_without_adding_flags(self):
        fields = {f["key"]: f for f in catalog()["commands"]["route_gen"]["fields"]}
        cmd = self.commands.build("route_gen", dict(map_dir=self.map_id))
        for key in ("min_steps", "max_steps", "min_anchors", "max_anchors"):
            self.assertEqual(fields[key]["placeholder"], f"默认 {getattr(RouteConfig, key)}")
            self.assertNotIn(key, cmd.params)
            self.assertNotIn("--" + key.replace("_", "-"), cmd.argv)
        for bounds, message in [
            (dict(max_steps=100), "最少步数（默认 200）不能大于最多步数（100）"),
            (dict(min_anchors=129), "最少锚点（129）不能大于最多锚点（默认 128）"),
            (dict(min_steps=90, max_steps=80), "最少步数（90）不能大于最多步数（80）"),
        ]:
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, message):
                self.commands.preview("route_gen", dict(map_dir=self.map_id, **bounds))

    def test_route_report_and_instruction_revision(self):
        cmd = self.commands.build("route_gen", dict(map_dir=self.map_id, route_mode="detour",
                                                     required_obstacles=["jump", "bypass"], seed="9"))
        self.assertEqual(cmd.argv[:4], [sys.executable, "-B", "-m", "route_generation"])
        self.assertNotIn("--json-stdout", cmd.argv)
        self.assertEqual(arg(cmd, "route-mode"), "detour")
        i = cmd.argv.index("--required-obstacles")
        self.assertCountEqual(cmd.argv[i+1:i+3], ["jump", "bypass"])
        folder = self.world / "routes/batch_000002"
        write(folder / "generation_report.json", dict(generated_routes=1))
        new = write(folder / "routes.json", {"routes": []})
        (folder / ".complete").touch()
        result = cmd.finish("生成 1/1 条路线", "", 0)
        self.assertEqual(result["batch_id"], new.relative_to(self.staging).as_posix())
        self.assertEqual(result["receipt"]["generated_routes"], 1)
        args = dict(map_dir=self.map_id, batch_id=self.batch_id)
        gen = self.commands.build("instruction_gen", dict(args, mode="generate", granularity="natural"))
        self.assertEqual(gen.argv[:4], [sys.executable, "-B", "-m", "instruction"])
        self.assertEqual(self.world / arg(gen, "routes-path"), self.routes)
        self.assertNotIn("--verify-only", gen.argv)
        self.assertIn("--json-stdout", gen.argv)
        revision = write(self.folder / "instruction_versions/version_000001/instructions.json",
                         json.loads(self.prompt.read_bytes()))
        out = "progress\n" + json.dumps(dict(output_path=str(revision)), indent=2)
        row = gen.finish(out, "", 0)
        self.assertEqual(row["batch_id"], revision.relative_to(self.staging).as_posix())
        verify = self.commands.build("instruction_gen", dict(args, mode="verify", batch_id=row["batch_id"]))
        self.assertIn("--verify-only", verify.argv)
        self.assertEqual(self.world / arg(verify, "output-dir"), revision.parent)

    def test_capture_and_dataset(self):
        params = dict(map_dir=self.map_id, batch_id=self.batch_id, route_ids=["route_000001"],
                      variant_id=0, output="dataset", append=True, gpu_render=True, weather="rain")
        cmd = self.commands.build("capture", params)
        self.assertEqual(cmd.argv[:4], [sys.executable, "-B", "-m", "capture"])
        self.assertEqual(cmd.env["MINESTUDIO_GPU_RENDER"], "1")
        self.assertEqual(self.world / arg(cmd, "instructions-path"), self.prompt)
        self.assertEqual(self.world / arg(cmd, "routes-path"), self.routes)
        self.assertEqual(arg(cmd, "route-id"), "route_000001")
        self.assertEqual(arg(cmd, "variant-id"), "0")
        self.assertEqual(Path(arg(cmd, "output-dir")), self.dataset)
        self.assertIn("--append", cmd.argv)
        self.assertIn("--json-stdout", cmd.argv)
        self.assertEqual(cmd.finish('noise\n{"num_completed":1}\n', "", 0)["receipt"]["num_completed"], 1)
        verify = self.commands.build("dataset_tools", dict(mode="verify", dataset_id="dataset"))
        self.assertEqual(verify.argv, [sys.executable, "-B", "-m", "dataset_tools", "verify", str(self.dataset)])
        build = self.commands.build("dataset_tools", dict(mode="build", map_dirs=[self.map_id], output="new"))
        self.assertEqual(Path(arg(build, "map-dir")), self.world)
        self.assertEqual(Path(arg(build, "output-dir")).parent, self.staging / "captures")
        self.assertNotIn("--json-stdout", build.argv)
        for name in ["cap_000001", "cap_000002"]:
            write(self.staging / "captures" / name / "index.jsonl", self.index)
        sources = [d["id"] for d in self.commands.context()["datasets"] if d["id"] != "dataset"]
        merge = self.commands.build("dataset_tools", dict(mode="merge", dataset_ids=sources, output="new"))
        self.assertEqual(merge.argv[:5], verify.argv[:4] + ["merge"])
        self.assertNotIn("--append", merge.argv)
        self.assertEqual(Path(arg(merge, "output-dir")), self.staging / "captures/cap_000003")

    def test_evaluation_modes_and_receipt_precedence(self):
        params = dict(episode_id=self.episode, mode="mock_replay")
        replay = self.commands.build("api_eval", params.copy())
        self.assertEqual(replay.argv[:4], [sys.executable, "-B", "-m", "api_eval"])
        self.assertIn("--mock", replay.argv)
        self.assertIn("--replay", replay.argv)
        self.assertEqual(arg(replay, "max-calls"), "1")
        self.assertNotIn("--json-stdout", replay.argv)
        folder = Path(arg(replay, "out"))
        self.assertEqual(folder, self.runs / "ui" / ("eval_000001_" + self.episode))
        write(folder / "summary.json", dict(episode=self.episode, ending="replay", scored=False))
        result = replay.finish('simulator\n{"ending":"other"}', "", 0)
        self.assertEqual(result["receipt"]["ending"], "replay")
        self.assertEqual(result["run_id"], folder.relative_to(self.runs).as_posix())
        sim = self.commands.build("api_eval", dict(params, mode="mock_sim", max_calls=9))
        self.assertEqual(arg(sim, "max-calls"), "9")
        self.assertIn("--mock", sim.argv)
        self.assertNotIn("--replay", sim.argv)
        self.assertNotEqual(arg(sim, "out"), str(folder))
        # A previous job may still own a removed target, even with different casing on Windows.
        name = "MyEval" if os.name == "nt" else "myeval"
        with self.assertRaises(ValueError):
            self.commands.build("api_eval", dict(params, output_name="myeval"),
                                reserved=[str(self.runs / "ui" / name)])

    def test_secret_is_ephemeral_and_masked_in_both_streams(self):
        token = "ephemeral-secret-505"
        url = "http://127.0.0.1:8888/v1/chat/completions"
        params = dict(episode_id=self.episode, mode="online", model="vision", memory="semantic",
                      api_url=url, api_key=token)
        runner = Runner(self.staging)
        with patch("subprocess.Popen") as popen:
            preview = self.commands.preview("api_eval", params.copy())
            popen.assert_not_called()
        self.assertNotIn(token, json.dumps(preview))
        self.assertIn("'" + url + "'", preview["powershell"])
        self.assertIn("MCVLN_API_URL -ceq", preview["powershell"])
        self.assertIn('${MCVLN_API_URL-}', preview["bash"])
        self.assertFalse((self.runs / "ui").exists())
        seen = {}

        def child(argv, *, env, shell, **kwargs):
            seen.update(argv=argv, shell=shell, key=env.get("MCVLN_API_KEY"), url=env.get("MCVLN_API_URL"))
            out = Path(argv[argv.index("--out") + 1])
            write(out / "summary.json", dict(episode=self.episode, ending="stop"))
            return subprocess.CompletedProcess(argv, 0, token + "\n", "error " + token + "\n")

        with patch("subprocess.Popen", side_effect=child):
            job = self.commands.start(runner, "api_eval", params)
            deadline = time.monotonic() + 5
            while runner.status()["state"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(runner.status()["state"], "succeeded", runner.status())
        self.assertNotIn("api_key", params)
        self.assertEqual(seen["key"], token)
        self.assertEqual(seen["url"], url)
        self.assertFalse(seen["shell"])
        self.assertNotIn("--mock", seen["argv"])
        self.assertIn("--memory", seen["argv"])
        self.assertNotIn(token, json.dumps([job, runner.list(), runner.logs(job["id"]), seen["argv"]]))
        for file in self.staging.rglob("*"):
            if file.is_file():
                self.assertNotIn(token.encode(), file.read_bytes())

    def test_missing_online_endpoint_explains_both_configuration_options(self):
        params = dict(episode_id=self.episode, mode="online", model="vision")
        message = "请填写视觉模型接口，或在启动服务前配置 MCVLN_API_URL"
        with patch.dict(os.environ):
            os.environ.pop("MCVLN_API_URL", None)
            with self.assertRaisesRegex(ValueError, message):
                self.commands.preview("api_eval", params)
            os.environ["MCVLN_API_URL"] = "  "
            self.assertFalse(catalog()["has_api_url"])
            with self.assertRaisesRegex(ValueError, message):
                self.commands.build("api_eval", dict(params, api_url=""), launching=True)
            os.environ["MCVLN_API_URL"] = "http://localhost/chat/completions"
            self.commands.preview("api_eval", dict(params, api_url=""))

    def test_credentials_are_scoped_to_the_configured_endpoint(self):
        env = dict(MCVLN_API_URL="https://first.invalid/chat/completions", MCVLN_API_KEY="server-secret")
        params = dict(episode_id=self.episode, mode="online", model="vision")
        with patch.dict(os.environ, env):
            direct = self.commands.build("api_eval", params, launching=True)
            self.assertEqual(direct.env["MCVLN_API_KEY"], env["MCVLN_API_KEY"])
            self.assertNotIn(env["MCVLN_API_KEY"], direct.command)
            with self.assertRaises(ValueError):
                self.commands.build("api_eval", dict(params, api_url="https://second.invalid/chat/completions"),
                                    launching=True)
            local = self.commands.build("api_eval", dict(params, api_url="http://localhost/chat/completions"),
                                        launching=True)
            self.assertNotIn("MCVLN_API_KEY", local.env)

    def test_invalid_index_does_not_block_the_verification_tool(self):
        (self.dataset / "index.jsonl").write_text("partial row", encoding="utf8")
        context = self.commands.context()
        self.assertTrue(context["index_error"])
        self.assertEqual(context["episodes"], [])
        verify = self.commands.preview("dataset_tools", dict(mode="verify", dataset_id="dataset"))
        self.assertIn("dataset_tools verify", verify["bash"])

    def test_unittest_scopes_and_stderr_result(self):
        cmd = self.commands.build("unittest", dict(target="world_generation", pattern="test_*",
                                                   verbose=True, failfast=True))
        self.assertEqual(cmd.cwd, Path(__file__).resolve().parents[1] / "world_generation")
        self.assertEqual(cmd.argv[:5], [sys.executable, "-B", "-m", "unittest", "discover"])
        self.assertCountEqual(cmd.argv[5:], ["-s", "generation/tests", "-t", ".", "-k", "test_*", "-v", "-f"])
        receipt = cmd.finish("", "Ran 57 tests in 0.123s\n\nOK\n", 0)["receipt"]
        self.assertEqual(receipt, dict(tests=57, elapsed=0.123, status="OK"))

    def test_reject_unlisted_targets_and_unsafe_values(self):
        for command, params in [
            ("unknown", {}), ("difficulty", dict(extra_argv=["--reuse-world"])),
            ("difficulty", dict(ordinal_mode="on", ordinal_template="--reuse-world")),
            ("difficulty", dict(seed=str(2**63))), ("difficulty", dict(num_routes=True)),
            ("difficulty", dict(num_variants=[])),
            ("world_gen", dict(output_name="../maps")), ("world_gen", dict(building_count=61)),
            ("world_gen", dict(button_side="left")),
            ("api_eval", dict(mode="", episode_id=self.episode)),
            ("route_gen", dict(map_dir=self.map_id, max_steps=100)),
            ("route_gen", dict(map_dir=self.map_id, max_anchors=2)),
            ("world_verify", dict(map_dir="../worlds")), ("route_gen", dict(map_dir=str(self.dataset.parent))),
            ("instruction_gen", dict(mode="verify", map_dir=self.map_id, batch_id="../instructions.json")),
            ("capture", dict(batch_id=self.batch_id, map_dir=self.map_id, route_ids=["missing"])),
            ("dataset_tools", dict(mode="verify", dataset_id="../outside")),
            ("api_eval", dict(mode="mock_replay", episode_id=self.episode, output_name="../outside")),
            ("unittest", dict(target="../dev_ui")), ("unittest", dict(pattern="abc;echo")),
        ]:
            with self.subTest(command=command, params=params), self.assertRaises(ValueError):
                self.commands.build(command, params)
        for url in ["http://remote.invalid/chat/completions", "https://host/other",
                    "https://host/chat/completions?token=secret"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.commands.build("api_eval", dict(mode="online", model="vision",
                                                    api_url=url, episode_id=self.episode))

    def test_linked_map_is_not_a_command_target(self):
        alias = self.staging / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.world), str(alias))
        else:
            alias.symlink_to(self.world, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.commands.build("route_gen", dict(map_dir="alias"))
