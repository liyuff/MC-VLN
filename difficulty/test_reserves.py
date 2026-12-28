"""Explicit seed fallback must preserve the target distribution and the first failure."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .__main__ import main
from .pipeline import InsufficientRoutes
from .profiles import make_plan
from .reserves import generate_with_reserves


def shortfall(folder, plan):
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps({"spec": {"style": "snowy"}}))
    report = dict(generated_routes=0, requested_routes=plan["route"]["num_routes"],
                  failure_reasons={"no_visible_ordinal": 50})
    path = folder / "generation_report.json"
    path.write_text(json.dumps(report))
    raise InsufficientRoutes(path, report)


class ReserveSeedTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "series"
        self.args = ["--map-dir", str(self.root), "--seed", "91604", "--difficulty", "easy",
                     "--ordinal-mode", "on", "--num-routes", "5", "--num-variants", "2"]

    def test_cli_previews_without_writes_and_preserves_the_single_world_default(self):
        output = StringIO()
        with redirect_stdout(output):
            main(self.args + ["--plan-only", "--reserve-seeds", "91624", "91644"])
        plan = json.loads(output.getvalue())
        self.assertEqual(plan.pop("reserve_seeds"), [91624, 91644])
        self.assertEqual(plan, json.loads(json.dumps(make_plan("easy", seed=91604, num_routes=5,
                                                               ordinal_mode="on", num_variants=2))))
        self.assertFalse(self.root.exists())
        with patch("difficulty.__main__.generate", return_value={}) as generate, redirect_stdout(StringIO()):
            main(self.args + ["--json-stdout"])
        self.assertEqual(generate.call_args.args[0], self.root)

    def test_cli_rejects_incompatible_or_unreplayable_seeds(self):
        for bad in (["91604"], ["5", "5"], ["7", "--reuse-world"], [str(2**63)]):
            with self.subTest(bad=bad), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main(self.args + ["--reserve-seeds"] + bad)
        self.assertFalse(self.root.exists())

    def test_retries_only_shortfalls_and_inherits_style_but_keeps_seed_overrides(self):
        def draw(folder, plan):
            if plan["world"]["seed"] == 91604:
                shortfall(folder, plan)
            return dict(report_path=str(folder / "report.json"), num_routes=5)

        output = StringIO()
        with patch("difficulty.reserves.generate", side_effect=draw) as generate, redirect_stdout(output):
            main(self.args + ["--reserve-seeds", "91624", "91644", "--route-seed", "11",
                              "--instruction-seed", "22", "--json-stdout"])
        self.assertEqual(generate.call_count, 2)
        first, second = (call.args[1] for call in generate.call_args_list)
        self.assertNotIn("style", first["world"])
        self.assertEqual(second["world"], dict(first["world"], style="snowy", seed=91624))
        self.assertEqual(second["route"], first["route"])
        self.assertEqual(second["instruction"], first["instruction"])
        log = json.loads(Path(json.loads(output.getvalue())["selection_path"]).read_bytes())
        self.assertEqual(log["selected"], "map_91624")
        self.assertEqual([a["status"] for a in log["attempts"]], ["shortfall", "complete"])
        self.assertEqual(log["attempts"][0]["failure_reasons"], {"no_visible_ordinal": 50})
        for attempt in log["attempts"]:
            self.assertEqual((attempt["route_seed"], attempt["instruction_seed"]), (11, 22))
        self.assertTrue((self.root / log["attempts"][0]["report"]).is_file())

    def test_all_short_and_failed_attempts_cannot_be_overwritten(self):
        plans = [make_plan(seed=i, style="snowy") for i in (0, -2)]
        with patch("difficulty.reserves.generate", side_effect=shortfall), self.assertRaisesRegex(
                ValueError, "No complete route batch"):
            generate_with_reserves(self.root, plans)
        saved = json.loads((self.root / "selection.json").read_bytes())
        self.assertIsNone(saved["selected"])
        self.assertEqual([a["seed"] for a in saved["attempts"]], [0, -2])
        self.assertFalse(list(self.root.rglob(".complete")))
        with self.assertRaises(FileExistsError):
            generate_with_reserves(self.root, plans)

    def test_invalid_configuration_and_other_errors_do_not_use_more_seeds(self):
        first, second = make_plan(seed=1), make_plan(seed=2)
        changed = deepcopy(second)
        changed["route"]["num_routes"] += 1
        for plans in ([], [first, first], [first, changed]):
            with self.assertRaises(ValueError):
                generate_with_reserves(self.root, plans)
        self.assertFalse(self.root.exists())
        for exc in (PermissionError("read only"), ValueError("inconsistent map"), RuntimeError("failure")):
            with patch("difficulty.reserves.generate", side_effect=exc) as generate, self.assertRaises(type(exc)):
                generate_with_reserves(self.root, [first, second])
            generate.assert_called_once()
