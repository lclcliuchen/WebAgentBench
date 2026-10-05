import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import patch

from webagentbench import (
    BenchmarkDataset,
    BrowserOutcome,
    BrowserPlan,
    BrowserRunStore,
    ExperimentStore,
    run_browser_benchmark,
)
from webagentbench.model import json_text

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"
OUTCOMES = {
    "calculated-total": 38,
    "document-navigation": "Receipt preview",
    "reference-field-value": "REF-001",
    "retention-setting": 0,
}
FAKE_VERSION = "160.0.1.1"


@contextmanager
def _browser(plan, *, version=FAKE_VERSION, failures=(), interrupt=False):
    def execute(task, timeout_ms):
        if interrupt:
            raise KeyboardInterrupt
        if task.case_id in failures:
            return BrowserOutcome(task.case_id, None, 0, task.page, "timeout", "action")
        return BrowserOutcome(task.case_id, OUTCOMES[task.case_id], len(task.actions), task.page)

    yield version, execute


def _command(*args, check=True):
    return subprocess.run(
        [sys.executable, "-m", "webagentbench", "benchmark", *map(str, args)],
        check=check,
        capture_output=True,
        text=True,
        timeout=60,
    )


class BrowserRunStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "run.sqlite"
        self.dataset = BenchmarkDataset.load(EXAMPLE / "dataset.json")
        self.plan = BrowserPlan.load(EXAMPLE / "plan.json")
        with BrowserRunStore(self.path, create=True) as store:
            store.initialize(self.dataset, self.plan)

    def test_initialization_is_idempotent_and_configuration_is_immutable(self):
        with BrowserRunStore(self.path, create=True) as store:
            self.assertFalse(store.initialize(self.dataset, self.plan))
            self.assertEqual(store.status()["pending"], 4)
            self.assertEqual(store.verify()["outcomes"], 0)
            with self.assertRaisesRegex(ValueError, "different plan, dataset, or timeout"):
                store.initialize(self.dataset, self.plan, timeout_ms=1500)
            with self.assertRaisesRegex(ValueError, "pending tasks"):
                store.export()
        with ExperimentStore(self.path, readonly=True) as numeric:
            with self.assertRaisesRegex(ValueError, "not an WebAgentBench v2 store"):
                numeric.load_plan()

    def test_store_reconstructs_fixture_bytes_after_source_removal(self):
        source = shutil.copytree(EXAMPLE, self.root / "source")
        path = self.root / "frozen.sqlite"
        with BrowserRunStore(path, create=True) as store:
            store.initialize(
                BenchmarkDataset.load(source / "dataset.json"),
                BrowserPlan.load(source / "plan.json"),
            )
        shutil.rmtree(source)
        with (
            BrowserRunStore(path) as store,
            patch("webagentbench.browser_store._open_chromium", _browser),
        ):
            self.assertEqual(store.run()["completed"], 4)
            self.assertEqual(store.score(require_complete=True)["metrics"]["passed"], 4)

    def test_partial_export_scores_missing_cases_and_shards_merge_in_canonical_order(
        self,
    ):
        with (
            BrowserRunStore(self.path) as store,
            patch("webagentbench.browser_store._open_chromium", _browser),
        ):
            self.assertEqual(store.run(shard=(1, 2), limit=1)["completed"], 1)
            with self.assertRaisesRegex(ValueError, "3 pending tasks"):
                store.export()
            partial = store.export(allow_partial=True)
            self.assertEqual(
                tuple(row.case_id for row in partial.outcomes), ("document-navigation",)
            )
            self.assertEqual(store.score(allow_partial=True)["metrics"]["missing"], 3)
            self.assertEqual(store.run(shard=(0, 2))["completed"], 2)
            self.assertEqual(store.run(shard=(1, 2))["completed"], 1)
            self.assertEqual(store.run()["claimed"], 0)
            self.assertEqual(
                tuple(row.case_id for row in store.export().outcomes),
                tuple(sorted(OUTCOMES)),
            )
            self.assertEqual(store.status()["attempts"], 4)

    def test_retry_is_scoped_and_chromium_mismatch_preserves_failed_outcomes(self):
        failures = ("calculated-total", "document-navigation")
        with BrowserRunStore(self.path) as store:
            with patch(
                "webagentbench.browser_store._open_chromium",
                lambda plan: _browser(plan, failures=failures),
            ):
                self.assertEqual(store.run()["failed"], 2)
            with patch(
                "webagentbench.browser_store._open_chromium",
                lambda plan: _browser(plan, version="other"),
            ):
                with self.assertRaisesRegex(ValueError, "Store requires Chromium"):
                    store.run(shard=(0, 2), retry_failed=True)
            self.assertEqual(store.status()["failed"], 2)
            self.assertEqual(store.status()["attempts"], 4)
            with patch("webagentbench.browser_store._open_chromium", _browser):
                retry = store.run(shard=(0, 2), retry_failed=True)
            self.assertEqual(retry["requeued"], 1)
            self.assertEqual(retry["completed"], 1)
            self.assertEqual(store.status()["attempts"], 5)
            self.assertEqual(store.score()["metrics"]["abstained"], 1)

    def test_cooperative_interruption_releases_a_claim_without_discarding_other_results(
        self,
    ):
        with BrowserRunStore(self.path) as store:
            with patch("webagentbench.browser_store._open_chromium", _browser):
                store.run(limit=1)
            with patch(
                "webagentbench.browser_store._open_chromium",
                lambda plan: _browser(plan, interrupt=True),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    store.run()
            self.assertEqual(store.status()["completed"], 1)
            self.assertEqual(store.status()["leased"], 0)
            with patch("webagentbench.browser_store._open_chromium", _browser):
                self.assertEqual(store.run()["completed"], 3)
            self.assertEqual(store.status()["attempts"], 4)

    def test_expired_lease_is_reclaimed_and_late_result_is_fenced(self):
        with BrowserRunStore(self.path) as earlier, BrowserRunStore(self.path) as later:
            snapshot = earlier._load_snapshot()
            browser_id, _ = earlier._bind_browser(snapshot.configuration_id, FAKE_VERSION)
            with patch("webagentbench.browser_store._now_ms", return_value=1000):
                current = earlier._claim_next(snapshot, 0, 4, 1)
                self.assertEqual(later.status()["leased"], 1)
                self.assertIsNone(later._claim_next(snapshot, 0, 4, 1))
            with patch("webagentbench.browser_store._now_ms", return_value=2000):
                self.assertEqual(later.status()["expired"], 1)
                adopted = later._claim_next(snapshot, 0, 4, 1)
            self.assertNotEqual(current.token, adopted.token)
            task = snapshot.plan.tasks[0]
            result = BrowserOutcome(task.case_id, 38, len(task.actions), task.page).to_dict()
            self.assertFalse(earlier._commit_claim(current, browser_id, "completed", result))
            self.assertTrue(later._commit_claim(adopted, browser_id, "completed", result))
            self.assertEqual(earlier.verify()["outcomes"], 1)
            self.assertEqual(earlier.status()["attempts"], 1)

    def test_stop_after_claim_releases_work_before_browser_execution(self):
        stop = Event()
        with BrowserRunStore(self.path) as store:
            with patch("webagentbench.browser_store._open_chromium", _browser):
                self.assertEqual(store.run(limit=1)["completed"], 1)
            claim_next = store._claim_next

            def claim_and_stop(*args):
                claim = claim_next(*args)
                self.assertIsNotNone(claim)
                stop.set()
                return claim

            with (
                patch.object(store, "_claim_next", side_effect=claim_and_stop),
                patch(
                    "webagentbench.browser_store._open_chromium",
                    lambda plan: _browser(plan, interrupt=True),
                ),
            ):
                interrupted = store.run(_stop=stop)
            self.assertEqual((interrupted["claimed"], interrupted["discarded"]), (1, 1))
            self.assertEqual(store.status()["completed"], 1)
            self.assertEqual(store.status()["leased"], 0)
            with patch("webagentbench.browser_store._open_chromium", _browser):
                self.assertEqual(store.run()["completed"], 3)
            self.assertEqual(store.status()["attempts"], 4)

    def test_abrupt_process_exit_leaves_a_recoverable_lease(self):
        crashed = subprocess.run(
            [
                sys.executable,
                "-c",
                """
import os
import sys
from unittest.mock import patch
from webagentbench import BrowserRunStore

store = BrowserRunStore(sys.argv[1])
snapshot = store._load_snapshot()
store._bind_browser(snapshot.configuration_id, "160.0.1.1")
with patch("webagentbench.browser_store._now_ms", return_value=1000):
    assert store._claim_next(snapshot, 0, 4, 1) is not None
os._exit(17)
""",
                str(self.path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(crashed.returncode, 17, crashed.stderr)
        with BrowserRunStore(self.path) as store:
            with patch("webagentbench.browser_store._now_ms", return_value=1001):
                self.assertEqual(store.status()["leased"], 1)
            with patch("webagentbench.browser_store._open_chromium", _browser):
                self.assertEqual(store.run()["completed"], 4)
            self.assertEqual(store.status()["attempts"], 4)

    def test_verified_exports_reject_tampered_values_and_fixture_snapshots(self):
        with (
            BrowserRunStore(self.path) as store,
            patch("webagentbench.browser_store._open_chromium", _browser),
        ):
            store.run()
            saved = store.export().outcomes[0].to_dict()
            changed = {**saved, "value": 39}
            store.connection.execute(
                "UPDATE tasks SET outcome = ? WHERE position = 0", (json_text(changed),)
            )
            with self.assertRaisesRegex(ValueError, "outcome checksum failed"):
                store.export()
            store.connection.execute(
                "UPDATE tasks SET outcome = ? WHERE position = 0", (json_text(saved),)
            )
            store.connection.execute(
                "UPDATE fixtures SET content = ? WHERE path = ?",
                (b"changed", self.plan.fixtures[0].path),
            )
            with self.assertRaisesRegex(ValueError, "Fixture checksum mismatch"):
                store.verify()

    def test_cli_status_verify_and_shard_validation_run_without_optional_browser(self):
        status = json.loads(_command("browser-status", self.path).stdout)
        self.assertEqual(status["pending"], 4)
        self.assertEqual(json.loads(_command("browser-verify", self.path).stdout)["tasks"], 4)
        rejected = _command("browser-work", self.path, "--shard", "3/2", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("INDEX/COUNT", rejected.stderr)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1",
    "Chromium integration tests are opt-in",
)
class BrowserWorkerIntegrationTests(unittest.TestCase):
    def test_two_worker_processes_resume_and_export_exact_serial_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = shutil.copytree(EXAMPLE, root / "source")
            dataset_path = source / "dataset.json"
            plan_path = source / "plan.json"
            dataset_data = json.loads(dataset_path.read_text(encoding="utf-8"))
            plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
            dataset_data["cases"] = [
                {**case, "id": f"{round_number}-{case['id']}"}
                for round_number in range(3)
                for case in dataset_data["cases"]
            ]
            dataset = BenchmarkDataset.from_dict(dataset_data)
            dataset_path.write_text(json_text(dataset.to_dict()), encoding="utf-8")
            plan_data["dataset_id"] = dataset.id
            plan_data["tasks"] = [
                {**task, "id": f"{round_number}-{task['id']}"}
                for round_number in range(3)
                for task in reversed(plan_data["tasks"])
            ]
            plan_path.write_text(json_text(plan_data), encoding="utf-8")
            plan = BrowserPlan.load(plan_path)
            serial = run_browser_benchmark(dataset, plan)
            path = root / "browser.sqlite"
            self.assertEqual(
                json.loads(_command("browser-init", dataset_path, plan_path, path).stdout)["tasks"],
                12,
            )
            shutil.rmtree(source)
            first = json.loads(
                _command("browser-work", path, "--shard", "0/2", "--limit", "2").stdout
            )
            self.assertEqual(first["completed"], 2)
            self.assertEqual(json.loads(_command("browser-status", path).stdout)["pending"], 10)
            with ThreadPoolExecutor(max_workers=2) as workers:
                even = workers.submit(_command, "browser-work", path, "--shard", "0/2")
                odd = workers.submit(_command, "browser-work", path, "--shard", "1/2")
                self.assertEqual(json.loads(even.result().stdout)["completed"], 4)
                self.assertEqual(json.loads(odd.result().stdout)["completed"], 6)
            self.assertEqual(
                _command("browser-export", path, "--trace").stdout,
                json_text(serial.to_dict()) + "\n",
            )
            self.assertEqual(json.loads(_command("browser-verify", path).stdout)["outcomes"], 12)
            score = json.loads(_command("browser-score", path, "--require-complete").stdout)
            self.assertEqual(score["metrics"]["passed"], 12)
