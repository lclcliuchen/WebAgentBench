import os
import signal
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from test_browsergym import _cutoff_trace, _inputs

from webagentbench import BrowserGymRunStore, run_browsergym_suite
from webagentbench.browser_worker import _WorkerUnavailable
from webagentbench.browsergym import _encoded, _Images, _select_evidence
from webagentbench.browsergym_runtime import _BrowserGymCaseError
from webagentbench.browsergym_worker import _BrowserGymWorker

_LARGE_OBSERVATION_WORKER = """
import sys
sys.path.insert(0, sys.argv.pop(1))
from webagentbench.browser_worker import _reply, _requests
from webagentbench.browsergym_worker import _MAX_RESPONSE_BYTES

values = {f"field-{index}": chr(0x1F642) * 4096 for index in range(16)}
observation = {"page": "intake.html", "values": values}
steps = [{"action": "next", "observation": observation} for _ in range(16)]
_reply({"kind":"ready","configuration_id":sys.argv[-1],"version":"test-runtime"})
for position, job_id in _requests():
    case = {"id": "case", "reset": observation, "steps": steps}
    outcome = {"observation": case, "images": {}}
    _reply({"kind": "outcome", "position": position, "job_id": job_id, "outcome": outcome},
           _MAX_RESPONSE_BYTES)
"""


class BrowserGymWorkerProtocolTests(unittest.TestCase):
    def test_validates_case_binding_and_the_returned_screenshot_bytes(self):
        trace = _cutoff_trace()
        row = trace.to_dict()["cases"][0]
        image_id = row["reset"]["image_id"]
        body = trace.png(image_id)
        worker = _BrowserGymWorker(Path("queue.db"), "sealed-workload", 3)
        images = _Images()
        observation = {key: row[key] for key in ("id", "reset", "steps")}
        outcome = {"observation": observation, "images": _encoded(((image_id, body),))}
        with patch.object(worker, "_request", return_value=outcome):
            self.assertEqual(worker.execute(0, row["id"], images.add), observation)
            self.assertEqual(images.pngs, {image_id: body})
            with self.assertRaisesRegex(ValueError, "different case"):
                worker.execute(0, "another", images.add)
        outcome["images"] = _encoded(((image_id, b"wrong payload"),))
        with patch.object(worker, "_request", return_value=outcome):
            with self.assertRaisesRegex(ValueError, "checksum"):
                worker.execute(0, row["id"], images.add)

    def test_labels_transport_deadline_and_exit_as_case_execution_failures(self):
        worker = _BrowserGymWorker(Path("queue.db"), "sealed-workload", 3)
        for reason in ("deadline", "exited"):
            with (
                self.subTest(reason=reason),
                patch.object(
                    worker, "_request", side_effect=_WorkerUnavailable(reason, "worker unavailable")
                ),
            ):
                with self.assertRaises(_BrowserGymCaseError) as rejected:
                    worker.execute(0, "case", _Images().add)
                self.assertEqual(rejected.exception.kind, "worker_" + reason)

    @unittest.skipUnless(os.name == "posix", "worker process groups require POSIX")
    def test_transports_large_unicode_observations_within_the_archive_budget(self):
        with patch.object(_BrowserGymWorker, "entry", _LARGE_OBSERVATION_WORKER):
            with _BrowserGymWorker(Path("queue.db"), "sealed-workload", 5) as worker:
                outcome = worker.execute(0, "case", _Images().add)
        values = outcome["steps"][-1]["observation"]["values"]
        self.assertEqual(
            (len(outcome["steps"]), len(values), len(values["field-0"])), (16, 16, 4096)
        )


