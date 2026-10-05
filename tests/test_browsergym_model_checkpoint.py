import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

from webagentbench.browser import _TaskError
from webagentbench.browser_policy import BrowserPolicyRequest
from webagentbench.browser_policy_usage import _TokenUsage
from webagentbench.browsergym_model_checkpoint import _DecisionCheckpoint
from webagentbench.cli import main


class BrowserGymModelCheckpointTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = directory / "decisions.sqlite"
        self.request = BrowserPolicyRequest(
            "dataset", "plan", "policy", "case", "fixture.html", 0, 0, (), ()
        )
        self.deadline = monotonic() + 10
        self.usage = _TokenUsage(42, 9, 4)

    def open(self):
        checkpoint = self.enterContext(_DecisionCheckpoint(self.path))
        checkpoint.initialize("binding", 2)
        return checkpoint

    def test_reopen_uses_only_committed_decisions_and_keeps_usage(self):
        checkpoint = self.open()
        second = replace(self.request, call_index=1, step=1)
        predict = Mock(side_effect=[("press", self.usage), KeyboardInterrupt])
        self.assertEqual(
            checkpoint.resolve(self.request, self.deadline, predict), ("press", self.usage)
        )
        with self.assertRaises(KeyboardInterrupt):
            checkpoint.resolve(second, self.deadline, predict)
        checkpoint.finish(1)

        reopened = self.open()
        retry = Mock(return_value=(None, None))
        self.assertEqual(
            reopened.resolve(self.request, self.deadline, retry), ("press", self.usage)
        )
        self.assertEqual(reopened.resolve(second, self.deadline, retry), (None, None))
        retry.assert_called_once_with(second, self.deadline)
        reopened.finish(2)

    def test_changed_binding_or_observation_stops_before_prediction(self):
        checkpoint = self.open()
        original = Mock(return_value=("press", None))
        checkpoint.resolve(self.request, self.deadline, original)
        with _DecisionCheckpoint(self.path) as changed:
            with self.assertRaisesRegex(ValueError, "another workload or runtime"):
                changed.initialize("other-binding", 2)
        provider = Mock()
        changed = replace(self.request, observations=(("code", "text", "other"),))
        with self.assertRaisesRegex(ValueError, "observed request sequence"):
            checkpoint.resolve(changed, self.deadline, provider)
        with self.assertRaisesRegex(ValueError, "before replaying"):
            checkpoint.finish(0)
        provider.assert_not_called()
        checkpoint.finish(1)

    def test_rejects_missing_and_modified_decisions_on_open(self):
        checkpoint = self.open()
        checkpoint.resolve(self.request, self.deadline, Mock(return_value=("press", self.usage)))
        with checkpoint.connection:
            checkpoint.connection.execute("UPDATE decisions SET usage = 'null'")
        with _DecisionCheckpoint(self.path) as changed:
            with self.assertRaisesRegex(ValueError, "invalid decision"):
                changed.initialize("binding", 2)
        with checkpoint.connection:
            checkpoint.connection.execute("DELETE FROM decisions")
        with _DecisionCheckpoint(self.path) as changed:
            with self.assertRaisesRegex(ValueError, "lost part of its decision sequence"):
                changed.initialize("binding", 2)

    def test_one_connection_can_publish_the_next_decision(self):
        checkpoint = self.open()
        peer = self.open()
        duplicate = Mock()

        def predict(request, deadline):
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                peer.resolve(request, deadline, duplicate)
            return "press", self.usage

        checkpoint.resolve(self.request, self.deadline, predict)
        self.assertEqual(
            peer.resolve(self.request, self.deadline, duplicate), ("press", self.usage)
        )
        duplicate.assert_not_called()
        peer.finish(1)

    def test_out_of_order_and_expired_calls_preserve_the_empty_checkpoint(self):
        checkpoint = self.open()
        predict = Mock()
        with self.assertRaisesRegex(ValueError, "call out of order"):
            checkpoint.resolve(replace(self.request, call_index=1), self.deadline, predict)
        with self.assertRaisesRegex(_TaskError, "timeout"):
            checkpoint.resolve(self.request, monotonic() - 1, predict)
        predict.assert_not_called()
        checkpoint.finish(0)

    def test_cli_rejects_checkpoint_and_rollback_file_aliases_before_execution(self):
        fixtures = Path(__file__).resolve().parents[1] / "examples" / "browsergym"
        dataset, plan, suite = (
            fixtures / name for name in ("dataset.json", "plan.json", "suite.json")
        )
        before = dataset.read_bytes()
        for output, checkpoint in (
            (self.path, dataset),
            (self.path, self.path),
            (self.path.with_name(self.path.name + "-journal"), self.path),
        ):
            with (
                self.subTest(output=output, checkpoint=checkpoint),
                redirect_stderr(StringIO()) as stderr,
                self.assertRaises(SystemExit),
            ):
                main(
                    [
                        "benchmark",
                        "browsergym-model-http",
                        str(dataset),
                        str(plan),
                        str(suite),
                        str(output),
                        "--model",
                        "local",
                        "--endpoint",
                        "http://127.0.0.1:9/model",
                        "--checkpoint",
                        str(checkpoint),
                    ]
                )
            self.assertIn("checkpoint output must differ from its inputs", stderr.getvalue())
        self.assertEqual(dataset.read_bytes(), before)
        self.assertFalse(self.path.exists())
