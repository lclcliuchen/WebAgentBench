import unittest

from test_browsergym_model_comparison import _model_run_fixture, _suite_cases

from agentlab import diagnose_browsergym_model_runs, verify_browsergym_model_diagnostics
from agentlab.browsergym_model_diagnostics import _first_difference
from agentlab.model import fingerprint


class BrowserGymModelDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = _model_run_fixture("baseline", *_suite_cases("baseline"))
        cls.candidate = _model_run_fixture("candidate", *_suite_cases("candidate"))

    def test_reports_first_action_and_preserves_unmatched_case_reasons(self):
        report = diagnose_browsergym_model_runs(self.baseline, self.candidate)
        self.assertEqual(
            report["coverage"],
            {
                "selected_cases": 5,
                "matched_cases": 2,
                "differing_cases": 1,
                "same_behavior_cases": 1,
                "exclusion_reasons": {
                    "baseline_unplanned": 1,
                    "candidate_unplanned": 1,
                    "case_contract_changed": 1,
                },
                "first_difference_reasons": {"action_changed": 1},
            },
        )
        rows = {row["case_id"]: row for row in report["cases"]}
        changed = rows["shipment-121"]
        self.assertEqual(changed["common_prefix_calls"], 0)
        first = changed["first_difference"]
        self.assertEqual((first["step"], first["reason"]), (0, "action_changed"))
        self.assertEqual(first["baseline"]["observation_id"], first["candidate"]["observation_id"])
        self.assertEqual(first["baseline"]["action_id"], "select-west")
        self.assertEqual(first["candidate"]["action_id"], "select-east")
        self.assertEqual(rows["shipment-122"]["common_prefix_calls"], 3)
        self.assertIsNone(rows["shipment-122"]["first_difference"])
        self.assertEqual(rows["shipment-123"]["seeds"], {"baseline": 123, "candidate": 127})
        self.assertIsNone(rows["shipment-123"]["common_prefix_calls"])

    def test_case_selection_and_saved_report_bind_exact_call_evidence(self):
        report = diagnose_browsergym_model_runs(
            self.baseline, self.candidate, case_id="shipment-121"
        )
        self.assertEqual(report["coverage"]["selected_cases"], 1)
        self.assertEqual(
            verify_browsergym_model_diagnostics(self.baseline, self.candidate, report)[
                "diagnostics_id"
            ],
            report["diagnostics_id"],
        )
        report["cases"][0]["first_difference"]["baseline"]["action_id"] = "select-east"
        report.pop("diagnostics_id")
        report["diagnostics_id"] = fingerprint(report)
        with self.assertRaisesRegex(ValueError, "differ from recomputed"):
            verify_browsergym_model_diagnostics(self.baseline, self.candidate, report)
        with self.assertRaisesRegex(ValueError, "no planned case"):
            diagnose_browsergym_model_runs(self.baseline, self.candidate, case_id="unknown")

    def test_prefix_compares_native_transitions_and_model_stops(self):
        call = {"action_id": "select-east", "transition": {"observation_id": "after"}}
        changed = {**call, "transition": {"observation_id": "different"}}
        stops = {"baseline": "terminated", "candidate": "terminated"}
        count, first = _first_difference([call, call], [call, changed], stops)
        self.assertEqual((count, first["step"], first["reason"]), (1, 1, "transition_changed"))
        count, first = _first_difference([call], [], stops)
        self.assertEqual((count, first["step"], first["reason"]), (0, 0, "call_presence_changed"))
        count, first = _first_difference(
            [call], [call], {"baseline": "case_call_budget", "candidate": "total_call_budget"}
        )
        self.assertEqual((count, first["step"], first["reason"]), (1, 1, "stop_changed"))
