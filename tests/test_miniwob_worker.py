import unittest
from pathlib import Path
from unittest.mock import patch

from agentlab.browser_store import _job_id
from agentlab.browser_worker import _WorkerUnavailable
from agentlab.miniwob_worker import _MiniWoBWorker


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
