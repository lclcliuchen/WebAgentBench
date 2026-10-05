import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path

from test_browsergym import _cutoff_trace, _inputs

from webagentbench import (
    BrowserGymSuite,
    compare_browsergym_traces,
    verify_browsergym_comparison,
)
from webagentbench.browsergym import _binding, _identity
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


def _reframe(trace, cases, rows):
    suite = BrowserGymSuite(trace.plan.id, tuple(cases))
    runtime = trace.to_dict()["runtime"]
    report = _identity(trace.dataset, trace.plan, suite, runtime, rows)
    return replace(trace, suite=suite, _report=json_text(report))


def _terminal_trace(*, accepted, receipt="stock-recorded"):
    trace = _cutoff_trace()
    case = _inputs()[2].cases[1]
    row = trace.to_dict()["cases"][0]
    if not accepted:
        case = replace(case, script=("record",))
    steps = row["steps"] if accepted else []
    if accepted:
        steps[-1]["truncated"] = False
        third = json.loads(json_text(steps[-1]))
        third["observation"]["values"]["count"] = 3
        steps.append(third)
    final = json.loads(json_text(steps[-1]["observation"] if accepted else row["reset"]))
    final["values"].update(state="accepted" if accepted else "wrong", receipt=receipt)
    final.update(
        status="success" if accepted else "wrong_action", answer=receipt if accepted else None
    )
    steps.append(
        {
            "action": "record",
            "observation": final,
            "reward": float(accepted),
            "terminated": True,
            "truncated": accepted,
        }
    )
    return _reframe(
        trace,
        (case,),
        [{**_binding(case), "reset": row["reset"], "steps": steps, "end": "terminated"}],
    )


class BrowserGymComparisonTests(unittest.TestCase):
    def test_dataset_grade_follows_the_dataset_even_if_runtime_rewards_success(self):
        baseline = _terminal_trace(accepted=False)
        candidate = _terminal_trace(accepted=True, receipt="wrong-receipt")
        report = compare_browsergym_traces(baseline, candidate, details=True)
        matched = report["matched"]
        self.assertEqual(matched["transitions"]["improved"], 1)
        self.assertEqual(matched["dataset_transitions"]["both_unsuccessful"], 1)
        self.assertEqual(matched["case_weighted_pass_delta"]["delta_exact"], [1, 1])
        self.assertEqual(matched["seed_weighted_pass_delta"]["delta_exact"], [1, 1])
        self.assertEqual(matched["dataset_pass_delta"]["delta_exact"], [0, 1])
        self.assertEqual(matched["mean_action_delta"]["delta_exact"], [3, 1])
        self.assertIsNone(matched["mean_action_delta_both_passed"])
        self.assertEqual(matched["seed_direction"]["exact_p"], 1.0)
        self.assertEqual(report["cases"][0]["candidate"]["dataset_grade"], "incorrect")
        self.assertEqual(report["tasks"], {"stock": matched})

    def test_changed_case_budget_reset_and_membership_have_explicit_coverage(self):
        baseline = _cutoff_trace()
        case = baseline.suite.cases[0]
        evidence = baseline.to_dict()["cases"][0]

        def changed(**attributes):
            candidate = replace(case, **attributes)
            row = {**evidence, **_binding(candidate)}
            return _reframe(baseline, (candidate,), [row])

        for candidate, reasons in (
            (changed(timeout_ms=2_000), {"case_contract_changed": 1}),
            (changed(case_id="alt"), {"baseline_unplanned": 1, "candidate_unplanned": 1}),
            (
                _reframe(
                    baseline,
                    (case,),
                    [{**evidence, "reset": {**evidence["reset"], "accessibility": []}}],
                ),
                {"reset_changed": 1},
            ),
        ):
            with self.subTest(reasons=reasons):
                report = compare_browsergym_traces(baseline, candidate, details=True)
                self.assertEqual(report["coverage"]["exclusion_reasons"], reasons)
                self.assertEqual(report["coverage"]["matched_cases"], 0)
                self.assertIsNone(report["matched"]["case_weighted_pass_delta"])
                self.assertEqual(report["tasks"], {})
        same = compare_browsergym_traces(baseline, baseline)
        self.assertEqual(
            same["matched"]["end_reasons"],
            {"baseline": {"time_limit": 1}, "candidate": {"time_limit": 1}},
        )
        self.assertEqual(same["matched"]["seed_direction"]["tied"], 1)
        self.assertNotIn("cases", same)

    def test_invalid_conditions_and_rehashed_coverage_fail_verification(self):
        trace = _cutoff_trace()
        case = trace.to_dict()["cases"][0]
        runtime = {**trace.to_dict()["runtime"], "chromium": "other-chromium"}
        changed = _identity(trace.dataset, trace.plan, trace.suite, runtime, [case])
        with self.assertRaisesRegex(ValueError, "matching runtime values"):
            compare_browsergym_traces(trace, replace(trace, _report=json_text(changed)))
        with self.assertRaisesRegex(ValueError, "comparison details must be boolean"):
            compare_browsergym_traces(trace, trace, details=1)
        with self.assertRaises(ValueError):
            compare_browsergym_traces(trace, trace, confidence=1.0)
        report = compare_browsergym_traces(trace, trace)
        report["coverage"]["matched_cases"] = 2
        report.pop("comparison_id")
        report["comparison_id"] = fingerprint(report)
        with self.assertRaisesRegex(ValueError, "differs from recomputed evidence"):
            verify_browsergym_comparison(trace, trace, report)

    def test_cli_verifies_saved_report_using_two_portable_archives(self):
        trace = _cutoff_trace()
        with tempfile.TemporaryDirectory() as temporary:
            left, right, comparison = (
                Path(temporary) / name for name in ("left", "right", "report")
            )
            trace.save(left)
            trace.save(right)
            arguments = [str(left), str(right)]
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(["benchmark", "browsergym-compare", *arguments, "--details"]), 0
                )
            report = json.loads(output.getvalue())
            comparison.write_text(output.getvalue(), encoding="ascii")
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(
                        ["benchmark", "browsergym-verify-comparison", *arguments, str(comparison)]
                    ),
                    0,
                )
            self.assertEqual(
                json.loads(output.getvalue())["comparison_id"], report["comparison_id"]
            )
            comparison.write_text("{}", encoding="ascii")
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as stopped:
                main(["benchmark", "browsergym-verify-comparison", *arguments, str(comparison)])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("Expected a BrowserGym comparison", error.getvalue())
