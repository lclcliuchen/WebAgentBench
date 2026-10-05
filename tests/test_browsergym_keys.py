import os
import unittest
from pathlib import Path
from time import sleep
from unittest.mock import patch

from webagentbench import (
    BenchmarkDataset,
    BrowserGymSuite,
    BrowserPlan,
    replay_browsergym_trace,
    run_browsergym_suite,
)
from webagentbench.browsergym_runtime import _environment_type

_FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "browsergym" / "keyboard"


class BrowserGymKeyboardTests(unittest.TestCase):
    def test_screenshot_caret_is_part_of_a_case_contract_only_when_declared(self):
        suite = BrowserGymSuite.load(_FIXTURE / "suite.json")
        document = suite.to_dict()
        self.assertNotIn("screenshot_caret", document["cases"][0])
        document["cases"][0]["screenshot_caret"] = "hide"
        configured = BrowserGymSuite.from_dict(document)
        self.assertEqual(configured.to_dict(), document)
        self.assertNotEqual(configured.id, suite.id)
        for unsupported in (None, True, "show"):
            with self.subTest(caret=unsupported):
                document["cases"][0]["screenshot_caret"] = unsupported
                with self.assertRaisesRegex(ValueError, "screenshot_caret must be 'hide'"):
                    BrowserGymSuite.from_dict(document)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "requires BrowserGym")
    def test_hidden_caret_keeps_the_native_frame_across_the_blink_interval(self):
        dataset = BenchmarkDataset.load(_FIXTURE / "dataset.json")
        plan = BrowserPlan.load(_FIXTURE / "plan.json")
        document = BrowserGymSuite.load(_FIXTURE / "suite.json").to_dict()
        case = next(row for row in document["cases"] if row["id"] == "typing-cutoff")
        document["cases"] = [{**case, "screenshot_caret": "hide"}]
        suite = BrowserGymSuite.from_dict(document)
        original = run_browsergym_suite(dataset, plan, suite)
        environment = _environment_type()
        capture = environment._get_obs

        def delayed(instance):
            reference = instance.page.get_by_test_id("reference")
            self.assertEqual(
                reference.evaluate("(input) => getComputedStyle(input).caretColor"),
                "rgba(0, 0, 0, 0)",
            )
            if reference.input_value():
                sleep(0.56)
            return capture(instance)

        with patch.object(environment, "_get_obs", delayed):
            rerun = run_browsergym_suite(dataset, plan, suite)
        self.assertEqual(rerun.id, original.id)
        recorded = rerun.to_dict()["cases"][0]
        self.assertEqual(recorded["screenshot_caret"], "hide")
        final = recorded["steps"][-1]
        self.assertEqual(
            (final["reward"], final["terminated"], final["truncated"]), (0.0, False, True)
        )
        self.assertEqual(final["observation"]["values"]["reference"], "143")
        self.assertEqual(replay_browsergym_trace(rerun)["trace_id"], original.id)

    def test_keyboard_fixture_hashes_and_typed_scripts_match_the_plan(self):
        dataset = BenchmarkDataset.load(_FIXTURE / "dataset.json")
        plan = BrowserPlan.load(_FIXTURE / "plan.json")
        suite = BrowserGymSuite.load(_FIXTURE / "suite.json")
        suite.require_plan(plan)
        plan.require_dataset(dataset)
        self.assertEqual(len(suite.cases), 5)
        self.assertEqual({case.seed for case in suite.cases}, {42, 43})

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "requires BrowserGym")
    def test_real_enter_escape_and_step_cutoff_preserve_native_termination_flags(self):
        dataset = BenchmarkDataset.load(_FIXTURE / "dataset.json")
        plan = BrowserPlan.load(_FIXTURE / "plan.json")
        suite = BrowserGymSuite.load(_FIXTURE / "suite.json")
        trace = run_browsergym_suite(dataset, plan, suite)
        cases = {row["id"]: row for row in trace.to_dict()["cases"]}
        self.assertEqual(
            [
                cases[name]["reset"]["values"]["requested"]
                for name in ("enter-accepts", "enter-at-limit")
            ],
            ["142", "143"],
        )
        for name, outcome in {
            "enter-accepts": (1.0, True, False, "exception-recorded", 1),
            "enter-at-limit": (1.0, True, True, "exception-recorded", 1),
            "escape-cancels": (0.0, True, False, "entry-cancelled", 0),
            "enter-rejects": (0.0, True, False, "reference-mismatch", 1),
            "typing-cutoff": (0.0, False, True, "pending", 0),
        }.items():
            with self.subTest(case=name):
                case = cases[name]
                self.assertEqual(case["reset"]["values"]["submissions"], 0)
                last = case["steps"][-1]
                values = last["observation"]["values"]
                self.assertEqual(
                    (
                        last["reward"],
                        last["terminated"],
                        last["truncated"],
                        values["receipt"],
                        values["submissions"],
                    ),
                    outcome,
                )
