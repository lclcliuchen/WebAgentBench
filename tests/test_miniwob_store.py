import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from webagentbench import (
    MiniWoBRunStore,
    MiniWoBSuite,
    merge_miniwob_traces,
    partition_miniwob_suite,
    replay_miniwob,
    run_miniwob,
)
from webagentbench.browser_worker import _WorkerStopped
from webagentbench.cli import main
from webagentbench.miniwob import _FIXED_DEPENDENCIES, _episode_summary, _report
from webagentbench.model import fingerprint, json_text

PACKAGES = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5"}
RUNTIME = {**PACKAGES, "chromium": "160.0.8195.19"}
FIXTURE = "miniwob/click-button.html"
BODY = b"sealed local bytes for the queue test fixture"


def _case(identifier, seed, *, task="click-button", max_actions=1, policy=None):
    return {
        "id": identifier,
        "task": task,
        "seed": seed,
        "max_actions": max_actions,
        "timeout_ms": 6500,
        "policy": policy or {"type": "reference"},
    }


def _suite(cases):
    return MiniWoBSuite.from_dict(
        {"schema_version": 1, "name": "durable local cases", "cases": cases}
    )


def _episode_fixture(case):
    initial = {
        "labels": ["A", "B"],
        "checked": [],
        "value": None,
        "reward": 0.0,
        "raw_reward": 0.0,
        "terminated": False,
    }
    goal = 'Click on the "A" button.'
    if case.identifier == "03-cutoff":
        return _episode_summary(case, goal, initial, [], "actions_exhausted")
    raw = -1.0 if case.identifier == "02-negative" else 1.0
    after = dict(initial, reward=float(raw > 0), raw_reward=raw, terminated=True)
    return _episode_summary(
        case,
        goal,
        initial,
        [{"action": {"type": "click", "label": "A"}, "after": after}],
        "terminated",
    )


@contextmanager
def _session(routes, packages):
    if packages != PACKAGES or [route[0] for route in routes.values()] != [BODY]:
        raise ValueError("Fake session received the wrong sealed inputs")
    yield RUNTIME, _episode_fixture


class MiniWoBStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "run.sqlite"
        self.assets = self.root / "assets"
        fixture = self.assets / FIXTURE
        fixture.parent.mkdir(parents=True)
        fixture.write_bytes(BODY)
        assets = patch.object(
            MiniWoBSuite,
            "assets",
            new_callable=PropertyMock,
            return_value={FIXTURE: sha256(BODY).hexdigest()},
        )
        packages = patch("webagentbench.miniwob_store._runtime_versions", return_value=PACKAGES)
        browser = patch("webagentbench.miniwob_store._open_miniwob", side_effect=_session)
        assets.start()
        packages.start()
        self.browser = browser.start()
        self.addCleanup(assets.stop)
        self.addCleanup(packages.stop)
        self.addCleanup(browser.stop)
        script = {"type": "script", "actions": [{"type": "click", "label": "A"}]}
        self.suite = _suite(
            [
                _case("01-positive", 1, policy=script),
                _case("02-negative", 2, policy=script),
                _case("03-cutoff", 3, policy={"type": "script", "actions": []}),
            ]
        )
        with MiniWoBRunStore(self.path, create=True) as store:
            self.assertTrue(store.initialize(self.suite, self.assets))

    def test_sealed_store_resumes_without_original_files_and_exports_exact_trace(self):
        with MiniWoBRunStore(self.path) as store:
            self.assertFalse(store.initialize(self.suite, self.assets))
            other = _suite([_case("other", 10)])
            with self.assertRaisesRegex(ValueError, "different suite"):
                store.initialize(other, self.assets)
            self.assets.rename(self.root / "moved-assets")
            self.assertEqual(store.status()["pending"], 3)
            self.assertIsNone(store.status()["runtime"]["chromium"])
            self.assertEqual(store.run(limit=0)["claimed"], 0)
            self.browser.assert_not_called()
            self.assertEqual(store.run(limit=1)["completed"], 1)
            with self.assertRaisesRegex(ValueError, "pending cases"):
                store.export()
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.run()["completed"], 2)
            self.assertEqual(store.run()["claimed"], 0)
            self.assertEqual(self.browser.call_count, 2)
        with MiniWoBRunStore(self.path, readonly=True) as store:
            complete = store.export()
            original = store.load_suite()
            self.assertEqual(store.verify()["completed"], 3)
            self.assertEqual(
                complete,
                _report(original, RUNTIME, [_episode_fixture(case) for case in original.cases]),
            )
            self.assertEqual([row["raw_reward"] for row in complete["episodes"]], [1.0, -1.0, 0.0])
            self.assertEqual(replay_miniwob(original, complete)["successes"], 1)

    def test_shared_queue_workers_claim_disjoint_shards_of_the_original_suite(self):
        with MiniWoBRunStore(self.path) as odd, MiniWoBRunStore(self.path) as even:
            with self.assertRaisesRegex(ValueError, "shard count exceeds"):
                odd.run(shard=(0, 4))
            self.browser.assert_not_called()
            self.assertEqual(odd.run(shard=(1, 2))["completed"], 1)
            self.assertEqual(odd.run(shard=(1, 2))["claimed"], 0)
            self.assertEqual(self.browser.call_count, 1)
            self.assertEqual([row["position"] for row in even.jobs(state="completed")["jobs"]], [1])
            self.assertEqual(even.run(shard=(0, 2), limit=1)["completed"], 1)
            self.assertEqual([row["position"] for row in odd.jobs(state="queued")["jobs"]], [2])
            self.assertEqual(even.run(shard=(0, 2))["completed"], 1)
            expected = _report(
                self.suite, RUNTIME, [_episode_fixture(case) for case in self.suite.cases]
            )
            self.assertEqual(odd.export(), expected)

    @unittest.skipUnless(os.name == "posix", "worker deadlines require POSIX process groups")
    def test_batch_deadline_requeues_only_the_active_case_without_recording_failure(self):
        with patch("webagentbench.browsergym_coordinator.monotonic", return_value=10) as clock:

            @contextmanager
            def worker(path, workload, timeout, stop):
                self.assertEqual(timeout, 4)

                def execute(position, identifier):
                    if position == 1:
                        clock.return_value = 14
                        self.assertTrue(stop.is_set())
                        raise _WorkerStopped
                    return _episode_fixture(self.suite.cases[position])

                yield SimpleNamespace(version=RUNTIME["chromium"], execute=execute)

            with (
                patch("webagentbench.miniwob_store._MiniWoBWorker", worker),
                MiniWoBRunStore(self.path) as store,
            ):
                initial = store.run(limit=0, run_timeout=4)
                self.assertFalse(initial["run_deadline_reached"])
                self.assertEqual(initial["claimed"], 0)
                receipt = store.run(run_timeout=4)
                self.assertEqual(
                    receipt,
                    {"claimed": 2, "completed": 1, "discarded": 1, "run_deadline_reached": True},
                )
                available = store.jobs(state="queued")["jobs"]
                self.assertEqual(
                    [job["case_id"] for job in available], ["02-negative", "03-cutoff"]
                )
                self.assertTrue(all(job["worker_failure"] is None for job in available))
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.run()["completed"], 2)
            self.assertEqual(replay_miniwob(self.suite, store.export())["successes"], 1)

    @unittest.skipUnless(os.name == "posix", "worker deadlines require POSIX process groups")
    def test_cli_reports_the_batch_deadline_even_on_an_empty_selection(self):
        instruction = ["benchmark", "miniwob-work", str(self.path), "--limit", "0", "--run-timeout"]
        with redirect_stdout(StringIO()) as stdout:
            main([*instruction, "4"])
        self.assertFalse(json.loads(stdout.getvalue())["run_deadline_reached"])
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as rejected:
            main([*instruction, "0"])
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("MiniWoB run timeout must be an integer", stderr.getvalue())
        self.browser.assert_not_called()

    def test_shard_preview_skips_live_leases_and_matches_the_reclaimed_case(self):
        with (
            MiniWoBRunStore(self.path) as store,
            MiniWoBRunStore(self.path, readonly=True) as inspector,
            patch("webagentbench.miniwob_store._now_ms", return_value=1000) as clock,
        ):
            stale = store._claim_next(self.suite, 1)
            self.assertEqual(stale.case_id, "01-positive")
            original = self.path.read_bytes()
            preview = inspector.preview(limit=1, shard=(0, 2))
            self.assertEqual(preview["eligible"], 1)
            self.assertEqual(preview["selected"][0]["case_id"], "03-cutoff")
            self.assertFalse(preview["selected"][0]["reclaims_expired_lease"])
            clock.return_value = 2000
            expired = inspector.preview(limit=1, shard=(0, 2))
            self.assertEqual(expired["eligible"], 2)
            self.assertEqual(expired["selected"][0]["case_id"], "01-positive")
            self.assertTrue(expired["selected"][0]["reclaims_expired_lease"])
            self.assertEqual(inspector.preview(limit=0, shard=(0, 2))["selected"], [])
            self.assertEqual(self.path.read_bytes(), original)
            self.browser.assert_not_called()
            self.assertEqual(store.run(limit=1, shard=(0, 2))["completed"], 1)
            self.assertEqual(
                store.jobs(state="completed")["jobs"][0]["job_id"], expired["selected"][0]["job_id"]
            )

    def test_cli_dry_run_prints_shard_selection_and_never_claims_a_case(self):
        original = self.path.read_bytes()
        with (
            patch.object(
                MiniWoBRunStore, "run", side_effect=AssertionError("dry run cannot execute")
            ),
            redirect_stdout(StringIO()) as stdout,
        ):
            main(
                [
                    "benchmark",
                    "miniwob-work",
                    str(self.path),
                    "--shard",
                    "0/2",
                    "--limit",
                    "1",
                    "--dry-run",
                    "--retry-order",
                    "fewest-failures",
                    "--max-attempts",
                    "2",
                ]
            )
        preview = json.loads(stdout.getvalue())
        self.assertEqual(preview["eligible"], 2)
        self.assertEqual(preview["retry_order"], "fewest-failures")
        self.assertEqual(preview["max_attempts"], 2)
        self.assertEqual(preview["deferred_by_attempt_limit"], 0)
        self.assertEqual([job["case_id"] for job in preview["selected"]], ["01-positive"])
        self.assertEqual(self.path.read_bytes(), original)

    def test_retry_priority_claims_untried_cases_first_and_preserves_suite_order_in_export(self):
        with (
            MiniWoBRunStore(self.path) as store,
            patch("webagentbench.miniwob_store._now_ms", return_value=1000),
        ):
            runtime = store._bind_runtime(store.status()["workload_id"], RUNTIME["chromium"])
            interrupted = store._claim_next(self.suite, 1)
            self.assertTrue(store._record_worker_failure(interrupted, runtime, "deadline"))
            self.assertEqual(store.preview(limit=1)["selected"][0]["case_id"], "01-positive")
            preferred = store.preview(retry_order="fewest-failures")
            self.assertEqual(
                [case["case_id"] for case in preferred["selected"]],
                ["02-negative", "03-cutoff", "01-positive"],
            )
            self.assertEqual(preferred["selected"][-1]["prior_worker_failures"], 1)
            sharded = store.preview(limit=1, shard=(0, 2), retry_order="fewest-failures")
            self.assertEqual(sharded["selected"][0]["case_id"], "03-cutoff")
            self.assertEqual(store.run(limit=1, retry_order="fewest-failures")["completed"], 1)
            self.assertEqual(store.jobs(state="completed")["jobs"][0]["case_id"], "02-negative")
            self.assertEqual(store.run()["completed"], 2)
            expected = _report(
                self.suite, RUNTIME, [_episode_fixture(case) for case in self.suite.cases]
            )
            self.assertEqual(store.export(), expected)

    def test_attempt_limit_defers_failed_cases_until_a_later_eligible_run(self):
        with (
            MiniWoBRunStore(self.path) as store,
            patch("webagentbench.miniwob_store._now_ms", return_value=1000),
        ):
            runtime = store._bind_runtime(store.status()["workload_id"], RUNTIME["chromium"])
            failure = store._claim_next(self.suite, 1)
            self.assertTrue(store._record_worker_failure(failure, runtime, "exited"))
            preview = store.preview(shard=(0, 2), max_attempts=1)
            self.assertEqual((preview["eligible"], preview["deferred_by_attempt_limit"]), (1, 1))
            self.assertEqual(preview["selected"][0]["case_id"], "03-cutoff")
            self.assertEqual(store.run(max_attempts=1)["completed"], 2)
            self.assertEqual(store.status()["pending"], 1)
            self.assertEqual(store.run(max_attempts=1)["claimed"], 0)
            self.assertEqual(self.browser.call_count, 1)
            self.assertEqual(store.preview(max_attempts=2)["selected"][0]["case_id"], "01-positive")
            self.assertEqual(store.run(max_attempts=2)["completed"], 1)
            self.assertEqual(store.status()["pending"], 0)

    def test_verification_binds_each_timed_retry_and_episode_to_their_outcomes(self):
        with (
            MiniWoBRunStore(self.path) as store,
            patch("webagentbench.miniwob_store._now_ms", return_value=1000),
        ):
            runtime = store._bind_runtime(store.status()["workload_id"], RUNTIME["chromium"])
            for kind, elapsed in (("deadline", 700), ("exited", 140)):
                claim = store._claim_next(self.suite, 1)
                self.assertTrue(
                    store._record_worker_failure(claim, runtime, kind, elapsed_us=elapsed)
                )
            with patch("webagentbench.miniwob_store.monotonic_ns", side_effect=[1_000, 57_000]):
                self.assertEqual(store.run(limit=1)["completed"], 1)
            self.assertEqual(store.verify()["completed"], 1)
            records = store.connection.execute(
                "SELECT attempt, failure_kind, elapsed_us FROM execution_timings ORDER BY attempt"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in records],
                [(1, "deadline", 700), (2, "exited", 140), (3, None, 56)],
            )
            report = store.execution_report(details=True)
            self.assertEqual(report["totals"]["worker_failures"]["total_us"], 840)
            self.assertEqual(report["totals"]["worker_failures"]["measured"], 2)
            self.assertEqual(report["attempts"][-1]["elapsed_us"], 56)
            store.connection.execute(
                "UPDATE execution_timings SET elapsed_us = 9 WHERE attempt = 1"
            )
            with self.assertRaisesRegex(
                ValueError, "timing differs from its recorded execution outcome"
            ):
                store.verify()

    def test_version_two_results_keep_missing_timings_after_a_measured_resume(self):
        subset = partition_miniwob_suite(self.suite, (1, 2))
        incoming = _report(subset, RUNTIME, [_episode_fixture(subset.cases[0])])
        with MiniWoBRunStore(self.path) as old:
            old.import_trace(incoming)
            old.connection.execute("DROP TABLE case_controls")
            old.connection.execute("DROP TABLE execution_timings")
            old.connection.execute("PRAGMA user_version = 2")
        with MiniWoBRunStore(self.path, readonly=True) as inspector:
            legacy = inspector.execution_report(details=True)
            self.assertEqual(legacy["totals"]["episodes"]["without_timing"], 1)
            self.assertEqual(legacy["attempts"], [])
            self.assertEqual(inspector._format()[1], 2)
        with (
            MiniWoBRunStore(self.path) as worker,
            patch(
                "webagentbench.miniwob_store.monotonic_ns", side_effect=[1_000, 5_000, 10_000, 18_000]
            ),
        ):
            self.assertEqual(worker.run()["completed"], 2)
            self.assertEqual(worker._format()[1], 4)
        with MiniWoBRunStore(self.path, readonly=True) as inspector:
            measured = inspector.execution_report(details=True)
            self.assertEqual(
                measured["totals"]["episodes"],
                {
                    "recorded": 3,
                    "measured": 2,
                    "without_timing": 1,
                    "total_us": 12,
                    "min_us": 4,
                    "p50_us": 4,
                    "p95_us": 8,
                    "max_us": 8,
                },
            )
            self.assertEqual(
                [row["case_id"] for row in measured["attempts"]], ["01-positive", "03-cutoff"]
            )
            other = inspector.execution_report(shard=(1, 2))
            self.assertEqual(other["tasks"]["click-button"]["episodes"]["without_timing"], 1)
            self.assertEqual(other["totals"]["episodes"]["measured"], 0)

    def test_cli_execution_report_selects_measured_attempts_for_the_requested_shard(self):
        with (
            MiniWoBRunStore(self.path) as store,
            patch("webagentbench.miniwob_store.monotonic_ns", side_effect=[2_000, 14_000]),
        ):
            self.assertEqual(store.run(shard=(1, 2))["completed"], 1)
        before = self.path.read_bytes()
        with redirect_stdout(StringIO()) as stdout:
            main(
                [
                    "benchmark",
                    "miniwob-execution-report",
                    str(self.path),
                    "--shard",
                    "1/2",
                    "--details",
                    "--cases",
                ]
            )
        receipt = json.loads(stdout.getvalue())
        self.assertEqual(receipt["totals"]["episodes"]["p95_us"], 12)
        self.assertEqual(receipt["attempts"][0]["case_id"], "02-negative")
        self.assertEqual([case["outcome"]["raw_reward"] for case in receipt["cases"]], [-1])
        self.assertEqual(self.path.read_bytes(), before)

    def test_execution_report_verification_rechecks_the_saved_summary(self):
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.run(limit=1)["completed"], 1)
            report = store.execution_report(details=True)
        saved = self.root / "execution.json"
        saved.write_text(json.dumps(report))
        command = ["benchmark", "miniwob-verify-execution-report", str(self.path), str(saved)]
        with redirect_stdout(StringIO()) as stdout:
            main(command)
        self.assertEqual(json.loads(stdout.getvalue())["report_id"], report["report_id"])
        forged = {key: value for key, value in report.items() if key != "report_id"}
        forged["totals"]["episodes"]["total_us"] += 1
        saved.write_text(json.dumps({**forged, "report_id": fingerprint(forged)}))
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as rejected:
            main(command)
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("execution report differs from recorded outcomes", stderr.getvalue())

    def test_execution_report_rejects_a_queue_with_changed_fixture_bytes(self):
        with MiniWoBRunStore(self.path) as store:
            store.run(limit=1)
            receipt = store.execution_report()
            store.connection.execute(
                "UPDATE fixtures SET content = ? WHERE path = ?", (b"different bytes", FIXTURE)
            )
        with MiniWoBRunStore(self.path, readonly=True) as inspector:
            with self.assertRaisesRegex(ValueError, "Pinned MiniWoB asset checksum differs"):
                inspector.execution_report()
            with self.assertRaisesRegex(ValueError, "Pinned MiniWoB asset checksum differs"):
                inspector.verify_execution_report(receipt)

    def test_case_details_include_imported_cancelled_and_measured_cases(self):
        subset = partition_miniwob_suite(self.suite, (1, 3))
        incoming = _report(subset, RUNTIME, [_episode_fixture(subset.cases[0])])
        with (
            MiniWoBRunStore(self.path) as store,
            patch("webagentbench.miniwob_store.monotonic_ns", side_effect=[1_000, 12_000]),
        ):
            store.import_trace(incoming)
            self.assertEqual(store.run(limit=1)["completed"], 1)
            job_id = store.jobs()["jobs"][2]["job_id"]
            store.cancel(job_id)
            plain = store.execution_report()
            detailed = store.execution_report(include_cases=True)
            receipt = store.verify_execution_report(detailed)
        self.assertNotIn("cases", plain)
        self.assertNotIn("attempts", detailed)
        self.assertEqual(receipt["report_id"], detailed["report_id"])
        measured, imported, cancelled = detailed["cases"]
        self.assertEqual(measured["outcome"]["raw_reward"], 1)
        self.assertEqual(measured["completion_timing"]["elapsed_us"], 11)
        self.assertEqual(
            measured["episode_fingerprint"], fingerprint(_episode_fixture(self.suite.cases[0]))
        )
        self.assertEqual(imported["state"], "completed")
        self.assertEqual(imported["outcome"]["raw_reward"], -1)
        self.assertIsNone(imported["completion_timing"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertIsNone(cancelled["episode_fingerprint"])
        self.assertEqual(cancelled["last_control"]["transition"], "cancelled")

    def test_checkpoint_keeps_timings_controls_and_results_without_the_active_lease(self):
        output = self.root / "snapshot.sqlite"
        with MiniWoBRunStore(self.path) as worker:
            worker.connection.execute("PRAGMA journal_mode = WAL")
            worker.run(limit=1)
            runtime = worker._load_snapshot().runtime_id
            attempt = worker._claim_next(self.suite, 10)
            worker._record_worker_failure(attempt, runtime, "exited", elapsed_us=15)
            live_claim = worker._claim_next(self.suite, 10)
            worker.cancel(worker.jobs()["jobs"][2]["job_id"])
            before = worker.execution_report(details=True, include_cases=True)
            snapshot = worker.checkpoint(output)
            self.assertEqual(worker.status()["leased"], 1)
            self.assertEqual(worker.execution_report(details=True, include_cases=True), before)
        database = output.read_bytes()
        self.assertEqual(snapshot["database_sha256"], sha256(database).hexdigest())
        self.assertEqual(snapshot["database_bytes"], len(database))
        self.assertEqual(snapshot["cleared_leases"], 1)
        self.assertNotIn(live_claim.token.encode(), database)
        self.assertFalse(output.with_name(output.name + "-wal").exists())
        with MiniWoBRunStore(output) as restored:
            self.assertEqual(restored.status()["leased"], 0)
            self.assertEqual(restored.status()["cancelled"], 1)
            self.assertEqual(restored.execution_report(details=True, include_cases=True), before)
            replacement = restored.jobs()["jobs"][1]
            self.assertEqual(replacement["worker_failure"]["count"], 1)
            self.assertEqual(restored.run(limit=1)["completed"], 1)
            self.assertEqual(restored.status()["completed"], 2)

    def test_checkpoint_rejects_overwrites_and_cleans_up_corrupt_snapshots(self):
        existing = self.root / "existing.sqlite"
        existing.write_bytes(b"prior data")
        output = self.root / "snapshot.sqlite"
        with MiniWoBRunStore(self.path) as worker:
            with self.assertRaisesRegex(ValueError, "unused destination"):
                worker.checkpoint(existing)
            with self.assertRaisesRegex(ValueError, "must differ from its inputs"):
                worker.checkpoint(self.path)
            with patch("webagentbench.store._CHECKPOINT_BYTES", 1):
                with self.assertRaisesRegex(ValueError, "database size limit"):
                    worker.checkpoint(output)
            worker.connection.execute("UPDATE fixtures SET content = ?", (b"different bytes",))
            with self.assertRaisesRegex(ValueError, "Pinned MiniWoB asset checksum differs"):
                worker.checkpoint(output)
        self.assertEqual(existing.read_bytes(), b"prior data")
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob(".prepare-*")), [])

    def test_cli_checkpoint_can_be_opened_as_a_regular_official_queue(self):
        with MiniWoBRunStore(self.path) as worker:
            self.assertEqual(worker.run(limit=1)["completed"], 1)
        destination = self.root / "destination.sqlite"
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-checkpoint", str(self.path), str(destination)])
        saved = json.loads(stdout.getvalue())
        self.assertEqual(saved["database_sha256"], sha256(destination.read_bytes()).hexdigest())
        receipt = self.root / "checkpoint-receipt.json"
        receipt.write_text(stdout.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-verify-checkpoint", str(destination), str(receipt)])
        inspected = json.loads(stdout.getvalue())
        self.assertEqual(inspected["workload_id"], saved["workload_id"])
        self.assertEqual(inspected["database_sha256"], saved["database_sha256"])
        self.assertEqual(inspected["completed"], 1)

    def test_checkpoint_receipt_must_match_the_detached_database(self):
        destination = self.root / "checkpoint.sqlite"
        with MiniWoBRunStore(self.path, readonly=True) as source:
            receipt = source.checkpoint(destination)
        with MiniWoBRunStore(destination) as restored:
            verified = restored.verify_checkpoint(receipt)
            self.assertEqual(verified["database_sha256"], receipt["database_sha256"])
            with self.assertRaisesRegex(ValueError, "receipt differs from the verified database"):
                restored.verify_checkpoint(dict(receipt, completed=1))
            self.assertEqual(restored.run(limit=1)["completed"], 1)
            with self.assertRaisesRegex(ValueError, "checksum differs from the saved database"):
                restored.verify_checkpoint(receipt)

    def test_export_filters_recorded_episodes_to_the_requested_shard(self):
        even = partition_miniwob_suite(self.suite, (0, 2))
        odd = partition_miniwob_suite(self.suite, (1, 2))
        with MiniWoBRunStore(self.path) as store:
            store.run(limit=1, shard=(0, 2))
            with self.assertRaisesRegex(ValueError, "pending cases"):
                store.export(shard=(0, 2))
            with self.assertRaisesRegex(ValueError, "no completed episodes"):
                store.export(shard=(1, 2), allow_partial=True)
            partial = store.export(shard=(0, 2), allow_partial=True)
            replay = replay_miniwob(even, partial, allow_partial=True)
            self.assertEqual((replay["recorded_episodes"], replay["planned_episodes"]), (1, 2))
            store.run(shard=(1, 2))
            other = store.export(shard=(1, 2))
            self.assertEqual(other["suite_id"], odd.id)
            self.assertEqual([episode["id"] for episode in other["episodes"]], ["02-negative"])
            store.run(shard=(0, 2))
            first = store.export(shard=(0, 2))
            self.assertEqual(first["suite_id"], even.id)
            self.assertEqual(merge_miniwob_traces(self.suite, (other, first)), store.export())
            store.connection.execute("UPDATE cases SET episode = '{}' WHERE position = 1")
            self.assertEqual(store.export(shard=(0, 2)), first)
            with self.assertRaisesRegex(ValueError, "episode checksum"):
                store.verify()

    def test_partial_export_refuses_an_empty_queue_and_preserves_nonprefix_episodes(self):
        subset = partition_miniwob_suite(self.suite, (1, 2))
        incoming = _report(subset, RUNTIME, [_episode_fixture(subset.cases[0])])
        with MiniWoBRunStore(self.path) as store:
            with self.assertRaisesRegex(ValueError, "no completed episodes"):
                store.export(allow_partial=True)
            with self.assertRaisesRegex(ValueError, "must be boolean"):
                store.export(allow_partial=1)
            store.import_trace(incoming)
            with self.assertRaisesRegex(ValueError, "pending cases"):
                store.export()
        self.assets.rename(self.root / "relocated-assets")
        with MiniWoBRunStore(self.path, readonly=True) as reader:
            partial = reader.export(allow_partial=True)
            self.assertEqual(partial, incoming)
            verified = replay_miniwob(self.suite, partial, allow_partial=True)
            self.assertEqual((verified["recorded_episodes"], verified["planned_episodes"]), (1, 3))
            self.assertEqual(partial["episodes"][0]["raw_reward"], -1.0)
            self.assertEqual(reader.status()["queued"], 2)
        self.browser.assert_not_called()
        with MiniWoBRunStore(self.path) as worker:
            self.assertEqual(worker.run()["completed"], 2)
            self.assertEqual(worker.export(allow_partial=True), worker.export())

    def test_workers_with_other_packages_or_chromium_leave_the_queue_unchanged(self):
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.run(limit=1)["completed"], 1)
            before = store.status()
            with patch(
                "webagentbench.miniwob_store._runtime_versions",
                return_value={**PACKAGES, "numpy": "2.0.0"},
            ):
                with self.assertRaisesRegex(ValueError, "package versions differ"):
                    store.run()
            self.assertEqual(store.status(), before)

            @contextmanager
            def different_chromium(*args):
                yield {**RUNTIME, "chromium": "161.0"}, _episode_fixture

            self.browser.side_effect = different_chromium
            with self.assertRaisesRegex(ValueError, "requires Chromium"):
                store.run()
            self.assertEqual(store.status(), before)

    def test_cancel_and_requeue_fence_late_results_and_preserve_the_official_case(self):
        subset = partition_miniwob_suite(self.suite, (0, 3))
        original = _episode_fixture(subset.cases[0])
        incoming = _report(subset, RUNTIME, [original])
        with MiniWoBRunStore(self.path) as operator, MiniWoBRunStore(self.path) as worker:
            status = operator.status()
            runtime = operator._bind_runtime(status["workload_id"], RUNTIME["chromium"])
            claim = worker._claim_next(self.suite, 30)
            selected = operator.jobs(state="leased")["jobs"][0]
            identifier = selected["job_id"]
            self.assertTrue(operator.cancel(identifier))
            self.assertFalse(operator.cancel(identifier))
            self.assertEqual(operator.status()["cancelled"], 1)
            self.assertEqual(operator.status()["leased"], 0)
            self.assertEqual(operator.preview()["eligible"], 2)
            self.assertFalse(worker._commit(claim, runtime, original))
            self.assertFalse(worker._record_worker_failure(claim, runtime, "exited"))
            with self.assertRaisesRegex(ValueError, "cannot import a cancelled case"):
                operator.import_trace(incoming)
            control = operator.jobs(state="cancelled")["jobs"][0]["control"]
            self.assertEqual((control["sequence"], control["transition"]), (1, "cancelled"))
            self.assertTrue(operator.requeue(identifier))
            self.assertFalse(operator.requeue(identifier))
            first = operator.preview(limit=1)["selected"][0]
            self.assertEqual((first["job_id"], first["seed"]), (identifier, selected["seed"]))
            self.assertEqual(worker.run()["completed"], 3)
            expected = _report(
                self.suite, RUNTIME, [_episode_fixture(case) for case in self.suite.cases]
            )
            self.assertEqual(operator.export(), expected)
            self.assertEqual(operator.verify()["completed"], 3)
            with self.assertRaisesRegex(ValueError, "already has committed evidence"):
                operator.cancel(identifier)
            operator.connection.execute(
                "UPDATE case_controls SET control_id = 'changed' WHERE sequence = 1"
            )
            with self.assertRaisesRegex(
                ValueError, "job control disagrees with its sealed history"
            ):
                operator.verify()

    def test_cli_controls_change_the_next_official_claim_using_its_job_id(self):
        with MiniWoBRunStore(self.path, readonly=True) as inspector:
            original = inspector.preview(limit=1)["selected"][0]

        def cli(command, *arguments):
            with redirect_stdout(StringIO()) as stdout:
                main(["benchmark", command, str(self.path), *arguments])
            return json.loads(stdout.getvalue())

        identifier = original["job_id"]
        self.assertEqual(cli("miniwob-cancel", identifier), {"job_id": identifier, "changed": True})
        held = cli("miniwob-jobs", "--state", "cancelled")["jobs"]
        self.assertEqual([row["job_id"] for row in held], [identifier])
        following = cli("miniwob-work", "--dry-run", "--limit", "1")["selected"][0]
        self.assertEqual(following["case_id"], "02-negative")
        self.assertEqual(
            cli("miniwob-requeue", identifier), {"job_id": identifier, "changed": True}
        )
        self.assertEqual(cli("miniwob-work", "--dry-run", "--limit", "1")["selected"], [original])

    def test_job_status_reads_bound_results_and_live_or_expired_claims(self):
        subset = partition_miniwob_suite(self.suite, (1, 2))
        incoming = _report(subset, RUNTIME, [_episode_fixture(subset.cases[0])])
        with (
            MiniWoBRunStore(self.path) as operator,
            MiniWoBRunStore(self.path, readonly=True) as observer,
            patch("webagentbench.miniwob_store._now_ms", return_value=1000) as clock,
        ):
            claim = operator._claim_next(self.suite, 1)
            operator.import_trace(incoming)
            report = observer.jobs()
            leased, completed, pending = report["jobs"]
            self.assertEqual(report["suite_id"], self.suite.id)
            self.assertEqual(
                [row["state"] for row in report["jobs"]], ["leased", "completed", "queued"]
            )
            self.assertEqual(leased["lease_expires_at_ms"], 2000)
            self.assertEqual(completed["outcome"]["status"], "terminal_negative")
            self.assertEqual(completed["outcome"]["raw_reward"], -1.0)
            self.assertIsNone(pending["outcome"])
            self.assertNotIn(claim.token, json_text(report))
            clock.return_value = 2000
            expired = observer.jobs(state="expired")["jobs"]
            self.assertEqual(expired, [dict(leased, state="expired")])
            self.assertEqual(observer.jobs(state="completed")["jobs"], [completed])
            with self.assertRaisesRegex(ValueError, "Unknown MiniWoB job state"):
                observer.jobs(state="other")
        self.browser.assert_not_called()

    def test_claim_replacement_fences_a_late_result(self):
        with MiniWoBRunStore(self.path) as first, MiniWoBRunStore(self.path) as next_worker:
            snapshot = first._load_snapshot()
            runtime_id = first._bind_runtime(snapshot.workload_id, RUNTIME["chromium"])
            with patch("webagentbench.miniwob_store._now_ms", return_value=1000):
                early = first._claim_next(self.suite, 1)
                self.assertEqual(next_worker.status()["leased"], 1)
                self.assertEqual(next_worker.status()["queued"], 2)
            with patch("webagentbench.miniwob_store._now_ms", return_value=2001):
                replacement = next_worker._claim_next(self.suite, 1)
                self.assertEqual(early.position, replacement.position)
                self.assertNotEqual(early.token, replacement.token)
                episode = _episode_fixture(self.suite.cases[early.position])
                self.assertFalse(first._commit(early, runtime_id, episode))
                self.assertEqual(first.status()["leased"], 1)
                self.assertTrue(next_worker._commit(replacement, runtime_id, episode))
                self.assertEqual(first.status()["completed"], 1)

    def test_recording_worker_failures_upgrades_old_queues_without_losing_results(self):
        with (
            MiniWoBRunStore(self.path) as store,
            patch("webagentbench.miniwob_store._now_ms", return_value=1000) as clock,
        ):
            self.assertEqual(store.run(limit=1)["completed"], 1)
            store.connection.execute("DROP TABLE case_controls")
            store.connection.execute("DROP TABLE execution_timings")
            store.connection.execute("DROP TABLE worker_failures")
            store.connection.execute("PRAGMA user_version = 1")
            self.assertEqual(store.verify()["completed"], 1)
            runtime_id = store._load_snapshot().runtime_id
            stale = store._claim_next(self.suite, 1)
            clock.return_value = 2000
            current = store._claim_next(self.suite, 1)
            self.assertFalse(store._record_worker_failure(stale, runtime_id, "exited"))
            self.assertEqual(store._format()[1], 1)
            self.assertIsNone(store.jobs(state="leased")["jobs"][0]["worker_failure"])
            self.assertTrue(store._record_worker_failure(current, runtime_id, "deadline"))
            self.assertEqual(store._format()[1], 4)
            clock.return_value = 2500
            retry = store._claim_next(self.suite, 1)
            self.assertTrue(store._record_worker_failure(retry, runtime_id, "exited"))
            retained = {"kind": "exited", "count": 2, "recorded_at_ms": 2500}
            job = store.jobs(state="queued")["jobs"][0]
            self.assertEqual(job["worker_failure"], retained)
            self.assertIsNone(job["outcome"])
            self.assertEqual(store.status()["completed"], 1)
            self.assertEqual(store.run()["completed"], 2)
            self.assertEqual(store.jobs(state="completed")["jobs"][1]["worker_failure"], retained)
            episodes = store.export()["episodes"]
            self.assertEqual([row["raw_reward"] for row in episodes], [1.0, -1.0, 0.0])
            self.assertEqual(store.verify()["completed"], 3)
            store.connection.execute("UPDATE worker_failures SET recorded_at_ms = 3000")
            with self.assertRaisesRegex(ValueError, "worker failure.*checksum"):
                store.jobs()
            with self.assertRaisesRegex(ValueError, "worker failure.*checksum"):
                store.verify()

    def test_import_skips_retained_cases_and_fences_the_running_worker(self):
        subset = partition_miniwob_suite(self.suite, (0, 2))
        incoming = _report(subset, RUNTIME, [_episode_fixture(case) for case in subset.cases])
        self.assets.rename(self.root / "moved-assets")
        with MiniWoBRunStore(self.path) as worker, MiniWoBRunStore(self.path) as dispatch:
            snapshot = worker._load_snapshot()
            runtime_id = worker._bind_runtime(snapshot.workload_id, RUNTIME["chromium"])
            claim = worker._claim_next(snapshot.suite, 60)
            receipt = dispatch.import_trace(incoming)
            self.assertEqual(
                receipt,
                {
                    "source_run_id": incoming["run_id"],
                    "imported": 2,
                    "already_recorded": 0,
                    "revoked_leases": 1,
                },
            )
            self.assertFalse(worker._commit(claim, runtime_id, incoming["episodes"][0]))
            repeated = dispatch.import_trace(incoming)
            self.assertEqual(
                repeated, dict(receipt, imported=0, already_recorded=2, revoked_leases=0)
            )
            self.assertEqual(dispatch.verify()["completed"], 2)
            self.browser.assert_not_called()
            resumed = worker.run()
            self.assertEqual(resumed, {"claimed": 1, "completed": 1, "discarded": 0})
            expected = _report(
                self.suite, RUNTIME, [_episode_fixture(case) for case in self.suite.cases]
            )
            self.assertEqual(worker.export(), expected)

    def test_conflicting_import_rolls_back_new_results_and_lease_revocation(self):
        subset = partition_miniwob_suite(self.suite, (1, 2))
        prior = _episode_fixture(subset.cases[0])
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.import_trace(_report(subset, RUNTIME, [prior]))["imported"], 1)
            claim = store._claim_next(self.suite, 60)
            before = store.status()
            alternate = _episode_fixture(subset.cases[0])
            alternate.update(reward=1.0, raw_reward=1.0)
            alternate["steps"][0]["after"].update(reward=1.0, raw_reward=1.0)
            first = _episode_fixture(self.suite.cases[0])
            included = replace(self.suite, cases=self.suite.cases[:2])
            incoming = _report(included, RUNTIME, [first, alternate])
            replay_miniwob(included, incoming)
            with self.assertRaisesRegex(ValueError, "conflicts for case '02-negative'"):
                store.import_trace(incoming)
            self.assertEqual(store.status(), before)
            runtime_id = store._load_snapshot().runtime_id
            self.assertTrue(store._commit(claim, runtime_id, first))
            self.assertEqual(store.verify()["completed"], 2)

    def test_import_refuses_changed_runtime_forged_receipt_or_damaged_assets(self):
        subset = partition_miniwob_suite(self.suite, (1, 2))
        episode = _episode_fixture(subset.cases[0])
        with MiniWoBRunStore(self.path) as store:
            original = store.status()
            wrong_packages = _report(subset, {**RUNTIME, "numpy": "2.4.0"}, [episode])
            with self.assertRaisesRegex(ValueError, "package versions differ"):
                store.import_trace(wrong_packages)
            forged = _report(subset, RUNTIME, [episode])
            forged["run_id"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "checksum"):
                store.import_trace(forged)
            self.assertEqual(store.status(), original)
            store.connection.execute("UPDATE fixtures SET content = ?", (b"damaged",))
            with self.assertRaisesRegex(ValueError, "asset checksum"):
                store.import_trace(_report(subset, RUNTIME, [episode]))
            self.assertEqual(store.status(), original)
            store.connection.execute("UPDATE fixtures SET content = ?", (BODY,))
            store._bind_runtime(original["workload_id"], RUNTIME["chromium"])
            wrong_chromium = _report(subset, {**RUNTIME, "chromium": "161.0"}, [episode])
            with self.assertRaisesRegex(ValueError, "requires Chromium"):
                store.import_trace(wrong_chromium)
            self.assertEqual(store.verify()["completed"], 0)

    def test_cli_import_persists_verified_shard_without_opening_a_browser(self):
        subset = partition_miniwob_suite(self.suite, (0, 2))
        incoming = _report(subset, RUNTIME, [_episode_fixture(case) for case in subset.cases])
        fragment = self.root / "fragment.json"
        fragment.write_text(json_text(incoming), encoding="ascii")
        with redirect_stdout(StringIO()) as stream:
            main(["benchmark", "miniwob-import", str(self.path), str(fragment)])
        self.assertEqual(
            json.loads(stream.getvalue()),
            {
                "source_run_id": incoming["run_id"],
                "imported": 2,
                "already_recorded": 0,
                "revoked_leases": 0,
            },
        )
        with MiniWoBRunStore(self.path, readonly=True) as store:
            self.assertEqual(store.verify()["completed"], 2)
            self.assertEqual(store.status()["runtime"], RUNTIME)
        self.browser.assert_not_called()

    def test_cli_roundtrips_an_unfinished_queue_against_the_original_manifest(self):
        manifest = self.root / "suite.json"
        trace = self.root / "checkpoint.json"
        manifest.write_text(json_text(self.suite.to_dict()), encoding="ascii")
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.run(limit=1)["completed"], 1)
        with redirect_stdout(StringIO()) as exported:
            main(["benchmark", "miniwob-export", str(self.path), "--allow-partial"])
        trace.write_text(exported.getvalue(), encoding="ascii")
        with redirect_stdout(StringIO()) as verified:
            main(["benchmark", "miniwob-replay", str(manifest), str(trace), "--allow-partial"])
        receipt = json.loads(verified.getvalue())
        self.assertEqual((receipt["planned_episodes"], receipt["recorded_episodes"]), (3, 1))
        self.assertEqual(receipt["planned_suite_id"], self.suite.id)
        self.assertEqual(receipt["run_id"], json.loads(exported.getvalue())["run_id"])

    def test_cli_filters_queue_jobs_and_includes_verified_results(self):
        subset = partition_miniwob_suite(self.suite, (1, 2))
        incoming = _report(subset, RUNTIME, [_episode_fixture(subset.cases[0])])
        with MiniWoBRunStore(self.path) as store:
            store.import_trace(incoming)
        with redirect_stdout(StringIO()) as stream:
            main(["benchmark", "miniwob-jobs", str(self.path), "--state", "completed"])
        report = json.loads(stream.getvalue())
        self.assertEqual(report["suite_id"], self.suite.id)
        self.assertEqual(len(report["jobs"]), 1)
        job = report["jobs"][0]
        self.assertEqual((job["case_id"], job["state"]), ("02-negative", "completed"))
        self.assertEqual(job["outcome"]["raw_reward"], -1.0)
        self.browser.assert_not_called()

    def test_cli_passes_the_claim_budget_and_process_deadline_to_the_store(self):
        with (
            patch.object(MiniWoBRunStore, "run", return_value={"claimed": 1}) as run,
            redirect_stdout(StringIO()) as stream,
        ):
            main(
                [
                    "benchmark",
                    "miniwob-work",
                    str(self.path),
                    "--limit",
                    "1",
                    "--lease-seconds",
                    "20",
                    "--worker-timeout",
                    "10",
                    "--run-timeout",
                    "15",
                    "--retry-order",
                    "fewest-failures",
                    "--max-attempts",
                    "2",
                    "--shard",
                    "1/2",
                ]
            )
        run.assert_called_once_with(
            limit=1,
            lease_seconds=20,
            worker_timeout=10,
            run_timeout=15,
            retry_order="fewest-failures",
            max_attempts=2,
            shard=(1, 2),
        )
        self.assertEqual(json.loads(stream.getvalue()), {"claimed": 1})
        self.browser.assert_not_called()

    def test_cli_exports_a_shard_and_its_sealed_manifest_from_the_same_queue(self):
        args = [str(self.path), "--shard", "1/2"]
        with redirect_stdout(StringIO()) as work:
            main(["benchmark", "miniwob-work", *args])
        self.assertEqual(json.loads(work.getvalue())["completed"], 1)
        with redirect_stdout(StringIO()) as manifest:
            main(["benchmark", "miniwob-export", *args, "--suite"])
        subset = MiniWoBSuite.from_dict(json.loads(manifest.getvalue()))
        self.assertEqual(subset, partition_miniwob_suite(self.suite, (1, 2)))
        with redirect_stdout(StringIO()) as exported:
            main(["benchmark", "miniwob-export", *args])
        trace = json.loads(exported.getvalue())
        self.assertEqual(replay_miniwob(subset, trace)["episodes"], 1)
        self.assertEqual(trace["episodes"][0]["raw_reward"], -1.0)

    def test_invalid_worker_episode_never_commits_and_releases_its_lease(self):
        with MiniWoBRunStore(self.path) as store:
            self.assertEqual(store.run(limit=1)["completed"], 1)

            @contextmanager
            def invalid(*args):
                def execute(case):
                    episode = _episode_fixture(case)
                    episode["id"] = "different-id"
                    return episode

                yield RUNTIME, execute

            self.browser.side_effect = invalid
            with self.assertRaisesRegex(ValueError, "case identity"):
                store.run()
            self.assertEqual(store.status()["queued"], 2)
            self.assertEqual(store.status()["leased"], 0)
            self.assertEqual(store.verify()["completed"], 1)
            self.browser.side_effect = _session
            self.assertEqual(store.run()["completed"], 2)

    def test_verify_rejects_tampered_fixtures_and_episode_checksums(self):
        with MiniWoBRunStore(self.path) as store:
            store.run()
            store.connection.execute("UPDATE fixtures SET content = ?", (b"changed",))
            with self.assertRaisesRegex(ValueError, "asset checksum"):
                store.verify()
            store.connection.execute("UPDATE fixtures SET content = ?", (BODY,))
            store.connection.execute("UPDATE cases SET episode = '{}' WHERE position = 0")
            with self.assertRaisesRegex(ValueError, "episode checksum"):
                store.export()


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable")
class OfficialMiniWoBStoreTests(unittest.TestCase):
    def test_worker_process_exit_and_resume_match_uninterrupted_chromium(self):
        suite = _suite(
            [
                _case("01-button", 42),
                _case("02-cutoff", 42, task="click-button-sequence"),
                _case("03-password", 73, task="enter-password", max_actions=3),
            ]
        )
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
        expected = run_miniwob(suite, assets)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "official.sqlite"
            with MiniWoBRunStore(path, create=True) as store:
                store.initialize(suite, assets)
            crash = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    """
import os
import sys
from pathlib import Path
from webagentbench import MiniWoBRunStore
import webagentbench.miniwob as runtime

execute = runtime._execute_case
def interrupt(page, case, *args):
    if case.identifier == '02-cutoff':
        os._exit(71)
    return execute(page, case, *args)
runtime._execute_case = interrupt
with MiniWoBRunStore(Path(sys.argv[1])) as store:
    store.run(lease_seconds=5)
""",
                    str(path),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=35,
            )
            self.assertEqual(crash.returncode, 71, crash.stderr)
            with MiniWoBRunStore(path) as store:
                before = store.status()
                self.assertEqual(before["completed"], 1)
                self.assertEqual(before["leased"] + before["expired"], 1)
                expiry = store.connection.execute(
                    "SELECT expires_at_ms FROM worker_leases"
                ).fetchone()[0]
                with patch("webagentbench.miniwob_store._now_ms", return_value=expiry + 1):
                    self.assertEqual(store.run(limit=1)["completed"], 1)
                self.assertEqual(store.run()["completed"], 1)
                self.assertEqual(store.verify()["completed"], 3)
                self.assertEqual(store.export(), expected)
