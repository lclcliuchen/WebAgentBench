import json
import os
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import patch

from test_browsergym import _FIXTURE, _cutoff_trace, _inputs

from webagentbench import BrowserGymRunStore, BrowserGymTrace
from webagentbench.browser_worker import _WorkerStopped
from webagentbench.browsergym import _case_evidence, _identity, _Images
from webagentbench.browsergym_runtime import _BrowserGymCaseError
from webagentbench.browsergym_store import _evidence_id
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


class BrowserGymStoreTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "browsergym.db"
        self.store = self.enterContext(BrowserGymRunStore(self.path, create=True))
        self.trace = _cutoff_trace()
        self.report = self.trace.to_dict()
        case = self.trace.suite.cases[0]
        self.suite = replace(
            self.trace.suite,
            cases=(case, replace(case, case_id="second-cutoff", seed=case.seed + 1)),
        )
        self.enterContext(
            patch(
                "webagentbench.browsergym_store._check_dependencies",
                return_value=self.report["runtime"]["packages"],
            )
        )
        self.started, self.executed = [], []
        self.enterContext(patch("webagentbench.browsergym_store._open_browsergym", self.browser_session))

    def initialize(self):
        return self.store.initialize(self.trace.dataset, self.trace.plan, self.suite)

    def execute(self, case, add_image):
        self.executed.append(case.case_id)
        row = self.report["cases"][0]
        image_id = row["reset"]["image_id"]
        add_image(image_id, self.trace.png(image_id))
        return {"reset": row["reset"], "steps": row["steps"]}

    @contextmanager
    def browser_session(self, plan):
        self.started.append(plan.id)
        yield self.report["runtime"]["chromium"], self.execute

    def test_seals_inputs_and_exports_native_trace_in_suite_order(self):
        self.assertTrue(self.initialize())
        self.assertFalse(self.initialize())
        with self.assertRaisesRegex(ValueError, "different workload"):
            self.store.initialize(self.trace.dataset, self.trace.plan, self.trace.suite)
        self.assertEqual(self.store.status()["queued"], 2)
        self.assertEqual(self.store.verify()["completed"], 0)
        with self.assertRaisesRegex(ValueError, "pending"):
            self.store.export()
        self.assertEqual(self.store.run(limit=0)["claimed"], 0)
        self.assertEqual(self.started, [])

        self.assertEqual(self.store.run(limit=1), {"claimed": 1, "completed": 1, "discarded": 0})
        self.assertEqual(self.store.verify()["completed"], 1)
        partial = self.store.export(allow_partial=True)
        self.assertEqual(partial.suite.id, self.trace.suite.id)
        self.assertEqual(partial.to_dict(), self.trace.to_dict())
        with self.assertRaisesRegex(ValueError, "pending"):
            self.store.export()
        with BrowserGymRunStore(self.path) as resumed:
            self.assertEqual(resumed.run(), {"claimed": 1, "completed": 1, "discarded": 0})
            archive = resumed.export()
        self.assertEqual(self.started, [self.trace.plan.id] * 2)
        self.assertEqual(self.executed, [case.case_id for case in self.suite.cases])
        self.assertEqual(self.store.status()["images"], 1)
        self.assertEqual(self.store.run()["claimed"], 0)
        self.assertEqual(len(self.started), 2)

        images, cases = _Images(), []
        for case in self.suite.cases:
            cases.append(_case_evidence(case, self.execute(case, images.add)))
        expected = _identity(
            self.trace.dataset, self.trace.plan, self.suite, self.report["runtime"], cases
        )
        self.assertEqual(archive.to_dict(), expected)
        path = self.path.with_name("archive.json")
        archive.save(path)
        self.assertEqual(BrowserGymTrace.load(path).to_dict(), expected)

    def test_expired_worker_cannot_publish_a_reclaimed_case(self):
        self.initialize()
        runtime = self.store._bind_chromium(
            self.store.status()["workload_id"], self.report["runtime"]["chromium"]
        )
        with patch("webagentbench.browsergym_store._now_ms", return_value=1_000):
            first = self.store._claim_next(self.suite, 1)
            self.assertEqual(self.store.status()["leased"], 1)
        with (
            patch("webagentbench.browsergym_store._now_ms", return_value=2_000),
            BrowserGymRunStore(self.path) as resumed,
        ):
            self.assertEqual(resumed.status()["expired"], 1)
            current = resumed._claim_next(self.suite, 90)
            self.assertEqual(current.position, first.position)
            self.assertNotEqual(current.token, first.token)
            images = _Images()
            row = _case_evidence(self.suite.cases[0], self.execute(self.suite.cases[0], images.add))
            self.assertFalse(self.store._commit(first, runtime, row, images, elapsed_us=40))
            self.assertFalse(self.store._record_failure(first, runtime, "deadline", elapsed_us=50))
            self.assertEqual(resumed.status()["images"], 0)
            self.assertTrue(resumed._commit(current, runtime, row, images))
        self.assertEqual(self.store.verify()["completed"], 1)
        self.assertEqual(self.store.verify()["timing_records"], 0)

    def test_checkpoint_preserves_the_verified_image_trace_and_timing_history(self):
        self.initialize()
        self.assertEqual(self.store.run(limit=1)["completed"], 1)
        claim = self.store._claim_next(self.suite, 90)
        partial = self.store.export(allow_partial=True)
        timing = self.store.execution_report(details=True)
        destination = self.path.with_name("checkpoint.sqlite")
        receipt = self.store.checkpoint(destination)
        self.assertEqual(
            (receipt["completed"], receipt["images"], receipt["cleared_leases"]), (1, 1, 1)
        )
        self.assertEqual(self.store.status()["leased"], 1)
        with BrowserGymRunStore(destination) as restored:
            self.assertEqual(restored.export(allow_partial=True).id, partial.id)
            self.assertEqual(restored.execution_report(details=True), timing)
            self.assertEqual(restored.status()["leased"], 0)
            self.assertEqual(restored.verify_checkpoint(receipt)["images"], 1)
            self.assertEqual(restored.run()["completed"], 1)
            completed = restored.export()
        self.store._release_claim(claim.position, claim.token)
        self.assertEqual(self.store.run()["completed"], 1)
        original = self.store.export()
        self.assertEqual(original.id, completed.id)
        for case in completed.to_dict()["cases"]:
            image_id = case["reset"]["image_id"]
            self.assertEqual(original.png(image_id), completed.png(image_id))

    def test_cli_checkpoints_a_browsergym_queue_before_it_has_results(self):
        self.initialize()
        destination = self.path.with_name("waiting.sqlite")
        argv = ["benchmark", "browsergym-checkpoint", str(self.path), str(destination)]
        with redirect_stdout(StringIO()) as stdout:
            main(argv)
        receipt = json.loads(stdout.getvalue())
        self.assertEqual(
            (receipt["completed"], receipt["cases"], receipt["cleared_leases"]), (0, 2, 0)
        )
        receipt_path = self.path.with_name("checkpoint-receipt.json")
        receipt_path.write_text(stdout.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "browsergym-verify-checkpoint", str(destination), str(receipt_path)])
        self.assertEqual(
            json.loads(stdout.getvalue())["database_sha256"], receipt["database_sha256"]
        )
        with BrowserGymRunStore(destination, readonly=True) as copy:
            self.assertEqual(copy.status()["queued"], 2)
            self.assertEqual(copy.verify()["workload_id"], receipt["workload_id"])
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as rejected:
            main(argv)
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("requires an unused destination", stderr.getvalue())

    def test_interrupted_worker_releases_claim_and_incompatible_browser_is_rejected(self):
        self.initialize()
        with patch.object(self, "execute", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.store.run(limit=1)
        self.assertEqual(self.store.status()["leased"], 0)
        self.assertEqual(self.store.verify()["completed"], 0)
        with patch.dict(self.report["runtime"], {"chromium": "other-build"}):
            with self.assertRaisesRegex(ValueError, "requires Chromium test-core"):
                self.store.run(limit=1)
        self.assertEqual(self.store.run(limit=1)["completed"], 1)

    def test_case_failures_leave_other_work_available_and_bounded_retry_can_recover(self):
        self.initialize()
        healthy = self.execute

        def fail_one(case, add_image):
            episode = healthy(case, add_image)
            if case == self.suite.cases[0]:
                raise _BrowserGymCaseError("deadline", "Browser observation deadline")
            return episode

        with patch.object(self, "execute", side_effect=fail_one):
            self.assertEqual(
                self.store.run(), {"claimed": 2, "completed": 1, "discarded": 0, "failed": 1}
            )
            self.assertEqual(self.store.status()["failed"], 1)
            self.assertEqual(self.store.verify()["images"], 1)
            self.assertEqual(self.store.run()["claimed"], 0)
            self.assertEqual(self.store.run(retry_failed=True, max_attempts=2)["failed"], 1)
            self.assertEqual(self.store.run(retry_failed=True, max_attempts=2)["claimed"], 0)
        with BrowserGymRunStore(self.path) as worker:
            self.assertEqual(worker.run(retry_failed=True, max_attempts=3)["completed"], 1)
            self.assertEqual(worker.verify()["failure_records"], 2)
            self.assertEqual(worker.export().suite.id, self.suite.id)
            self.assertEqual(worker.status()["pending"], 0)
            self.assertEqual(
                worker.status()["last_failures"],
                [{"case_id": self.suite.cases[0].case_id, "attempt": 2, "kind": "deadline"}],
            )

    def test_worker_disconnect_records_the_case_and_leaves_the_rest_queued(self):
        self.initialize()
        with patch.object(
            self,
            "execute",
            side_effect=_BrowserGymCaseError("disconnected", "Chromium exited"),
        ):
            self.assertEqual(self.store.run()["failed"], 1)
        state = self.store.status()
        self.assertEqual((state["failed"], state["queued"], state["images"]), (1, 1, 0))
        self.assertEqual(self.store.run()["completed"], 1)
        self.assertEqual(self.store.run(retry_failed=True)["completed"], 1)

    def test_fewest_failures_order_preserves_shards_and_publishes_in_suite_order(self):
        first, second = self.suite.cases
        third = replace(first, case_id="third-cutoff", seed=second.seed + 1)
        self.suite = replace(self.suite, cases=(first, second, third))
        self.initialize()
        with patch.object(
            self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
        ):
            self.assertEqual(self.store.run(limit=1)["failed"], 1)
            self.assertEqual(self.store.run(limit=1, retry_failed=True)["failed"], 1)
            self.assertEqual(self.store.run(limit=1, shard=(1, 3))["failed"], 1)
        self.assertEqual([row["attempt"] for row in self.store.status()["last_failures"]], [2, 1])
        self.assertEqual(
            self.store.run(limit=1, retry_failed=True, retry_order="fewest-failures", shard=(0, 2))[
                "completed"
            ],
            1,
        )
        self.assertEqual(
            self.store.run(retry_failed=True, retry_order="fewest-failures")["completed"], 2
        )
        self.assertEqual(self.executed, [third.case_id, second.case_id, first.case_id])
        self.assertEqual(self.store.export().suite.cases, (first, second, third))

    def test_fewest_failures_order_attempts_each_failed_case_only_once_per_invocation(self):
        self.initialize()
        with patch.object(
            self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
        ):
            receipt = self.store.run(retry_failed=True, retry_order="fewest-failures")
        self.assertEqual((receipt["claimed"], receipt["failed"]), (2, 2))
        self.assertEqual([row["attempt"] for row in self.store.status()["last_failures"]], [1, 1])
        with self.assertRaisesRegex(ValueError, "retry order"):
            self.store.run(limit=0, retry_order="unknown")

    def test_preview_matches_claim_order_and_filters_active_or_cancelled_jobs(self):
        first, second = self.suite.cases
        third = replace(first, case_id="third-cutoff", seed=second.seed + 1)
        fourth = replace(first, case_id="fourth-cutoff", seed=second.seed + 2)
        self.suite = replace(self.suite, cases=(first, second, third, fourth))
        self.initialize()
        with patch.object(
            self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
        ):
            self.assertEqual(self.store.run(limit=1)["failed"], 1)
        self.store.cancel(self.store.jobs()["jobs"][1]["job_id"])
        with patch("webagentbench.browsergym_store._now_ms", return_value=1000):
            self.store._claim_next(self.suite, 90, shard=(2, 4))
            self.store._claim_next(self.suite, 1, shard=(3, 4))
        prior = self.path.read_bytes()
        options = {"retry_failed": True, "retry_order": "fewest-failures"}
        with (
            patch("webagentbench.browsergym_store._now_ms", return_value=2000),
            BrowserGymRunStore(self.path, readonly=True) as reader,
        ):
            selection = reader.preview(limit=1, **options)
            self.assertEqual(selection["eligible"], 2)
            self.assertEqual(selection["selected"][0]["case_id"], fourth.case_id)
            self.assertTrue(selection["selected"][0]["reclaims_expired_lease"])
            self.assertEqual(reader.preview(limit=0, **options)["selected"], [])
            self.assertEqual(reader.preview(max_attempts=1, **options)["eligible"], 1)
            retry = reader.preview(shard=(0, 2), **options)["selected"]
            self.assertEqual(
                [(job["case_id"], job["prior_failures"]) for job in retry], [(first.case_id, 1)]
            )
            self.assertEqual(self.path.read_bytes(), prior)
            self.assertEqual(self.store.run(limit=1, **options)["completed"], 1)
        self.assertEqual(self.executed, [fourth.case_id])

    def test_original_store_is_readable_and_upgrades_without_changing_completed_evidence(self):
        self.initialize()
        self.store.run(limit=1)
        workload = self.store.status()["workload_id"]
        self.store.connection.execute("DROP TABLE case_failures")
        self.store.connection.execute("DROP TABLE case_controls")
        self.store.connection.execute("DROP TABLE case_timings")
        self.store.connection.execute("PRAGMA user_version = 1")
        with BrowserGymRunStore(self.path, readonly=True) as older:
            self.assertEqual(older.verify()["completed"], 1)
            self.assertEqual(older.status()["last_failures"], [])
            self.assertEqual(older.preview()["selected"][0]["case_id"], self.suite.cases[1].case_id)
        self.assertEqual(self.store._format()[1], 1)
        self.assertEqual(self.store.run()["completed"], 1)
        self.assertEqual(self.store._format()[1], 4)
        self.assertEqual(self.store.verify()["timing_records"], 1)
        self.assertEqual(self.store.status()["workload_id"], workload)
        self.assertEqual(self.store.export().suite.id, self.suite.id)

    def test_cancel_revokes_leases_until_requeued_and_fences_late_writes(self):
        self.initialize()
        first, second = self.store.jobs()["jobs"]
        self.assertEqual(first["state"], "queued")
        runtime = self.store._bind_chromium(
            self.store.status()["workload_id"], self.report["runtime"]["chromium"]
        )
        claim = self.store._claim_next(self.suite, 90)
        with BrowserGymRunStore(self.path) as operator:
            self.assertTrue(operator.cancel(first["job_id"]))
            self.assertFalse(operator.cancel(first["job_id"]))
            self.assertEqual(operator.status()["cancelled"], 1)
            self.assertEqual(operator.status()["leased"], 0)
        images = _Images()
        case = self.suite.cases[0]
        evidence = _case_evidence(case, self.execute(case, images.add))
        self.assertFalse(self.store._commit(claim, runtime, evidence, images))
        self.assertFalse(self.store._record_failure(claim, runtime, "deadline"))
        self.assertEqual(self.store.run()["completed"], 1)
        self.assertEqual(self.store.status()["pending"], 1)
        self.assertEqual(
            self.store.export(allow_partial=True).suite.cases[0].case_id, second["case_id"]
        )
        with self.assertRaisesRegex(ValueError, "committed evidence"):
            self.store.cancel(second["job_id"])
        with self.assertRaisesRegex(ValueError, "sealed workload"):
            self.store.requeue("different-workload")
        self.assertTrue(self.store.requeue(first["job_id"]))
        self.assertFalse(self.store.requeue(first["job_id"]))
        self.assertEqual(self.store.run()["completed"], 1)
        self.assertEqual(self.store.export().suite.id, self.suite.id)
        self.assertEqual(self.store.verify()["control_events"], 2)
        self.assertEqual(self.store.jobs()["jobs"][0]["job_id"], first["job_id"])

    def test_version_two_failures_survive_job_control_upgrade_and_integrity_checks(self):
        self.initialize()
        with patch.object(
            self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
        ):
            self.store.run(limit=1)
        self.store.connection.execute("DROP TABLE case_controls")
        self.store.connection.execute("DROP TABLE case_timings")
        self.store.connection.execute("PRAGMA user_version = 2")
        job = self.store.jobs()["jobs"][0]
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.store._format()[1], 2)
        self.assertTrue(self.store.cancel(job["job_id"]))
        self.assertEqual(self.store.verify()["failure_records"], 1)
        self.assertEqual(self.store.verify()["control_events"], 1)
        self.assertEqual(self.store._format()[1], 4)
        self.store.connection.execute("UPDATE case_controls SET control_id = 'changed'")
        with self.assertRaisesRegex(ValueError, "sealed history"):
            self.store.verify()

    def test_timing_tracks_durable_failure_and_retry_without_changing_the_trace(self):
        self.initialize()
        elapsed = patch(
            "webagentbench.browsergym_store.monotonic_ns", side_effect=[1000, 42000, 50000, 139000]
        )
        with elapsed:
            with patch.object(
                self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
            ):
                self.assertEqual(self.store.run(limit=1)["failed"], 1)
            self.assertEqual(self.store.run(limit=1, retry_failed=True)["completed"], 1)
        records = self.store._timings()
        self.assertEqual(
            [
                (row["position"], row["attempt"], row["failure_kind"], row["elapsed_us"])
                for row in records
            ],
            [(0, 1, "deadline", 41), (0, 2, None, 89)],
        )
        self.assertEqual(self.store.export(allow_partial=True).to_dict(), self.trace.to_dict())
        self.assertEqual(self.store.verify()["timing_records"], 2)
        self.store.connection.execute("UPDATE case_timings SET event_id = 'different-event'")
        with self.assertRaisesRegex(ValueError, "timing disagrees"):
            self.store.verify()

    def test_timing_write_and_outcome_publish_share_one_transaction(self):
        self.initialize()
        with (
            patch("webagentbench.browsergym_store._save_timing", side_effect=ValueError("disk write")),
            self.assertRaisesRegex(ValueError, "disk write"),
        ):
            self.store.run(limit=1)
        verified = self.store.verify()
        self.assertEqual(
            (verified["completed"], verified["images"], verified["timing_records"]), (0, 0, 0)
        )
        self.assertEqual(self.store.status()["leased"], 0)
        self.assertEqual(self.store.run(limit=1)["completed"], 1)

    def test_execution_report_distinguishes_imported_results_from_measured_attempts(self):
        self.initialize()
        self.store.import_trace(self.trace)
        with patch(
            "webagentbench.browsergym_store.monotonic_ns", side_effect=[0, 33_000, 33_000, 121_000]
        ):
            with patch.object(
                self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
            ):
                self.assertEqual(self.store.run()["failed"], 1)
            self.assertEqual(self.store.run(retry_failed=True)["completed"], 1)

        with BrowserGymRunStore(self.path, readonly=True) as reader:
            overall = reader.execution_report()
            detailed = reader.execution_report(details=True)
            imported = reader.execution_report(shard=(0, 2), details=True)
            local = reader.execution_report(shard=(1, 2), details=True)
            self.assertEqual(local, reader.execution_report(shard=(1, 2), details=True))
            self.assertEqual(reader.execution_report(shard=(2, 3))["tasks"], {})
            with self.assertRaisesRegex(ValueError, "selection must be boolean"):
                reader.execution_report(details=1)

        self.assertEqual(overall["totals"], detailed["totals"])
        self.assertEqual(
            overall["totals"]["completed"],
            {
                "recorded": 2,
                "measured": 1,
                "without_timing": 1,
                "total_us": 88,
                "min_us": 88,
                "p50_us": 88,
                "p95_us": 88,
                "max_us": 88,
            },
        )
        self.assertNotIn("attempts", overall)
        self.assertEqual(imported["attempts"], [])
        self.assertIsNone(imported["totals"]["completed"]["p95_us"])
        self.assertEqual(local["totals"]["completed"]["without_timing"], 0)
        self.assertEqual(local["totals"]["failed"]["total_us"], 33)
        self.assertEqual(detailed["attempts"], local["attempts"])
        self.assertEqual([row["failure_kind"] for row in local["attempts"]], ["deadline", None])
        self.assertEqual(
            local["report_id"], fingerprint({k: v for k, v in local.items() if k != "report_id"})
        )

    def test_execution_report_command_reads_a_shard_without_mutating_the_queue(self):
        self.initialize()
        self.store.run(shard=(1, 2))
        prior = self.path.read_bytes()
        with redirect_stdout(StringIO()) as stdout:
            main(
                [
                    "benchmark",
                    "browsergym-execution-report",
                    str(self.path),
                    "--shard",
                    "1/2",
                    "--details",
                    "--cases",
                ]
            )
        report = json.loads(stdout.getvalue())
        self.assertEqual(
            report, self.store.execution_report(shard=(1, 2), details=True, include_cases=True)
        )
        self.assertEqual([row["case_id"] for row in report["attempts"]], ["second-cutoff"])
        self.assertEqual([row["case_id"] for row in report["cases"]], ["second-cutoff"])
        self.assertEqual(self.path.read_bytes(), prior)

    def test_case_execution_evidence_covers_import_retry_cancellation_and_pending(self):
        first, second = self.suite.cases
        self.suite = replace(
            self.suite,
            cases=(
                *self.suite.cases,
                replace(first, case_id="cancelled"),
                replace(first, case_id="pending"),
            ),
        )
        self.initialize()
        self.store.import_trace(self.trace)
        self.store.cancel(self.store.jobs()["jobs"][2]["job_id"])
        with patch(
            "webagentbench.browsergym_store.monotonic_ns", side_effect=[0, 33_000, 33_000, 121_000]
        ):
            with patch.object(
                self, "execute", side_effect=_BrowserGymCaseError("deadline", "timeout")
            ):
                self.assertEqual(self.store.run(limit=1)["failed"], 1)
            self.assertEqual(self.store.run(limit=1, retry_failed=True)["completed"], 1)
        with BrowserGymRunStore(self.path, readonly=True) as reader:
            report = reader.execution_report(include_cases=True)
            default = reader.execution_report()
            self.assertEqual(
                reader.execution_report(shard=(1, 2), include_cases=True)["cases"],
                report["cases"][1::2],
            )
            with self.assertRaisesRegex(ValueError, "case selection must be boolean"):
                reader.execution_report(include_cases=1)
        imported, measured, cancelled, pending = report["cases"]
        self.assertEqual([row["position"] for row in report["cases"]], [0, 1, 2, 3])
        self.assertEqual(
            [row["state"] for row in report["cases"]],
            ["completed", "completed", "cancelled", "pending"],
        )
        self.assertEqual(
            (imported["case_id"], measured["case_id"]), (first.case_id, second.case_id)
        )
        self.assertEqual(imported["outcome"]["end"], "time_limit")
        self.assertTrue(imported["outcome"]["truncated"])
        self.assertIsNone(imported["outcome"]["dataset_grade"])
        self.assertEqual(imported["outcome"], measured["outcome"])
        self.assertEqual(imported["episode_fingerprint"], fingerprint(self.report["cases"][0]))
        self.assertIsNone(imported["completion_timing"])
        self.assertEqual(measured["completion_timing"]["elapsed_us"], 88)
        self.assertEqual(measured["worker_failures"]["total_us"], 33)
        self.assertEqual(measured["last_worker_failure"]["kind"], "deadline")
        self.assertEqual(cancelled["last_control"]["transition"], "cancelled")
        self.assertIsNone(cancelled["outcome"])
        self.assertIsNone(pending["last_control"])
        self.assertNotIn("cases", default)
        self.assertNotIn("attempts", report)
        self.assertEqual(default["totals"], report["totals"])

    def test_worker_command_can_prioritize_an_untried_case_over_a_retry(self):
        self.initialize()
        with patch.object(
            self, "execute", side_effect=_BrowserGymCaseError("deadline", "Browser deadline")
        ):
            self.assertEqual(self.store.run(limit=1)["failed"], 1)
        command = [
            "benchmark",
            "browsergym-work",
            str(self.path),
            "--limit",
            "1",
            "--retry-failed",
            "--retry-order",
            "fewest-failures",
        ]
        before = self.path.read_bytes()
        with redirect_stdout(StringIO()) as preview:
            main([*command, "--dry-run"])
        self.assertEqual(self.path.read_bytes(), before)
        selected = json.loads(preview.getvalue())["selected"]
        self.assertEqual([row["case_id"] for row in selected], ["second-cutoff"])
        with redirect_stdout(StringIO()) as stdout:
            main(command)
        self.assertEqual(json.loads(stdout.getvalue())["completed"], 1)
        self.assertEqual(
            [row["state"] for row in self.store.jobs()["jobs"]], ["failed", "completed"]
        )

    @unittest.skipUnless(os.name == "posix", "worker process groups require POSIX")
    def test_parallel_workers_obey_one_total_limit_and_use_distinct_claims(self):
        original = self.suite.cases[0]
        third = replace(original, case_id="third-cutoff", seed=original.seed + 2)
        self.suite = replace(self.suite, cases=(*self.suite.cases, third))
        self.initialize()
        pair = Barrier(2)

        def execute(position, case_id, add_image):
            pair.wait(timeout=5)
            return self.execute(self.suite.cases[position], add_image)

        @contextmanager
        def worker(path, workload, seconds, stop):
            self.assertEqual(seconds, 60)
            yield SimpleNamespace(version="test-core", execute=execute)

        with patch("webagentbench.browsergym_store._BrowserGymWorker", worker):
            receipt = self.store.run(workers=2, limit=2, shard=(0, 2))
        self.assertEqual(receipt, {"claimed": 2, "completed": 2, "discarded": 0})
        self.assertCountEqual(self.executed, [case.case_id for case in self.suite.cases[::2]])
        self.assertEqual(self.store.status()["queued"], 1)
        self.assertEqual(self.store.run()["completed"], 1)
        self.assertEqual(self.store.export().suite.id, self.suite.id)

    def test_positional_shard_runs_and_exports_only_its_declared_jobs(self):
        self.initialize()
        first, second = self.suite.cases
        initial = self.store.partitions(2)
        self.assertEqual(initial["suite_id"], self.suite.id)
        self.assertEqual(
            [group["jobs"][0]["case_id"] for group in initial["partitions"]],
            [first.case_id, second.case_id],
        )
        self.assertEqual(self.store.partitions(3)["partitions"], initial["partitions"])
        self.assertEqual(self.store.run(shard=(2, 3))["claimed"], 0)
        self.assertEqual(self.store.run(shard=(1, 2))["completed"], 1)
        self.assertEqual(self.store.export(shard=(1, 2)).suite.cases, (second,))
        self.assertEqual(self.store.partitions(2), initial)
        with self.assertRaisesRegex(ValueError, "no completed evidence"):
            self.store.export(shard=(0, 2), allow_partial=True)
        with self.assertRaisesRegex(ValueError, "no planned cases"):
            self.store.export(shard=(2, 3), allow_partial=True)
        with self.assertRaisesRegex(ValueError, "Shard requires"):
            self.store.run(shard=(2, 2))
        self.assertEqual(self.store.run(shard=(0, 2))["completed"], 1)
        self.assertEqual(self.store.export().suite.cases, (first, second))

    @unittest.skipUnless(os.name == "posix", "worker process groups require POSIX")
    def test_parallel_workers_attempt_a_failed_job_once_per_invocation(self):
        self.initialize()
        failure_committed = Event()
        record = BrowserGymRunStore._record_failure

        def record_failure(store, claim, runtime, kind, *, elapsed_us=None):
            saved = record(store, claim, runtime, kind, elapsed_us=elapsed_us)
            failure_committed.set()
            return saved

        def execute(position, case_id, add_image):
            if position == 1:
                raise _BrowserGymCaseError("deadline", "Browser deadline")
            self.assertTrue(failure_committed.wait(5))
            return self.execute(self.suite.cases[position], add_image)

        @contextmanager
        def worker(path, workload, seconds, stop):
            yield SimpleNamespace(version="test-core", execute=execute)

        with (
            patch("webagentbench.browsergym_store._BrowserGymWorker", worker),
            patch.object(BrowserGymRunStore, "_record_failure", record_failure),
        ):
            receipt = self.store.run(workers=2, retry_failed=True, retry_order="fewest-failures")
        self.assertEqual(receipt, {"claimed": 2, "completed": 1, "discarded": 0, "failed": 1})
        self.assertEqual(self.store.verify()["failure_records"], 1)
        self.assertEqual(self.store.run(retry_failed=True)["completed"], 1)

    @unittest.skipUnless(os.name == "posix", "worker process groups require POSIX")
    def test_workers_share_one_run_deadline_without_recording_case_failures(self):
        self.initialize()
        both_claimed = Barrier(2)
        clock_advanced = Barrier(2)
        deadline_clock = patch("webagentbench.browsergym_coordinator.monotonic", return_value=10)
        with deadline_clock as clock:

            @contextmanager
            def worker(path, workload, seconds, stop):
                self.assertEqual(seconds, 2)

                def execute(position, case_id, add_image):
                    both_claimed.wait(timeout=5)
                    if position == 0:
                        clock.return_value = 12
                    clock_advanced.wait(timeout=5)
                    self.assertTrue(stop.is_set())
                    raise _WorkerStopped

                yield SimpleNamespace(version="test-core", execute=execute)

            with patch("webagentbench.browsergym_store._BrowserGymWorker", worker):
                receipt = self.store.run(workers=2, run_timeout=2)
        self.assertEqual(
            receipt, {"claimed": 2, "completed": 0, "discarded": 2, "run_deadline_reached": True}
        )
        self.assertEqual(self.store.verify()["failure_records"], 0)
        self.assertEqual(self.store.status()["queued"], 2)
        self.assertEqual(self.store.run()["completed"], 2)

    def test_run_timeout_is_validated_even_with_no_cases_selected(self):
        self.initialize()
        with self.assertRaisesRegex(ValueError, "run timeout"):
            self.store.run(limit=0, run_timeout=0)

    def test_rejects_tampered_attempt_state_even_before_starting_browser(self):
        self.initialize()
        error = _BrowserGymCaseError("deadline", "Browser observation deadline")
        with patch.object(self, "execute", side_effect=error):
            self.store.run(limit=1)
        self.store.connection.execute("UPDATE case_failures SET kind = 'browser'")
        with self.assertRaisesRegex(ValueError, "failure evidence"):
            self.store.run(retry_failed=True)
        self.assertEqual(len(self.started), 1)

    def test_rejects_tampered_screenshots_and_workload_fixtures(self):
        self.initialize()
        self.store.run()
        self.store.connection.execute("UPDATE images SET content = ?", (b"wrong-png",))
        with self.assertRaisesRegex(ValueError, "image checksum"):
            self.store.export()
        self.store.connection.execute(
            "UPDATE fixtures SET content = ? WHERE path = ?", (b"wrong-html", "stock.html")
        )
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.store.verify()

    def test_export_revalidates_native_episode_evidence_even_with_updated_checksum(self):
        self.initialize()
        self.store.run()
        evidence, runtime = self.store.connection.execute(
            "SELECT evidence, runtime_id FROM cases CROSS JOIN workload WHERE position = 0"
        ).fetchone()
        changed = json.loads(evidence)
        changed["steps"][-1]["reward"] = 1.0
        self.store.connection.execute(
            "UPDATE cases SET evidence = ?, evidence_id = ? WHERE position = 0",
            (json_text(changed), _evidence_id(runtime, 0, changed)),
        )
        with self.assertRaisesRegex(ValueError, "reward"):
            self.store.export()

    def test_cli_refuses_to_overwrite_database_journal_and_manifest(self):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            with self.assertRaises(SystemExit) as refused:
                main(
                    [
                        "benchmark",
                        "browsergym-init",
                        str(_FIXTURE / "dataset.json"),
                        str(_FIXTURE / "plan.json"),
                        str(_FIXTURE / "suite.json"),
                        str(_FIXTURE / "plan.json"),
                    ]
                )
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("output must differ", errors.getvalue())
        self.initialize()
        sidecar = str(self.path) + "-journal"
        with redirect_stdout(output), redirect_stderr(errors):
            with self.assertRaises(SystemExit) as refused:
                main(["benchmark", "browsergym-export", str(self.path), sidecar])
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("BrowserGym trace output must differ", errors.getvalue())

    def test_cli_validates_deadlines_even_with_a_zero_case_limit(self):
        self.initialize()
        command = ["benchmark", "browsergym-work", str(self.path), "--limit", "0"]
        for kind in ("worker", "run"):
            with (
                self.subTest(kind=kind),
                redirect_stderr(StringIO()) as errors,
                self.assertRaises(SystemExit) as refused,
            ):
                main([*command, f"--{kind}-timeout", "0"])
            self.assertEqual(refused.exception.code, 2)
            self.assertIn(f"{kind} timeout must be an integer", errors.getvalue())
        self.assertEqual(self.started, [])


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "requires BrowserGym")
class BrowserGymStoreLiveTests(unittest.TestCase):
    def test_browser_deadline_and_native_step_limit_are_recorded_separately(self):
        dataset, plan, suite = _inputs()
        case = suite.cases[0]
        deadline = case.to_dict()
        deadline.update(
            id="unavailable-control",
            timeout_ms=3_000,
            actions=[{"id": "add", "action": {"type": "click", "target": "missing-control"}}],
            script=["add"],
        )
        manifest = suite.to_dict()
        manifest["cases"] = [deadline, suite.cases[2].to_dict()]
        with tempfile.TemporaryDirectory() as directory:
            with BrowserGymRunStore(Path(directory) / "browsergym.db", create=True) as store:
                store.initialize(dataset, plan, type(suite).from_dict(manifest))
                self.assertEqual(
                    store.run(), {"claimed": 2, "completed": 1, "discarded": 0, "failed": 1}
                )
                self.assertEqual(
                    store.status()["last_failures"],
                    [{"case_id": "unavailable-control", "attempt": 1, "kind": "deadline"}],
                )
                self.assertEqual(store.verify()["completed"], 1)
                with self.assertRaisesRegex(ValueError, "pending"):
                    store.export()
