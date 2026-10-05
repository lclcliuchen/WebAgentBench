import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path

from test_browsergym import _cutoff_trace
from test_browsergym_comparison import _reframe, _terminal_trace

from webagentbench import (
    BrowserGymQualityCriteria,
    BrowserGymSuite,
    assess_browsergym_quality,
    verify_browsergym_quality,
)
from webagentbench.browsergym import _binding
from webagentbench.cli import main
from webagentbench.model import fingerprint


def _criteria(overall=None, tasks=None):
    return {
        "schema_version": 1,
        "overall": overall if overall is not None else {"min_matched_cases": 1},
        "tasks": tasks if tasks is not None else {},
    }


class BrowserGymQualityCriteriaTests(unittest.TestCase):
    def test_criteria_preserve_native_dataset_and_action_requirements(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "criteria.json"
        expected = _criteria(
            {"min_matched_cases": 10, "max_dataset_regressions": 0, "min_candidate_successes": 8},
            {"returns": {"min_matched_cases": 2, "max_added_actions": 0}},
        )
        path.write_text(json.dumps(expected))
        loaded = BrowserGymQualityCriteria.load(path)
        self.assertEqual(loaded.to_dict(), expected)
        self.assertEqual(loaded.id, BrowserGymQualityCriteria.from_dict(expected).id)

    def test_rejects_invalid_task_names_and_inapplicable_criteria(self):
        for document, message in (
            (_criteria(tasks={"": {"min_matched_cases": 1}}), "nonempty task identifiers"),
            (_criteria({"min_matched_cases": 33}), "must be from 1 to 32"),
            (
                _criteria({"min_matched_cases": 1, "max_reward_regressions": 0}),
                "Unknown BrowserGym",
            ),
            (_criteria(tasks={"stock": {"max_added_actions": 0}}), "need min_matched_cases"),
        ):
            with self.subTest(document=document), self.assertRaisesRegex(ValueError, message):
                BrowserGymQualityCriteria.from_dict(document)


class BrowserGymQualityAssessmentTests(unittest.TestCase):
    def test_verified_native_success_and_dataset_grade_have_independent_requirements(self):
        baseline = _terminal_trace(accepted=True)
        changed_grade = _terminal_trace(accepted=True, receipt="wrong-receipt")
        criteria = BrowserGymQualityCriteria.from_dict(
            _criteria(
                {
                    "min_matched_cases": 1,
                    "min_candidate_successes": 1,
                    "max_success_regressions": 0,
                    "min_candidate_dataset_successes": 1,
                    "max_dataset_regressions": 0,
                }
            )
        )
        unchanged = assess_browsergym_quality(criteria, baseline, baseline)
        self.assertTrue(unchanged["passed"])
        report = assess_browsergym_quality(criteria, baseline, changed_grade, details=True)
        self.assertFalse(report["passed"])
        checks = report["overall"]["checks"]
        self.assertTrue(checks["min_candidate_successes"]["passed"])
        self.assertFalse(checks["min_candidate_dataset_successes"]["passed"])
        self.assertEqual(checks["max_dataset_regressions"]["observed"], 1)
        self.assertEqual(report["case_diagnostics"][0]["diagnostics"], ["dataset_regression"])

    def test_changed_contract_and_missing_task_fail_their_coverage_requirements(self):
        baseline = _cutoff_trace()
        shorter = replace(baseline.suite.cases[0], timeout_ms=2_000)
        row = {**baseline.to_dict()["cases"][0], **_binding(shorter)}
        candidate = _reframe(baseline, (shorter,), [row])
        criteria = BrowserGymQualityCriteria.from_dict(
            _criteria(
                {"min_matched_cases": 1, "max_excluded_rows": 0},
                {"stock": {"min_matched_cases": 1}, "routing": {"min_matched_cases": 1}},
            )
        )
        report = assess_browsergym_quality(criteria, baseline, candidate, details=True)
        self.assertFalse(report["passed"])
        self.assertEqual(
            report["tasks"]["stock"]["coverage"]["exclusion_reasons"], {"case_contract_changed": 1}
        )
        self.assertIsNone(report["tasks"]["routing"]["coverage"])
        self.assertEqual(report["case_diagnostics"][0]["diagnostics"], ["excluded"])

    def test_verified_receipt_requires_the_original_criteria_and_archives(self):
        baseline = _terminal_trace(accepted=True)
        variant = _terminal_trace(accepted=False)
        rules = BrowserGymQualityCriteria.from_dict(
            _criteria({"min_matched_cases": 1, "max_success_regressions": 0})
        )
        report = assess_browsergym_quality(rules, baseline, variant, details=True)
        receipt = verify_browsergym_quality(rules, baseline, variant, report)
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["assessment_id"], report["assessment_id"])
        with self.assertRaisesRegex(ValueError, "differs from its criteria and verified traces"):
            verify_browsergym_quality(rules, variant, baseline, report)
        forged = dict(report, case_diagnostics=[])
        forged.pop("assessment_id")
        forged["assessment_id"] = fingerprint(forged)
        with self.assertRaisesRegex(ValueError, "differs from its criteria and verified traces"):
            verify_browsergym_quality(rules, baseline, variant, forged)

    def test_planned_suite_counts_cases_missing_from_both_archives(self):
        recorded = _cutoff_trace()
        case = recorded.suite.cases[0]
        planned = BrowserGymSuite(recorded.plan.id, (case, replace(case, case_id="pending")))
        rules = BrowserGymQualityCriteria.from_dict(
            _criteria({"min_matched_cases": 1, "max_excluded_rows": 0})
        )
        self.assertTrue(assess_browsergym_quality(rules, recorded, recorded)["passed"])
        report = assess_browsergym_quality(
            rules, recorded, recorded, planned_suite=planned, details=True
        )
        self.assertFalse(report["passed"])
        self.assertEqual(report["planned_suite_id"], planned.id)
        self.assertEqual(report["overall"]["coverage"]["exclusion_reasons"], {"both_pending": 1})
        self.assertEqual(report["case_diagnostics"][0]["case_id"], "pending")
        receipt = verify_browsergym_quality(
            rules, recorded, recorded, report, planned_suite=planned
        )
        self.assertEqual(receipt["assessment_id"], report["assessment_id"])

    def test_planned_contract_rejects_budget_changes_and_allows_policy_changes(self):
        accepted, incorrect = _terminal_trace(accepted=True), _terminal_trace(accepted=False)
        rules = BrowserGymQualityCriteria.from_dict(_criteria())
        assessment = assess_browsergym_quality(
            rules, accepted, incorrect, planned_suite=accepted.suite
        )
        self.assertTrue(assessment["passed"])
        case = replace(accepted.suite.cases[0], timeout_ms=2_000)
        wrong_budget = BrowserGymSuite(accepted.plan.id, (case,))
        with self.assertRaisesRegex(ValueError, "differs from its planned contract"):
            assess_browsergym_quality(rules, accepted, incorrect, planned_suite=wrong_budget)

    def test_cli_enforces_the_dataset_requirement_and_verifies_the_recorded_failure(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        baseline, candidate = _terminal_trace(accepted=True), _terminal_trace(accepted=False)
        first, second = directory / "first.json", directory / "second.json"
        baseline.save(first)
        candidate.save(second)
        criteria = directory / "criteria.json"
        criteria.write_text(
            json.dumps(_criteria({"min_matched_cases": 1, "max_dataset_regressions": 0}))
        )
        plan = directory / "planned.json"
        plan.write_text(json.dumps(baseline.suite.to_dict()))
        sources = [str(criteria), str(first), str(second), "--suite", str(plan)]
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                ["benchmark", "browsergym-assess-quality", *sources, "--enforce", "--details"]
            )
        self.assertEqual(code, 1)
        stored = directory / "report.json"
        stored.write_text(stdout.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            code = main(["benchmark", "browsergym-verify-quality", *sources, str(stored)])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(stdout.getvalue())["passed"])
