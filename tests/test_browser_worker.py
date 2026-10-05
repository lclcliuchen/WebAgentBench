import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from threading import Event
from time import sleep
from unittest.mock import patch

from test_browser_store import EXAMPLE, FAKE_VERSION, _browser, _command

from webagentbench import (
    BenchmarkDataset,
    BrowserPlan,
    BrowserRunStore,
    BrowserStudy,
    BrowserStudyStore,
    run_browser_benchmark,
)
from webagentbench.browser_worker import _BrowserWorker, _WorkerUnavailable

_REAL_POPEN = subprocess.Popen
_FIXTURE_WORKER = """
import json, sys, time
mode, configuration, version = sys.argv[1:]
if mode == "oversized":
    print("#" * (512 << 10), flush=True)
    raise SystemExit(1)
print(json.dumps({"kind": "ready", "configuration_id": configuration, "version": version}), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    position = request["position"]
    if mode == "stall" and position == 1:
        time.sleep(30)
    if mode == "exit":
        raise SystemExit(3)
    job = request["job_id"] if mode != "wrong-job" else "replaced"
    outcome = {"id": "calculated-total", "page": "pages/order.html", "completed_actions": 4,
               "value": 38, "status": "recorded"}
    print(json.dumps({"kind": "outcome", "position": position, "job_id": job,
                      "outcome": outcome}), flush=True)
"""
_LIFELINE_WORKER = """
import signal
import sys
sys.path.insert(0, sys.argv[1])
from webagentbench.browser_worker import _watch_coordinator

with _watch_coordinator(int(sys.argv[2])):
    print("ready", flush=True)
    signal.pause()
"""


def _replace_worker(mode, processes):
    def launch(args, **kwargs):
        worker = _REAL_POPEN(
            [sys.executable, "-P", "-c", _FIXTURE_WORKER, mode, args[-1], FAKE_VERSION],
            **kwargs,
        )
        processes.append(worker)
        return worker

    return patch("webagentbench.browser_worker.subprocess.Popen", launch)


