import os
import unittest
from pathlib import Path

from agentlab import (
    BenchmarkDataset,
    BrowserGymSuite,
    BrowserPlan,
    run_browsergym_suite,
)

_FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "browsergym" / "keyboard"


class BrowserGymKeyboardTests(unittest.TestCase):
    def test_keyboard_fixture_hashes_and_typed_scripts_match_the_plan(self):
        dataset = BenchmarkDataset.load(_FIXTURE / "dataset.json")
        plan = BrowserPlan.load(_FIXTURE / "plan.json")
        suite = BrowserGymSuite.load(_FIXTURE / "suite.json")
        suite.require_plan(plan)
        plan.require_dataset(dataset)
        self.assertEqual(len(suite.cases), 5)
        self.assertEqual({case.seed for case in suite.cases}, {42, 43})

    @unittest.skipUnless(os.environ.get("AGENTLAB_TEST_BROWSERGYM") == "1", "requires BrowserGym")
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
