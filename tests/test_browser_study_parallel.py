import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, Lock, local
from time import monotonic_ns
from unittest.mock import patch

from webagentbench import BrowserOutcome, BrowserRunStore
from webagentbench.browser import _open_chromium
from webagentbench.browser_study import MAX_STUDY_WORKERS, BrowserStudy, BrowserStudyStore
from webagentbench.browser_study_graph import BrowserStudyDependency

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"
_VALUES = {
    "calculated-total": 38,
    "document-navigation": "Receipt preview",
    "reference-field-value": "REF-001",
    "retention-setting": 0,
}
_MEMBER = local()


def _record_member(store, member, path, snapshot, version, remaining, lease, stop=None):
    _MEMBER.variant = member.variant
    _MEMBER.stop = stop
    return _run_member(store, member, path, snapshot, version, remaining, lease, stop)


_run_member = BrowserStudyStore._run_member


@contextmanager
def _fake_browser(_plan):
    def execute(task, _timeout):
        return BrowserOutcome(task.case_id, _VALUES[task.case_id], len(task.actions), task.page)

    yield "test-chromium", execute


def _rows(report):
    return {item["variant"]: item for item in report["runs"]}


class BrowserStudyParallelTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.directory = self.root / "study"
        self.study = BrowserStudy.load(_EXAMPLE / "study-dag.json")

    def initialize(self, *, directory=None, study=None):
        with BrowserStudyStore(directory or self.directory, create=True) as store:
            self.assertTrue(store.initialize(study or self.study))
            store.prepare()

    def test_global_budget_is_reserved_before_dispatch_and_zero_does_not_launch(self):
        self.initialize()
        with BrowserStudyStore(self.directory) as store:
            with patch(
                "webagentbench.browser_store._open_chromium", side_effect=AssertionError("launch")
            ):
                self.assertEqual(store.run(limit=0, workers=2)["claimed"], 0)
                for workers in (False, 0, -1, 1.5, MAX_STUDY_WORKERS + 1):
                    with (
                        self.subTest(workers=workers),
                        self.assertRaisesRegex(ValueError, "Study workers"),
                    ):
                        store.run(workers=workers)
        self.assertFalse((self.directory / "study-worker.sqlite").exists())
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run(limit=7, workers=2)["claimed"], 7)
                report = store.report()
                rows = _rows(report)
                self.assertEqual(report["totals"]["attempted"], 7)
                self.assertEqual(rows["setup"]["attempted"], 4)
                self.assertEqual((rows["left"]["attempted"], rows["right"]["attempted"]), (2, 1))
                self.assertEqual(rows["join"]["schedule"]["state"], "waiting")
                self.assertEqual(store.run(workers=2)["claimed"], 9)

    def test_opt_in_workers_share_the_legacy_study_catalog_lock(self):
        study = BrowserStudy.load(_EXAMPLE / "study.json")
        self.initialize(study=study)
        with (
            patch("webagentbench.browser_store._open_chromium", _fake_browser),
            BrowserStudyStore(self.directory) as store,
        ):
            self.assertEqual(store.run(limit=3, workers=2)["claimed"], 3)
            self.assertEqual(store.run(workers=2)["claimed"], 13)
            report = store.report()
        self.assertEqual(report["study_id"], study.id)
        self.assertNotIn("graph", report)
        self.assertFalse((self.directory / "study-worker.sqlite").exists())

    def test_ready_descendant_can_run_while_unrelated_sibling_is_still_active(self):
        left = next(item for item in self.study.runs if item.variant == "left")
        tail = replace(
            left, variant="tail", depends_on=(BrowserStudyDependency("left", 42, "completed"),)
        )
        study = BrowserStudy.from_runs("early descendant", [*self.study.runs, tail])
        self.initialize(study=study)
        tail_seen = Event()
        order, guard = [], Lock()

        @contextmanager
        def browser(plan):
            with _fake_browser(plan) as (version, execute):

                def observed(task, timeout):
                    variant = _MEMBER.variant
                    if task.case_id == "calculated-total":
                        with guard:
                            order.append(variant)
                        if variant == "right":
                            self.assertTrue(tail_seen.wait(5), "ready tail was not scheduled")
                        if variant == "tail":
                            tail_seen.set()
                    return execute(task, timeout)

                yield version, observed

        with (
            patch.object(BrowserStudyStore, "_run_member", _record_member),
            patch("webagentbench.browser_store._open_chromium", browser),
            BrowserStudyStore(self.directory) as store,
        ):
            self.assertEqual(store.run(workers=2)["claimed"], 20)
            self.assertLess(order.index("tail"), order.index("join"))
            self.assertEqual(store.report()["totals"]["complete_runs"], 5)

    def test_failed_worker_releases_its_claim_and_peer_stops_after_inflight_case(self):
        self.initialize()
        meeting = Barrier(2)

        @contextmanager
        def browser(plan):
            with _fake_browser(plan) as (version, execute):

                def observed(task, timeout):
                    if _MEMBER.variant not in {"left", "right"}:
                        return execute(task, timeout)
                    self.assertEqual(task.case_id, "calculated-total")
                    meeting.wait(timeout=5)
                    outcome = execute(task, timeout)
                    if _MEMBER.variant == "left":
                        raise KeyboardInterrupt()
                    self.assertTrue(_MEMBER.stop.wait(5), "the peer did not signal cancellation")
                    return outcome

                yield version, observed

        with (
            patch.object(BrowserStudyStore, "_run_member", _record_member),
            patch("webagentbench.browser_store._open_chromium", browser),
            BrowserStudyStore(self.directory) as store,
        ):
            with self.assertRaises(KeyboardInterrupt):
                store.run(workers=2)
            partial = _rows(store.report())
        self.assertEqual(partial["left"]["attempted"], 0)
        self.assertEqual(partial["right"]["attempted"], 1)
        self.assertEqual(partial["join"]["attempted"], 0)

        left_path = self.directory / "runs" / f"{partial['left']['member_id']}.sqlite"
        with sqlite3.connect(left_path) as database:
            self.assertEqual(
                database.execute("SELECT COUNT(*) FROM worker_leases").fetchone()[0], 0
            )
        fresh_dir = self.root / "fresh"
        self.initialize(directory=fresh_dir)
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run(workers=2)["claimed"], 11)
                resumed = store.report(details=True)
            with BrowserStudyStore(fresh_dir) as store:
                self.assertEqual(store.run()["claimed"], 16)
                fresh = store.report(details=True)
        self.assertEqual(resumed, fresh)

    def test_parallel_version_mismatch_does_not_write_an_outcome_for_that_worker(self):
        self.initialize()

        @contextmanager
        def browser(plan):
            with _fake_browser(plan) as (version, execute):
                yield "different-chromium" if _MEMBER.variant == "left" else version, execute

        with (
            patch.object(BrowserStudyStore, "_run_member", _record_member),
            patch("webagentbench.browser_store._open_chromium", browser),
            BrowserStudyStore(self.directory) as store,
        ):
            with self.assertRaisesRegex(ValueError, "Store requires Chromium test-chromium"):
                store.run(workers=2)
            report = store.report()
        self.assertEqual(report["chromium_version"], "test-chromium")
        self.assertEqual(_rows(report)["left"]["attempted"], 0)
        self.assertEqual(_rows(report)["join"]["attempted"], 0)

    def test_expired_lease_is_reclaimed_before_the_join_is_allowed(self):
        self.initialize()
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run(limit=6, workers=2)["claimed"], 6)
                report = store.report()
            right_path = self.directory / "runs" / f"{_rows(report)['right']['member_id']}.sqlite"
            # Emulate a worker disappearing after its SQLite claim committed.
            with (
                BrowserRunStore(right_path) as run,
                patch("webagentbench.browser_store._now_ms", return_value=1000),
            ):
                with run._transaction():
                    snapshot = run._load_snapshot()
                self.assertIsNotNone(run._claim_next(snapshot, 0, 1, 1))
            with (
                BrowserStudyStore(self.directory) as store,
                patch("webagentbench.browser_store._now_ms", return_value=1500),
            ):
                self.assertEqual(store.run(workers=2)["claimed"], 5)
                self.assertEqual(_rows(store.report())["join"]["attempted"], 0)
                self.assertEqual(_rows(store.report())["right"]["attempted"], 3)
            with (
                BrowserStudyStore(self.directory) as store,
                patch("webagentbench.browser_store._now_ms", return_value=2001),
            ):
                self.assertEqual(store.run(workers=2)["claimed"], 5)
                self.assertEqual(store.report()["totals"]["attempted"], 16)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_real_chromium_fork_overlaps_and_keeps_identical_serial_evidence(self):
        self.initialize()
        meeting = Barrier(2)
        first = "calculated-total"
        active, finished, intervals = set(), set(), {}
        maximum, guard = 0, Lock()

        def dispatch(store, member, *args):
            nonlocal maximum
            with guard:
                if member.variant == "join":
                    self.assertTrue({"left", "right"} <= finished)
                active.add(member.variant)
                maximum = max(maximum, len(active))
            try:
                return _record_member(store, member, *args)
            finally:
                with guard:
                    active.remove(member.variant)
                    finished.add(member.variant)

        @contextmanager
        def browser(plan):
            with _open_chromium(plan) as (version, execute):

                def observed(task, timeout):
                    if _MEMBER.variant not in {"left", "right"} or task.case_id != first:
                        return execute(task, timeout)
                    started = monotonic_ns()
                    meeting.wait(timeout=10)
                    result = execute(task, timeout)
                    with guard:
                        intervals[_MEMBER.variant] = (started, monotonic_ns())
                    return result

                yield version, observed

        with (
            patch.object(BrowserStudyStore, "_run_member", dispatch),
            patch("webagentbench.browser_store._open_chromium", browser),
            BrowserStudyStore(self.directory) as store,
        ):
            self.assertEqual(store.run(workers=2)["claimed"], 16)
            parallel = store.report(details=True)
        self.assertEqual(maximum, 2)
        self.assertEqual(set(intervals), {"left", "right"})
        self.assertLess(
            max(start for start, _ in intervals.values()), min(end for _, end in intervals.values())
        )
        fresh_dir = self.root / "fresh"
        self.initialize(directory=fresh_dir)
        with BrowserStudyStore(fresh_dir) as store:
            self.assertEqual(store.run()["claimed"], 16)
            self.assertEqual(store.report(details=True), parallel)
