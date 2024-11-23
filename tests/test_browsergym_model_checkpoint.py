import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

from agentlab.browser import _TaskError
from agentlab.browser_policy import BrowserPolicyRequest
from agentlab.browser_policy_usage import _TokenUsage
from agentlab.browsergym_model_checkpoint import _DecisionCheckpoint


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
