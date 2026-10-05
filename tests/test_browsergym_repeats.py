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
    BrowserGymSuite,
    audit_browsergym_repeats,
    verify_browsergym_repeat_audit,
)
from webagentbench.browsergym import _identity
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


class BrowserGymRepeatAuditTests(unittest.TestCase):
    def test_dataset_variation_is_visible_even_when_both_runtime_rewards_pass(self):
        accepted = _terminal_trace(accepted=True)
        modified = _terminal_trace(accepted=True, receipt="incorrect-receipt")
        report = audit_browsergym_repeats([accepted, modified, accepted], details=True)
        totals = report["overall"]
        self.assertEqual(report["archive_occurrences"], 3)
        self.assertEqual(report["distinct_trace_ids"], 2)
        self.assertEqual(totals["cases_with_reset_variation"], 0)
        self.assertEqual(totals["cases_with_outcome_variation_at_same_reset"], 1)
        group = report["cases"][0]["resets"][0]
        self.assertEqual(
            {row["dataset_grade"]: row["occurrences"] for row in group["outcomes"]},
            {"passed": 2, "incorrect": 1},
        )
        self.assertTrue(all(row["reward"] == 1 for row in group["outcomes"]))
        self.assertEqual(
            audit_browsergym_repeats([modified, accepted, accepted], details=True), report
        )

    def test_changed_resets_remain_separate_and_planned_omissions_are_counted(self):
        before = _cutoff_trace()
        case = before.suite.cases[0]
        record = before.to_dict()["cases"][0]
        updated = {**record, "reset": {**record["reset"], "accessibility": []}}
        after = _reframe(before, (case,), [updated])
        plan = BrowserGymSuite(before.plan.id, (case, replace(case, case_id="pending")))
        report = audit_browsergym_repeats([before, after], planned_suite=plan, details=True)
        self.assertEqual(report["planned_suite_id"], plan.id)
        self.assertEqual(report["overall"]["cases_with_reset_variation"], 1)
        self.assertEqual(report["overall"]["cases_with_outcome_variation_at_same_reset"], 0)
        self.assertEqual(report["overall"]["missing_episodes"], 2)
        self.assertEqual(report["cases"][1]["missing_episodes"], 2)
        self.assertEqual(report["cases"][1]["resets"], [])

    def test_rejects_a_changed_runtime_or_policy_under_the_same_repeat_identity(self):
        accepted = _terminal_trace(accepted=True)
        other_policy = _terminal_trace(accepted=False)
        with self.assertRaisesRegex(ValueError, "same suite or an explicit planned suite"):
            audit_browsergym_repeats([accepted, other_policy])
        with self.assertRaisesRegex(ValueError, "declared case order or contract"):
            audit_browsergym_repeats([accepted, other_policy], planned_suite=accepted.suite)
        before = accepted.to_dict()
        runtime = dict(before["runtime"], chromium="other-browser")
        changed = _identity(
            accepted.dataset, accepted.plan, accepted.suite, runtime, before["cases"]
        )
        other_runtime = replace(accepted, _report=json_text(changed))
        with self.assertRaisesRegex(ValueError, "matching dataset, plan, viewport, and runtime"):
            audit_browsergym_repeats([accepted, other_runtime])

    def test_reverification_rejects_changed_coverage_and_rehashed_episode_claims(self):
        trace = _cutoff_trace()
        report = audit_browsergym_repeats([trace, trace], details=True)
        receipt = verify_browsergym_repeat_audit([trace, trace], report)
        self.assertEqual(receipt["audit_id"], report["audit_id"])
        report["overall"]["cases_with_identical_episodes"] = 0
        report.pop("audit_id")
        report["audit_id"] = fingerprint(report)
        with self.assertRaisesRegex(ValueError, "differs from its verified input archives"):
            verify_browsergym_repeat_audit([trace, trace], report)

    def test_cli_reverifies_repeat_archives_with_explicit_planned_cases(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        trace = _cutoff_trace()
        case = trace.suite.cases[0]
        planned = BrowserGymSuite(trace.plan.id, (case, replace(case, case_id="pending")))
        first, second, suite = (root / name for name in ("first.json", "second.json", "suite.json"))
        trace.save(first)
        trace.save(second)
        suite.write_text(json.dumps(planned.to_dict()))
        inputs = [str(first), str(second), "--suite", str(suite)]
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "browsergym-audit-repeats", *inputs, "--details"])
        report = root / "repeat-audit.json"
        report.write_text(stdout.getvalue())
        verified = json.loads(stdout.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "browsergym-verify-repeat-audit", str(report), *inputs])
        receipt = json.loads(stdout.getvalue())
        self.assertEqual(receipt["audit_id"], verified["audit_id"])
        self.assertEqual(receipt["overall"]["missing_episodes"], 2)
