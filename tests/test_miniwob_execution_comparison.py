import json
import tempfile
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import PropertyMock, patch

from test_miniwob_store import (
    BODY,
    FIXTURE,
    PACKAGES,
    RUNTIME,
    _case,
    _episode_fixture,
    _session,
    _suite,
)

from webagentbench import (
    MiniWoBRunStore,
    MiniWoBSuite,
    MiniWoBWorkload,
    compare_miniwob_execution,
    partition_miniwob_suite,
    verify_miniwob_execution_comparison,
)
from webagentbench.cli import main
from webagentbench.miniwob import _episode_summary, _report
from webagentbench.model import fingerprint


class MiniWoBExecutionComparisonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assets = self.root / "assets"
        fixture = self.assets / FIXTURE
        fixture.parent.mkdir(parents=True)
        fixture.write_bytes(BODY)
        self.enterContext(
            patch.object(
                MiniWoBSuite,
                "assets",
                new_callable=PropertyMock,
                return_value={FIXTURE: sha256(BODY).hexdigest()},
            )
        )
        self.enterContext(patch("webagentbench.miniwob_store._runtime_versions", return_value=PACKAGES))
        self.enterContext(patch("webagentbench.miniwob_store._open_miniwob", side_effect=_session))
        script = {"type": "script", "actions": [{"type": "click", "label": "A"}]}
        self.suite = _suite(
            [
                _case("01-positive", 1, policy=script),
                _case("02-negative", 2, policy=script),
                _case("03-cutoff", 3, policy={"type": "script", "actions": []}),
            ]
        )
        self.baseline = self._queue("baseline", self.suite)
        self.candidate = self._queue("candidate", self.suite)

    def _queue(self, name, suite):
        workload = MiniWoBWorkload.from_inputs(suite, self.assets, PACKAGES)
        store = self.enterContext(MiniWoBRunStore(self.root / f"{name}.sqlite", create=True))
        store.initialize_from_workload(workload)
        return store

    @staticmethod
    def _run(store, durations):
        clocks = [clock for elapsed in durations for clock in (1_000, 1_000 + elapsed * 1_000)]
        with patch("webagentbench.miniwob_store.monotonic_ns", side_effect=clocks):
            return store.run(limit=len(durations))

    def test_reports_paired_durations_with_reward_and_retry_evidence(self):
        self._run(self.baseline, [100, 80, 60])
        workload = self.candidate.status()["workload_id"]
        runtime_id = self.candidate._bind_runtime(workload, RUNTIME["chromium"])
        claim = self.candidate._claim_next(self.suite, 5)
        self.assertTrue(
            self.candidate._record_worker_failure(claim, runtime_id, "deadline", elapsed_us=15)
        )
        self._run(self.candidate, [70, 110, 60])
        report = compare_miniwob_execution(self.baseline, self.candidate, details=True)
        totals = report["totals"]
        self.assertEqual(totals["comparable_cases"], 3)
        self.assertEqual(totals["directions"], {"faster": 1, "slower": 1, "tied": 1})
        self.assertEqual(totals["candidate_minus_baseline_us"]["p50_us"], 0)
        self.assertEqual(totals["arms"]["candidate"]["worker_failures"]["total_us"], 15)
        self.assertEqual(totals["exclusions"], {})
        self.assertEqual([case["elapsed_delta_us"] for case in report["cases"]], [-30, 30, 0])
        self.assertEqual(
            [case["baseline"]["outcome"]["raw_reward"] for case in report["cases"]], [1, -1, 0]
        )
        shard = compare_miniwob_execution(self.baseline, self.candidate, shard=(1, 2))
        self.assertEqual(shard["totals"]["candidate_minus_baseline_us"]["total_us"], 30)
        self.assertNotIn("cases", shard)

    def test_explicitly_excludes_imported_cancelled_and_pending_cases(self):
        self._run(self.baseline, [100, 80, 60])
        first = partition_miniwob_suite(self.suite, (0, 3))
        trace = _report(first, RUNTIME, [_episode_fixture(first.cases[0])])
        self.candidate.import_trace(trace)
        self.candidate.cancel(self.candidate.jobs()["jobs"][2]["job_id"])
        report = compare_miniwob_execution(self.baseline, self.candidate, details=True)
        self.assertEqual(report["totals"]["comparable_cases"], 0)
        self.assertEqual(
            report["totals"]["exclusions"], {"candidate_incomplete": 2, "candidate_unmeasured": 1}
        )
        self.assertEqual(
            [case["candidate"]["state"] for case in report["cases"]],
            ["completed", "pending", "cancelled"],
        )
        self.assertIsNone(report["totals"]["candidate_minus_baseline_us"]["p95_us"])

    def test_different_workloads_fail_and_different_runtimes_exclude_pairs(self):
        changed = self._queue("different", _suite([_case("other", 5)]))
        with self.assertRaisesRegex(ValueError, "requires the same sealed workload"):
            compare_miniwob_execution(self.baseline, changed)
        self._run(self.baseline, [100, 80, 60])
        runtime = dict(RUNTIME, chromium="160.0.8195.20")
        self.candidate.import_trace(
            _report(self.suite, runtime, [_episode_fixture(case) for case in self.suite.cases])
        )
        report = compare_miniwob_execution(self.baseline, self.candidate)
        self.assertEqual(report["totals"]["exclusions"], {"runtime_mismatch": 3})
        self.assertEqual(report["totals"]["comparable_cases"], 0)

    def test_different_episode_and_timeout_before_reset_have_distinct_exclusions(self):
        incomplete = partition_miniwob_suite(self.suite, (0, 3))
        timeout = _report(
            incomplete, RUNTIME, [_episode_summary(incomplete.cases[0], None, None, [], "timeout")]
        )
        self.baseline.import_trace(timeout)
        self.candidate.import_trace(timeout)
        second = partition_miniwob_suite(self.suite, (1, 3))
        negative = _episode_fixture(second.cases[0])
        positive_frame = dict(negative["steps"][0]["after"], raw_reward=1.0, reward=1.0)
        positive_steps = [{"action": negative["steps"][0]["action"], "after": positive_frame}]
        positive = _episode_summary(
            second.cases[0], negative["goal"], negative["initial"], positive_steps, "terminated"
        )
        self.baseline.import_trace(_report(second, RUNTIME, [negative]))
        self.candidate.import_trace(_report(second, RUNTIME, [positive]))
        analysis = compare_miniwob_execution(self.baseline, self.candidate, details=True)
        self.assertEqual(
            [row["exclusion"] for row in analysis["cases"]],
            ["reset_unobserved", "episode_mismatch", "both_incomplete"],
        )
        mismatch = analysis["cases"][1]
        self.assertEqual(
            mismatch["baseline"]["outcome"]["reset_id"],
            mismatch["candidate"]["outcome"]["reset_id"],
        )
        self.assertEqual(mismatch["baseline"]["outcome"]["raw_reward"], -1.0)
        self.assertEqual(mismatch["candidate"]["outcome"]["raw_reward"], 1.0)

    def test_saved_comparison_is_recomputed_with_original_shard_and_attempts(self):
        self._run(self.baseline, [100, 80, 60])
        self._run(self.candidate, [70])
        original = compare_miniwob_execution(
            self.baseline, self.candidate, shard=(0, 2), details=True
        )
        saved = json.loads(json.dumps(original))
        accepted = verify_miniwob_execution_comparison(self.baseline, self.candidate, saved)
        self.assertEqual(accepted["comparison_id"], original["comparison_id"])
        self.assertEqual(
            accepted["report_ids"]["baseline"], original["evidence"]["baseline"]["report_id"]
        )
        saved["cases"][0]["elapsed_delta_us"] = -40
        saved.pop("comparison_id")
        saved["comparison_id"] = fingerprint(saved)
        with self.assertRaisesRegex(ValueError, "differs from the verified queue records"):
            verify_miniwob_execution_comparison(self.baseline, self.candidate, saved)
        self._run(self.candidate, [90, 50])
        with self.assertRaisesRegex(ValueError, "differs from the verified queue records"):
            verify_miniwob_execution_comparison(self.baseline, self.candidate, original)

    def test_cli_round_trip_preserves_both_queue_files(self):
        self._run(self.baseline, [100, 80, 60])
        self._run(self.candidate, [70, 110, 60])
        databases = [self.root / f"{name}.sqlite" for name in ("baseline", "candidate")]
        inputs = [str(path) for path in databases]
        previous = [path.read_bytes() for path in databases]
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-compare-execution", *inputs, "--shard", "1/2", "--details"])
        saved = self.root / "comparison.json"
        saved.write_text(stdout.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["cases"][0]["elapsed_delta_us"], 30)
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-verify-execution-comparison", *inputs, str(saved)])
        self.assertEqual(json.loads(stdout.getvalue())["comparison_id"], report["comparison_id"])
        self.assertEqual([path.read_bytes() for path in databases], previous)
