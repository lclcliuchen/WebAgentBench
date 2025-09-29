import unittest

from test_miniwob_comparison import RUNTIME, _case, _run

from agentlab import audit_miniwob_repeats


class MiniWoBRepeatAuditTests(unittest.TestCase):
    def test_separates_changed_resets_from_outcome_variation_at_the_same_reset(self):
        suite, old = _run(
            "repeats",
            _case("button", 42),
            _case("link", 73, task="click-link"),
            _case("same", 77),
        )
        _, changed = _run(
            "repeats",
            _case("button", 42, -1),
            _case("link", 73, task="click-link", labels=("A", "New control")),
            _case("same", 77),
        )
        report = audit_miniwob_repeats(suite, (old, changed, old), details=True)
        self.assertEqual(report["archive_occurrences"], 3)
        self.assertEqual(report["distinct_run_ids"], 2)
        self.assertEqual(sorted(source["occurrences"] for source in report["archives"]), [1, 2])
        totals = report["overall"]
        self.assertEqual(totals["recorded_episodes"], 9)
        self.assertEqual(totals["cases_with_reset_variation"], 1)
        self.assertEqual(totals["cases_with_trajectory_variation_at_same_reset"], 1)
        self.assertEqual(totals["cases_with_outcome_variation_at_same_reset"], 1)
        self.assertEqual(totals["cases_with_identical_episodes"], 1)
        cases = {case["case_id"]: case for case in report["cases"]}
        self.assertEqual(cases["link"]["observed_reset_variants"], 2)
        self.assertFalse(cases["link"]["outcome_variation_at_same_reset"])
        self.assertEqual(len(cases["button"]["resets"][0]["outcomes"]), 2)
        self.assertEqual(report, audit_miniwob_repeats(suite, (changed, old, old), details=True))

    def test_missing_and_unobserved_episodes_remain_visible_in_exact_repeats(self):
        ready = _case("ready", 1)
        timeout = _case("timeout", 2, None, reason="timeout")
        missing = _case("missing", 3)
        planned, _ = _run("partial", ready, timeout, missing)
        _, partial = _run("partial", ready, timeout)
        audit = audit_miniwob_repeats(planned, [partial, partial], allow_partial=True, details=True)
        summary = audit["overall"]
        self.assertEqual(summary["planned_cases"], 3)
        self.assertEqual(summary["missing_episodes"], 2)
        self.assertEqual(summary["cases_with_unobserved_resets"], 1)
        self.assertEqual(summary["cases_with_identical_episodes"], 1)
        self.assertEqual(summary["cases_with_outcome_variation_at_same_reset"], 0)
        cases = {case["case_id"]: case for case in audit["cases"]}
        self.assertEqual(cases["missing"]["resets"], [])
        self.assertIsNone(cases["timeout"]["resets"][0]["reset_id"])
        self.assertFalse(cases["timeout"]["identical_recorded_episodes"])

    def test_rejects_runtimes_mismatched_with_the_same_plan_and_unbounded_input_counts(self):
        fixtures = [_case("a", 42)]
        suite, trace = _run("same suite", *fixtures)
        _, changed = _run("same suite", *fixtures, runtime=dict(RUNTIME, chromium="other"))
        with self.assertRaisesRegex(ValueError, "requires the same recorded runtime"):
            audit_miniwob_repeats(suite, (trace, changed))
        with self.assertRaisesRegex(ValueError, "requires at least two input archives"):
            audit_miniwob_repeats(suite, [trace])
        with self.assertRaisesRegex(ValueError, "accepts at most 32 input archives"):
            audit_miniwob_repeats(suite, [trace] * 33)