@unittest.skipUnless(os.name == "posix", "worker deadlines use POSIX process groups")
class BrowserWorkerDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = self.root / "run.sqlite"
        self.dataset = BenchmarkDataset.load(EXAMPLE / "dataset.json")
        self.plan = BrowserPlan.load(EXAMPLE / "plan.json")
        with BrowserRunStore(self.database, create=True) as store:
            store.initialize(self.dataset, self.plan)

    def test_rejects_exit_identity_and_oversize_errors_without_claim_or_outcome_leakage(self):
        for mode, message in (
            ("wrong-job", "outcome for a different case"),
            ("exit", "exited without a response"),
            ("oversized", "response exceeds the byte limit"),
        ):
            processes = []
            with (
                self.subTest(mode=mode),
                _replace_worker(mode, processes),
                BrowserRunStore(self.database) as store,
            ):
                with self.assertRaisesRegex(ValueError, message):
                    store.run(worker_timeout=5)
                self.assertEqual(store.status()["queued"], 4)
                self.assertEqual(store.status()["attempts"], 0)
                self.assertEqual(store.verify()["outcomes"], 0)
                self.assertIsNotNone(processes[0].poll())

    def test_expired_worker_keeps_committed_case_and_releases_only_the_current_claim(self):
        processes = []
        with BrowserRunStore(self.database) as store:
            with _replace_worker("stall", processes):
                with self.assertRaisesRegex(ValueError, "document-navigation.*1s deadline"):
                    store.run(worker_timeout=1, lease_seconds=60)
            status = store.status()
            self.assertEqual((status["completed"], status["leased"], status["queued"]), (1, 0, 3))
            self.assertEqual(status["attempts"], 1)
            self.assertEqual(processes[0].poll(), -signal.SIGKILL)
            self.assertEqual(store.verify()["outcomes"], 1)
            with patch("webagentbench.browser_store._open_chromium", _browser):
                self.assertEqual(store.run()["completed"], 3)
            self.assertEqual(store.score(require_complete=True)["metrics"]["passed"], 4)

    def test_deadline_terminates_child_before_handling_the_failure(self):
        processes = []
        with (
            _replace_worker("stall", processes),
            _BrowserWorker(self.database, "configuration", 1) as worker,
        ):
            with self.assertRaisesRegex(_WorkerUnavailable, "1s deadline"):
                worker.execute(1, "stalled-case")
            self.assertEqual(processes[0].wait(timeout=2), -signal.SIGKILL)

    def test_closed_coordinator_lifeline_terminates_a_stopped_worker(self):
        import webagentbench

        source = Path(webagentbench.__file__).resolve().parents[1]
        reader, writer = os.pipe()
        with os.fdopen(writer, "wb") as lifeline:
            with os.fdopen(reader, "rb"):
                process = subprocess.Popen(
                    [sys.executable, "-P", "-B", "-c", _LIFELINE_WORKER, str(source), str(reader)],
                    stdout=subprocess.PIPE,
                    start_new_session=True,
                    pass_fds=(reader,),
                )
            try:
                with DefaultSelector() as selector:
                    selector.register(process.stdout, EVENT_READ)
                    self.assertTrue(selector.select(5), "Worker did not reach its watched state")
                self.assertEqual(process.stdout.readline(), b"ready\n")
                os.kill(process.pid, signal.SIGSTOP)
                lifeline.close()
                self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                process.stdout.close()

    def test_rejects_an_oversized_request_without_poisoning_the_worker_connection(self):
        processes = []
        with (
            _replace_worker("normal", processes),
            _BrowserWorker(self.database, "configuration", 3) as worker,
        ):
            with self.assertRaisesRegex(ValueError, "request exceeds the frame limit"):
                worker.execute(0, "x" * 256)
            self.assertEqual(worker.execute(0, "expected-job").to_dict()["value"], 38)
        self.assertEqual(processes[0].returncode, 0)

    def test_validates_timeout_for_both_entry_points_even_when_no_work_is_claimed(self):
        with BrowserRunStore(self.database) as store:
            for seconds in (0, -1, True, 1.5, 86401):
                with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, "timeout"):
                    store.run(limit=0, worker_timeout=seconds)
        study = self.root / "study"
        with BrowserStudyStore(study, create=True) as store:
            store.initialize(BrowserStudy.load(EXAMPLE / "study-dag.json"))
            with self.assertRaisesRegex(ValueError, "timeout"):
                store.run(limit=0, worker_timeout=0)
        bad = _command("browser-work", self.database, "--worker-timeout", 0, check=False)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("worker timeout", bad.stderr)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_real_worker_interruption_and_resume_match_a_complete_chromium_run(self):
        run = _BrowserWorker.execute

        def interrupt(worker, position, job_id):
            if position == 1:
                os.kill(worker._process.pid, signal.SIGSTOP)
            return run(worker, position, job_id)

        baseline = self.root / "baseline.sqlite"
        with BrowserRunStore(baseline, create=True) as store:
            store.initialize(self.dataset, self.plan)
            self.assertEqual(store.run()["completed"], 4)
            serial = store.export().to_dict()
        with (
            patch.object(_BrowserWorker, "execute", interrupt),
            BrowserRunStore(self.database) as store,
            self.assertRaisesRegex(ValueError, "document-navigation.*deadline"),
        ):
            store.run(worker_timeout=3)
        status = json.loads(_command("browser-status", self.database).stdout)
        self.assertEqual((status["completed"], status["pending"], status["leased"]), (1, 3, 0))
        resume = _command("browser-work", self.database, "--worker-timeout", 10)
        self.assertEqual(json.loads(resume.stdout)["completed"], 3)
        self.assertEqual(
            json.loads(_command("browser-export", self.database, "--trace").stdout), serial
        )

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_short_lease_survives_a_pause_without_duplicating_the_case(self):
        serial = run_browser_benchmark(self.dataset, self.plan).to_dict()
        execute = _BrowserWorker.execute
        ready = Event()
        children = []

        def pause(worker, position, job_id):
            child = worker._process
            children.append(child)
            os.kill(child.pid, signal.SIGSTOP)
            ready.set()
            return execute(worker, position, job_id)

        def run_worker():
            with BrowserRunStore(self.database) as worker:
                return worker.run(shard=(0, 4), lease_seconds=1, worker_timeout=15)

        with (
            patch.object(_BrowserWorker, "execute", pause),
            ThreadPoolExecutor(max_workers=1) as executor,
            BrowserRunStore(self.database) as operator,
        ):
            pending = executor.submit(run_worker)
            self.assertTrue(ready.wait(10))
            try:
                sleep(1.2)
                self.assertEqual(operator.status()["leased"], 1)
                with operator._transaction():
                    snapshot = operator._load_snapshot()
                self.assertIsNone(operator._claim_next(snapshot, 0, 4, 1))
            finally:
                os.kill(children[0].pid, signal.SIGCONT)
            progress = pending.result(timeout=10)
            self.assertEqual(
                (progress["claimed"], progress["completed"], progress["discarded"]), (1, 1, 0)
            )
        with BrowserRunStore(self.database) as store:
            self.assertEqual(store.run(worker_timeout=15)["completed"], 3)
            self.assertEqual(store.export().to_dict(), serial)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_supervised_fork_join_preserves_verified_gate_and_member_traces(self):
        study = BrowserStudy.load(EXAMPLE / "study-dag.json")

        def capture(directory, timeout):
            with BrowserStudyStore(directory, create=True) as store:
                store.initialize(study)
                store.prepare()
                first = store.run(limit=6, worker_timeout=timeout)
                second = store.run(worker_timeout=timeout)
                self.assertEqual((first["completed"], second["completed"]), (6, 10))
                return store.report(details=True), [
                    store.export(run.variant, run.seed).to_dict() for run in study.runs
                ]

        self.assertEqual(capture(self.root / "normal", None), capture(self.root / "bounded", 10))
