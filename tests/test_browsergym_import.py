import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_browsergym_merge import _changed, _fragments

from webagentbench import BrowserGymRunStore, merge_browsergym_traces
from webagentbench.browsergym import _Images


class BrowserGymImportTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = root / "recovery.db"
        self.store = self.enterContext(BrowserGymRunStore(self.database, create=True))
        self.reference, self.parts = _fragments()
        report = self.reference.to_dict()
        with patch(
            "webagentbench.browsergym_store._check_dependencies",
            return_value=report["runtime"]["packages"],
        ):
            self.store.initialize(self.reference.dataset, self.reference.plan, self.reference.suite)

    def test_import_binds_runtime_fences_late_workers_and_deduplicates_retries(self):
        first, second = self.parts
        leased = self.store._claim_next(self.reference.suite, 90)
        with BrowserGymRunStore(self.database) as importer:
            receipt = importer.import_trace(first)
        self.assertEqual(receipt["imported"], 1)
        self.assertEqual(receipt["revoked_leases"], 1)
        snapshot = self.store._load_snapshot()
        self.assertFalse(
            self.store._commit(leased, snapshot.runtime_id, first.to_dict()["cases"][0], _Images())
        )
        self.assertEqual(self.store.import_trace(first)["already_recorded"], 1)
        self.assertEqual(self.store.import_trace(second)["imported"], 1)
        self.assertEqual(self.store.export(), self.reference)
        self.assertEqual(self.store.verify()["images"], len(self.reference._images))
        self.assertEqual(self.store.verify()["timing_records"], 0)

    def test_rejects_conflicting_duplicate_and_rolls_back_other_cases_in_its_batch(self):
        first, second = self.parts
        self.store.import_trace(second)
        conflicting = merge_browsergym_traces(
            self.reference.suite, [first, _changed(second, reset=True)]
        )
        with self.assertRaisesRegex(ValueError, "imported evidence conflicts"):
            self.store.import_trace(conflicting)
        self.assertEqual(self.store.status()["completed"], 1)
        self.assertEqual(self.store.export(allow_partial=True), second)
        with self.assertRaisesRegex(ValueError, "requires Chromium"):
            self.store.import_trace(_changed(first, chromium="different-core"))
        self.assertEqual(self.store.status()["completed"], 1)

    def test_cancelled_job_blocks_batch_until_requeued(self):
        target = self.store.jobs()["jobs"][1]["job_id"]
        self.store.cancel(target)
        with self.assertRaisesRegex(ValueError, "cannot import a cancelled case"):
            self.store.import_trace(self.reference)
        self.assertEqual(self.store.status()["completed"], 0)
        self.assertIsNone(self.store.status()["runtime"]["chromium"])
        self.assertTrue(self.store.requeue(target))
        self.assertEqual(self.store.import_trace(self.reference)["imported"], 2)
        self.assertEqual(self.store.verify()["control_events"], 2)
        self.assertEqual(self.store.export(), self.reference)

    def test_rebuilds_the_queue_from_portable_fixture_bytes_without_local_runtime(self):
        first, _ = self.parts
        path = self.database.with_name("restored.db")
        with (
            patch(
                "webagentbench.browsergym_store._check_dependencies",
                side_effect=AssertionError(
                    "restoring evidence should not inspect the local browser"
                ),
            ),
            BrowserGymRunStore(path, create=True) as restored,
        ):
            result = restored.initialize_from_trace(self.reference.suite, first)
            self.assertTrue(result["created"])
            self.assertEqual(result["imported"], 1)
            self.assertEqual(restored.partitions(2), self.store.partitions(2))
            self.assertEqual(restored.status()["queued"], 1)
            self.assertEqual(restored.export(allow_partial=True), first)
            retried = restored.initialize_from_trace(self.reference.suite, first)
            self.assertFalse(retried["created"])
            self.assertEqual(retried["already_recorded"], 1)

    def test_bad_restore_leaves_the_new_database_empty_for_retry(self):
        suite = self.reference.suite
        first, _ = self.parts
        wrong = replace(suite.cases[0], seed=suite.cases[0].seed + 1)
        mismatch = replace(suite, cases=(wrong, suite.cases[1]))
        with BrowserGymRunStore(self.database.with_name("fresh.db"), create=True) as restored:
            with self.assertRaisesRegex(ValueError, "case order or contract"):
                restored.initialize_from_trace(mismatch, first)
            self.assertEqual(restored._format(), (0, 0))
            self.assertTrue(restored.initialize_from_trace(suite, first)["created"])
