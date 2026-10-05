import os
import signal
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import sleep
from unittest.mock import patch

from webagentbench import MiniWoBRunStore, MiniWoBSuite, partition_miniwob_suite, run_miniwob
from webagentbench.browser_store import _job_id
from webagentbench.browser_worker import _WorkerUnavailable
from webagentbench.miniwob_worker import _MiniWoBWorker


class MiniWoBWorkerProtocolTests(unittest.TestCase):
    def test_request_identifies_one_case_in_the_worker_workload(self):
        worker = _MiniWoBWorker(Path("queue.sqlite"), "sealed-suite", 5)
        episode = {"id": "click-button-42"}
        with patch.object(worker, "_request", return_value=episode) as request:
            self.assertEqual(worker.execute(2, "click-button-42"), episode)
            request.assert_called_once_with(2, _job_id("sealed-suite", 2, "click-button-42"))
            with self.assertRaisesRegex(ValueError, "different case"):
                worker.execute(2, "click-button-73")

    def test_transport_loss_keeps_the_case_id_and_failure_kind(self):
        worker = _MiniWoBWorker(Path("queue.sqlite"), "sealed-suite", 5)
        for kind in ("deadline", "exited"):
            with (
                self.subTest(kind=kind),
                patch.object(
                    worker, "_request", side_effect=_WorkerUnavailable(kind, "worker lost")
                ),
                self.assertRaisesRegex(_WorkerUnavailable, "click-button-42.*worker lost") as error,
            ):
                worker.execute(0, "click-button-42")
            self.assertEqual(error.exception.kind, kind)


