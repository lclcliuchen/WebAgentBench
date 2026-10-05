import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from test_miniwob_comparison import _case, _run

from webagentbench import (
    MiniWoBQualityCriteria,
    assess_miniwob_quality,
    verify_miniwob_quality,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint


def _criteria(overall=None, tasks=None):
    return {
        "schema_version": 1,
        "overall": overall if overall is not None else {"min_matched_cases": 2},
        "tasks": tasks if tasks is not None else {},
    }


class MiniWoBQualityCriteriaTests(unittest.TestCase):
    def test_load_normalizes_order_and_preserves_the_requirements_id(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "criteria.json"
        original = _criteria(
            {"max_success_regressions": 0, "min_matched_cases": 4, "min_matched_seeds": 2},
            {"enter-text": {"min_matched_cases": 1}, "click-button": {"min_matched_cases": 2}},
        )
        path.write_text(json.dumps(original))
        criteria = MiniWoBQualityCriteria.load(path)
        self.assertEqual(criteria.to_dict(), original)
        self.assertEqual(list(criteria.to_dict()["tasks"]), ["click-button", "enter-text"])
        self.assertEqual(criteria.id, MiniWoBQualityCriteria.from_dict(criteria.to_dict()).id)

    def test_rejects_unknown_limits_task_names_and_missing_coverage_floors(self):
        examples = (
            (_criteria({"max_reward_regressions": 0}), "need min_matched_cases"),
            (_criteria({"min_matched_cases": 0}), "must be from 1 to 256"),
            (_criteria({"min_matched_cases": True}), "must be from 1 to 256"),
            (_criteria({"min_matched_cases": 1, "max_excluded_rows": 0.0}), "must be from 0"),
            (_criteria({"min_matched_cases": 1, "min_observations": 2}), "Unknown MiniWoB"),
            (_criteria(tasks={"arbitrary": {"min_matched_cases": 2}}), "recognized official tasks"),
            (
                _criteria(tasks={"enter-text": {"max_reward_regressions": 0}}),
                "need min_matched_cases",
            ),
        )
        for document, message in examples:
            with self.subTest(document=document), self.assertRaisesRegex(ValueError, message):
                MiniWoBQualityCriteria.from_dict(document)


class MiniWoBQualityAssessmentTests(unittest.TestCase):
    def test_per_task_regression_is_visible_under_an_overall_allowance(self):
        baseline = _run("before", _case("button", 1, -1), _case("link", 2, task="click-link"))
        candidate = _run("after", _case("button", 1), _case("link", 2, -1, task="click-link"))
        criteria = MiniWoBQualityCriteria.from_dict(
            _criteria(
                {
                    "min_matched_cases": 2,
                    "min_matched_seeds": 2,
                    "min_candidate_successes": 1,
                    "max_success_regressions": 1,
                    "max_reward_regressions": 1,
                },
                {"click-link": {"min_matched_cases": 1, "max_success_regressions": 0}},
            )
        )
        result = assess_miniwob_quality(criteria, *baseline, *candidate)
        self.assertFalse(result["passed"])
        self.assertTrue(result["overall"]["passed"])
        self.assertEqual(result["overall"]["checks"]["max_reward_regressions"]["observed"], 1)
        self.assertEqual(
            result["tasks"]["click-link"]["checks"]["max_success_regressions"],
            {"threshold": 0, "observed": 1, "passed": False},
        )

    def test_pending_cases_and_absent_required_tasks_cannot_satisfy_coverage(self):
        available, pending = _case("recorded", 1), _case("pending", 2)
        planned, _ = _run("planned", available, pending)
        _, partial = _run("planned", available)
        criteria = MiniWoBQualityCriteria.from_dict(
            _criteria(
                {"min_matched_cases": 1, "max_excluded_rows": 0},
                {"enter-text": {"min_matched_cases": 1}},
            )
        )
        result = assess_miniwob_quality(
            criteria, planned, partial, planned, partial, allow_partial=True
        )
        self.assertFalse(result["passed"])
        self.assertEqual(result["overall"]["coverage"]["exclusion_reasons"], {"both_pending": 1})
        self.assertEqual(result["overall"]["checks"]["max_excluded_rows"]["observed"], 1)
        self.assertIsNone(result["tasks"]["enter-text"]["coverage"])
        self.assertFalse(result["tasks"]["enter-text"]["checks"]["min_matched_cases"]["passed"])

    def test_reverification_rejects_rehashed_results_and_changed_requirements(self):
        baseline = _run("before", _case("button", 1, -1))
        candidate = _run("after", _case("button", 1))
        criteria = MiniWoBQualityCriteria.from_dict(
            _criteria({"min_matched_cases": 1, "max_success_regressions": 0})
        )
        measurement = assess_miniwob_quality(criteria, *baseline, *candidate)
        receipt = verify_miniwob_quality(criteria, *baseline, *candidate, measurement)
        self.assertTrue(receipt["passed"])
        self.assertEqual(receipt["assessment_id"], measurement["assessment_id"])
        different = MiniWoBQualityCriteria.from_dict(_criteria({"min_matched_cases": 1}))
        with self.assertRaisesRegex(ValueError, "differs from its criteria and verified runs"):
            verify_miniwob_quality(different, *baseline, *candidate, measurement)
        forged = dict(measurement, passed=False)
        forged.pop("assessment_id")
        forged["assessment_id"] = fingerprint(forged)
        with self.assertRaisesRegex(ValueError, "differs from its criteria and verified runs"):
            verify_miniwob_quality(criteria, *baseline, *candidate, forged)

    def test_diagnostics_retain_specific_regressions_and_exclusions(self):
        baseline = _run(
            "before", _case("raw", 1), _case("reset", 2), _case("both", 3), _case("unchanged", 4)
        )
        candidate = _run(
            "after",
            _case("raw", 1, 0.5),
            _case("reset", 2, labels=("A", "Other")),
            _case("both", 3, -1),
            _case("unchanged", 4),
        )
        criteria = MiniWoBQualityCriteria.from_dict(_criteria({"min_matched_cases": 3}))
        detailed = assess_miniwob_quality(criteria, *baseline, *candidate, details=True)
        self.assertTrue(detailed["passed"])
        self.assertEqual(
            [
                (row["candidate"]["case_id"], row["diagnostic"])
                for row in detailed["case_diagnostics"]
            ],
            [
                ("raw", "raw_reward_regression"),
                ("reset", "excluded"),
                ("both", "success_regression"),
            ],
        )
        receipt = verify_miniwob_quality(criteria, *baseline, *candidate, detailed)
        self.assertEqual(receipt["assessment_id"], detailed["assessment_id"])

    def test_cli_enforcement_returns_a_status_and_keeps_the_verifiable_report(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        criteria = root / "criteria.json"
        criteria.write_text(
            json.dumps(_criteria({"min_matched_cases": 1, "max_success_regressions": 0}))
        )
        baseline = _run("before", _case("button", 1))
        candidate = _run("after", _case("button", 1, -1))
        arguments = [str(criteria)]
        for name, (suite, trace) in (("baseline", baseline), ("candidate", candidate)):
            suite_path, trace_path = root / f"{name}-suite.json", root / f"{name}-trace.json"
            suite_path.write_text(json.dumps(suite.to_dict()))
            trace_path.write_text(json.dumps(trace))
            arguments.extend((str(suite_path), str(trace_path)))
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                ["benchmark", "miniwob-assess-quality", *arguments, "--details", "--enforce"]
            )
        self.assertEqual(code, 1)
        report = root / "assessment.json"
        report.write_text(stdout.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            code = main(["benchmark", "miniwob-verify-quality", *arguments, str(report)])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(stdout.getvalue())["passed"])