@unittest.skipUnless(
    os.name == "posix" and os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1",
    "requires BrowserGym and POSIX process groups",
)
class BrowserGymWorkerLiveTests(unittest.TestCase):
    def test_import_publishes_verified_keyboard_case_and_terminates_its_stale_worker(self):
        fixtures = Path(__file__).resolve().parents[1] / "examples" / "browsergym" / "keyboard"
        dataset, plan, suite = _inputs(fixtures)
        suite = replace(suite, cases=(suite.cases[0], suite.cases[2]))
        reference = run_browsergym_suite(dataset, plan, suite)
        arrived = _select_evidence(reference, replace(suite, cases=suite.cases[:1]))
        execute = _BrowserGymWorker.execute
        ready = Event()
        children = []

        def freeze(worker, position, case_id, add_image):
            children.append(worker._process)
            os.kill(worker._process.pid, signal.SIGSTOP)
            ready.set()
            return execute(worker, position, case_id, add_image)

        def work(database):
            with BrowserGymRunStore(database) as worker:
                return worker.run(worker_timeout=15)

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "keyboard.db"
            with BrowserGymRunStore(database, create=True) as operator:
                operator.initialize(dataset, plan, suite)
                with (
                    ThreadPoolExecutor(max_workers=1) as workers,
                    patch.object(_BrowserGymWorker, "execute", freeze),
                ):
                    pending = workers.submit(work, database)
                    self.assertTrue(ready.wait(10))
                    imported = operator.import_trace(arrived)
                    self.assertEqual((imported["imported"], imported["revoked_leases"]), (1, 1))
                    self.assertEqual(
                        pending.result(timeout=5), {"claimed": 1, "completed": 0, "discarded": 1}
                    )
                self.assertEqual(children[0].poll(), -signal.SIGKILL)
                self.assertEqual(operator.verify()["failure_records"], 0)
                self.assertEqual(operator.run(worker_timeout=15)["completed"], 1)
                self.assertEqual(operator.export(), reference)

    def test_parallel_protocol_failure_stops_a_stalled_peer_without_losing_jobs(self):
        dataset, plan, suite = _inputs()
        suite = replace(suite, cases=suite.cases[:2])
        reference = run_browsergym_suite(dataset, plan, suite)
        execute = _BrowserGymWorker.execute
        stalled = Event()
        children = []

        def abort_batch(worker, position, case_id, add_image):
            children.append(worker._process)
            if position == 0:
                os.kill(worker._process.pid, signal.SIGSTOP)
                stalled.set()
                return execute(worker, position, case_id, add_image)
            self.assertTrue(stalled.wait(10))
            raise ValueError("BrowserGym worker recorded a different case")

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "study.db"
            with BrowserGymRunStore(database, create=True) as store:
                store.initialize(dataset, plan, suite)
                with (
                    patch.object(_BrowserGymWorker, "execute", abort_batch),
                    self.assertRaisesRegex(ValueError, "recorded a different case"),
                ):
                    store.run(workers=2, worker_timeout=20)
                self.assertEqual(len(children), 2)
                self.assertTrue(all(child.poll() == -signal.SIGKILL for child in children))
                self.assertEqual(store.status()["queued"], 2)
                self.assertEqual(store.verify()["failure_records"], 0)
                self.assertEqual(store.run(workers=2, worker_timeout=15)["completed"], 2)
                self.assertEqual(store.export().id, reference.id)

    def test_cancelling_a_live_lease_terminates_its_child_and_requeue_recovers_trace(self):
        dataset, plan, suite = _inputs()
        suite = replace(suite, cases=suite.cases[:2])
        reference = run_browsergym_suite(dataset, plan, suite)
        execute = _BrowserGymWorker.execute
        ready = Event()
        children = []

        def freeze(worker, position, case_id, add_image):
            if position == 1:
                children.append(worker._process)
                os.kill(worker._process.pid, signal.SIGSTOP)
                ready.set()
            return execute(worker, position, case_id, add_image)

        def work(database):
            with BrowserGymRunStore(database) as worker:
                return worker.run(worker_timeout=20)

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "study.db"
            with BrowserGymRunStore(database, create=True) as operator:
                operator.initialize(dataset, plan, suite)
                job_id = operator.jobs()["jobs"][1]["job_id"]
                with (
                    ThreadPoolExecutor(max_workers=1) as workers,
                    patch.object(_BrowserGymWorker, "execute", freeze),
                ):
                    pending = workers.submit(work, database)
                    self.assertTrue(ready.wait(15))
                    self.assertEqual(operator.jobs()["jobs"][1]["state"], "leased")
                    self.assertTrue(operator.cancel(job_id))
                    self.assertEqual(
                        pending.result(timeout=5), {"claimed": 2, "completed": 1, "discarded": 1}
                    )
                self.assertEqual(children[0].poll(), -signal.SIGKILL)
                self.assertEqual(operator.status()["cancelled"], 1)
                self.assertEqual(operator.verify()["failure_records"], 0)
                self.assertTrue(operator.requeue(job_id))
                self.assertEqual(operator.run(worker_timeout=15)["completed"], 1)
                self.assertEqual(operator.verify()["control_events"], 2)
                self.assertEqual(operator.export().id, reference.id)

    def test_stalled_worker_can_be_terminated_and_resumed_to_the_exact_native_trace(self):
        dataset, plan, suite = _inputs()
        suite = replace(suite, cases=(*suite.cases[:2], suite.cases[-1]))
        reference = run_browsergym_suite(dataset, plan, suite)
        execute = _BrowserGymWorker.execute
        record_failure = BrowserGymRunStore._record_failure
        stopped = []

        def freeze(worker, position, case_id, add_image):
            if position == 1:
                stopped.append(worker._process)
                os.kill(worker._process.pid, signal.SIGSTOP)
            return execute(worker, position, case_id, add_image)

        def persist_after_process_exit(store, claim, runtime_id, kind, *, elapsed_us=None):
            self.assertEqual(stopped[0].wait(timeout=2), -signal.SIGKILL)
            return record_failure(store, claim, runtime_id, kind, elapsed_us=elapsed_us)

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "study.db"
            with BrowserGymRunStore(database, create=True) as store:
                store.initialize(dataset, plan, suite)
                with (
                    patch.object(_BrowserGymWorker, "execute", freeze),
                    patch.object(BrowserGymRunStore, "_record_failure", persist_after_process_exit),
                ):
                    self.assertEqual(
                        store.run(worker_timeout=5),
                        {"claimed": 2, "completed": 1, "discarded": 0, "failed": 1},
                    )
                self.assertEqual(stopped[0].poll(), -signal.SIGKILL)
                status = store.status()
                self.assertEqual(
                    (status["completed"], status["leased"], status["queued"]), (1, 0, 1)
                )
                self.assertEqual(
                    status["last_failures"],
                    [{"case_id": "stock-limit-success", "attempt": 1, "kind": "worker_deadline"}],
                )
            with BrowserGymRunStore(database) as resumed:
                self.assertEqual(resumed.run(worker_timeout=10, retry_failed=True)["completed"], 2)
                self.assertEqual(resumed.export().id, reference.id)
                self.assertEqual(resumed.verify()["failure_records"], 1)
                archive = Path(directory) / "resumed.json"
                direct = Path(directory) / "direct.json"
                resumed.export().save(archive)
                reference.save(direct)
                self.assertEqual(archive.read_bytes(), direct.read_bytes())

    def test_run_deadline_discards_only_the_active_native_case_and_keeps_it_retryable(self):
        dataset, plan, suite = _inputs()
        suite = replace(suite, cases=suite.cases[:2])
        reference = run_browsergym_suite(dataset, plan, suite)
        execute = _BrowserGymWorker.execute
        stopped = []

        with patch("webagentbench.browsergym_coordinator.monotonic", return_value=100) as clock:

            def freeze(worker, position, case_id, add_image):
                if position == 1:
                    stopped.append(worker._process)
                    os.kill(worker._process.pid, signal.SIGSTOP)
                    clock.return_value = 104
                return execute(worker, position, case_id, add_image)

            with (
                tempfile.TemporaryDirectory() as directory,
                BrowserGymRunStore(Path(directory) / "run.db", create=True) as store,
            ):
                store.initialize(dataset, plan, suite)
                with patch.object(_BrowserGymWorker, "execute", freeze):
                    receipt = store.run(run_timeout=4, worker_timeout=15)
                self.assertEqual(receipt["completed"], 1)
                self.assertEqual(receipt["discarded"], 1)
                self.assertTrue(receipt["run_deadline_reached"])
                self.assertEqual(stopped[0].poll(), -signal.SIGKILL)
                self.assertEqual(store.verify()["failure_records"], 0)
                self.assertEqual(store.verify()["timing_records"], 1)
                self.assertEqual(store.status()["queued"], 1)
                self.assertEqual(store.run(worker_timeout=15)["completed"], 1)
                self.assertEqual(store.export().id, reference.id)