@unittest.skipUnless(
    os.name == "posix" and os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"),
    "requires pinned official MiniWoB and POSIX process groups",
)
class OfficialMiniWoBWorkerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="miniwob-supervised-")
        self.addCleanup(scratch.cleanup)
        self.store = Path(scratch.name) / "run.sqlite"
        self.assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
        starter = Path(__file__).resolve().parents[1] / "examples/miniwob/suite.json"
        manifest = MiniWoBSuite.load(starter).to_dict()
        selected = {"button", "sequence-budget", "text-failure"}
        manifest["cases"] = [case for case in manifest["cases"] if case["id"] in selected]
        self.suite = MiniWoBSuite.from_dict(manifest)
        with MiniWoBRunStore(self.store, create=True) as store:
            store.initialize(self.suite, self.assets)

    def test_deadline_kills_owned_process_and_resumes_after_a_retained_episode(self):
        expected = run_miniwob(self.suite, self.assets)
        execute = _MiniWoBWorker.execute
        stopped = []

        def stall_after_first(worker, position, case_id):
            if position == 1:
                worker.seconds = 1
                stopped.append(worker._process)
                os.kill(worker._process.pid, signal.SIGSTOP)
            return execute(worker, position, case_id)

        with (
            MiniWoBRunStore(self.store) as store,
            patch.object(_MiniWoBWorker, "execute", stall_after_first),
            self.assertRaisesRegex(_WorkerUnavailable, "sequence-budget.*deadline") as error,
        ):
            store.run(worker_timeout=15)
        self.assertEqual(error.exception.kind, "deadline")
        self.assertEqual([worker.poll() for worker in stopped], [-signal.SIGKILL])
        with MiniWoBRunStore(self.store) as store:
            status = store.status()
            self.assertEqual((status["completed"], status["queued"], status["leased"]), (1, 2, 0))
            diagnosed = store.jobs(state="queued")["jobs"][0]
            self.assertEqual(diagnosed["case_id"], "sequence-budget")
            self.assertEqual(diagnosed["worker_failure"]["kind"], "deadline")
            self.assertEqual(diagnosed["worker_failure"]["count"], 1)
            self.assertIsNone(diagnosed["outcome"])

        def exit_before_receiving_case(worker, position, case_id):
            os.kill(worker._process.pid, signal.SIGKILL)
            return execute(worker, position, case_id)

        with (
            MiniWoBRunStore(self.store) as store,
            patch.object(_MiniWoBWorker, "execute", exit_before_receiving_case),
            self.assertRaisesRegex(
                _WorkerUnavailable, "sequence-budget.*(exited|disconnected)"
            ) as error,
        ):
            store.run(worker_timeout=15)
        self.assertEqual(error.exception.kind, "exited")
        with MiniWoBRunStore(self.store) as store:
            diagnosed = store.jobs(state="queued")["jobs"][0]
            self.assertEqual(diagnosed["worker_failure"]["kind"], "exited")
            self.assertEqual(diagnosed["worker_failure"]["count"], 2)
            self.assertEqual(store.run(worker_timeout=15)["completed"], 2)
            self.assertEqual(store.export(), expected)
            finished = store.jobs(state="completed")["jobs"][1]
            self.assertEqual(finished["worker_failure"], diagnosed["worker_failure"])
            self.assertEqual(finished["outcome"]["reason"], "step_limit")
        self.assertEqual(
            [row["reason"] for row in expected["episodes"]],
            ["terminated", "step_limit", "terminated"],
        )
        self.assertEqual([row["raw_reward"] for row in expected["episodes"]], [1.0, 0.0, -1.0])

    def test_batch_deadline_stops_owned_chromium_and_preserves_pending_official_cases(self):
        expected = run_miniwob(self.suite, self.assets)
        execute = _MiniWoBWorker.execute
        stopped = []
        with patch("webagentbench.browsergym_coordinator.monotonic", return_value=100) as clock:

            def suspend_second(worker, position, case_id):
                if position == 1:
                    stopped.append(worker._process)
                    os.kill(worker._process.pid, signal.SIGSTOP)
                    clock.return_value = 111
                return execute(worker, position, case_id)

            with (
                patch.object(_MiniWoBWorker, "execute", suspend_second),
                MiniWoBRunStore(self.store) as store,
            ):
                first = store.run(run_timeout=10, worker_timeout=20)
                self.assertEqual(
                    first,
                    {"claimed": 2, "completed": 1, "discarded": 1, "run_deadline_reached": True},
                )
                waiting = store.jobs(state="queued")["jobs"]
                self.assertEqual(
                    [job["case_id"] for job in waiting], ["sequence-budget", "text-failure"]
                )
                self.assertTrue(all(job["worker_failure"] is None for job in waiting))
        self.assertEqual([child.poll() for child in stopped], [-signal.SIGKILL])
        with MiniWoBRunStore(self.store) as recovered:
            self.assertEqual(recovered.run(worker_timeout=20)["completed"], 2)
            self.assertEqual(recovered.export(), expected)

    def test_cancelling_a_live_official_job_stops_its_worker_and_allows_explicit_requeue(self):
        expected = run_miniwob(self.suite, self.assets)
        execute = _MiniWoBWorker.execute
        arrived = Event()
        owned = []

        def suspend_first(worker, position, case_id):
            if position == 0:
                owned.append(worker._process)
                os.kill(worker._process.pid, signal.SIGSTOP)
                arrived.set()
            return execute(worker, position, case_id)

        def work():
            with MiniWoBRunStore(self.store) as worker:
                return worker.run(worker_timeout=20)

        with MiniWoBRunStore(self.store) as operator:
            with (
                ThreadPoolExecutor(max_workers=1) as executor,
                patch.object(_MiniWoBWorker, "execute", suspend_first),
            ):
                pending = executor.submit(work)
                self.assertTrue(arrived.wait(timeout=10))
                job = operator.jobs(state="leased")["jobs"][0]
                self.assertEqual(job["case_id"], "button")
                self.assertTrue(operator.cancel(job["job_id"]))
                self.assertEqual(
                    pending.result(timeout=6), {"claimed": 1, "completed": 0, "discarded": 1}
                )
            self.assertEqual([process.poll() for process in owned], [-signal.SIGKILL])
            cancelled = operator.jobs(state="cancelled")["jobs"][0]
            self.assertIsNone(cancelled["worker_failure"])
            self.assertEqual(operator.run(worker_timeout=20)["completed"], 2)
            self.assertTrue(operator.requeue(job["job_id"]))
            self.assertEqual(operator.run(worker_timeout=20)["completed"], 1)
            self.assertEqual(operator.export(), expected)

    def test_import_revokes_a_live_claim_and_terminates_its_browser_worker(self):
        expected = run_miniwob(self.suite, self.assets)
        first = partition_miniwob_suite(self.suite, (0, 3))
        evidence = run_miniwob(first, self.assets)
        execute = _MiniWoBWorker.execute
        ready = Event()
        stopped = []

        def pause_first(worker, position, case_id):
            stopped.append(worker._process)
            os.kill(worker._process.pid, signal.SIGSTOP)
            ready.set()
            return execute(worker, position, case_id)

        def run_worker():
            with MiniWoBRunStore(self.store) as worker:
                return worker.run(worker_timeout=15)

        with (
            patch.object(_MiniWoBWorker, "execute", pause_first),
            ThreadPoolExecutor(max_workers=1) as executor,
            MiniWoBRunStore(self.store) as operator,
        ):
            pending = executor.submit(run_worker)
            self.assertTrue(ready.wait(10))
            imported = operator.import_trace(evidence)
            self.assertEqual((imported["imported"], imported["revoked_leases"]), (1, 1))
            self.assertEqual(
                pending.result(timeout=8), {"claimed": 1, "completed": 0, "discarded": 1}
            )
            self.assertEqual([worker.poll() for worker in stopped], [-signal.SIGKILL])
        with MiniWoBRunStore(self.store) as resumed:
            self.assertEqual(resumed.run(worker_timeout=15)["completed"], 2)
            self.assertEqual(resumed.export(), expected)
            self.assertTrue(all(job["worker_failure"] is None for job in resumed.jobs()["jobs"]))

    def test_short_lease_remains_owned_until_official_episode_finishes(self):
        shard = (0, 3)
        expected = run_miniwob(partition_miniwob_suite(self.suite, shard), self.assets)
        execute = _MiniWoBWorker.execute
        ready = Event()
        children = []

        def pause(worker, position, case_id):
            child = worker._process
            children.append(child)
            os.kill(child.pid, signal.SIGSTOP)
            ready.set()
            return execute(worker, position, case_id)

        def run_worker():
            with MiniWoBRunStore(self.store) as worker:
                return worker.run(shard=shard, lease_seconds=1, worker_timeout=15)

        with (
            patch.object(_MiniWoBWorker, "execute", pause),
            ThreadPoolExecutor(max_workers=1) as executor,
            MiniWoBRunStore(self.store) as operator,
        ):
            pending = executor.submit(run_worker)
            self.assertTrue(ready.wait(10))
            try:
                sleep(1.2)
                self.assertEqual(operator.status()["leased"], 1)
                self.assertIsNone(operator._claim_next(self.suite, 1, shard=shard))
            finally:
                os.kill(children[0].pid, signal.SIGCONT)
            self.assertEqual(
                pending.result(timeout=10), {"claimed": 1, "completed": 1, "discarded": 0}
            )
            self.assertEqual(operator.export(shard=shard), expected)
