import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webagentbench import ExperimentStore, Plan
from webagentbench.store import _evaluate

ROOT = Path(__file__).resolve().parents[1]


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temporary) / "parallel experiment.sqlite"
        data = Plan.load(ROOT / "examples" / "numeric.json").to_dict()
        data["matrix"] = {}
        self.plan = Plan.from_dict(data)
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)

    def test_other_worker_can_commit_while_first_worker_evaluates(self):
        order = []

        def interleave(plan, trial):
            order.append(trial.position)
            if trial.position == 0:
                with ExperimentStore(self.path, readonly=True) as observer:
                    self.assertEqual(observer.schedule()["leased"], 1)
                with ExperimentStore(self.path) as other:
                    self.assertEqual(other.run(limit=1)["processed"], 1)
            return _evaluate(plan, trial)

        with (
            ExperimentStore(self.path) as store,
            patch("webagentbench.store._evaluate", side_effect=interleave),
        ):
            self.assertEqual(store.run(limit=1), {"processed": 1, "completed": 1, "failed": 0})
            self.assertEqual(order, [0, 1])
            self.assertEqual([row["attempts"] for row in store.query()], [1, 1])
            self.assertEqual(store.schedule()["pending"], 0)
        with ExperimentStore(self.path, readonly=True) as store:
            store.verify(recompute=True)

    def test_worker_exit_leaves_a_lease_that_expires_and_is_reclaimed(self):
        abruptly_exit = """
import os
import sys
from unittest.mock import patch
from webagentbench import ExperimentStore

with ExperimentStore(sys.argv[1]) as store:
    with patch("webagentbench.store._now_ms", return_value=1000):
        with patch("webagentbench.store._evaluate", side_effect=lambda *_: os._exit(17)):
            store.run(lease_seconds=1)
"""
        result = subprocess.run(
            [sys.executable, "-c", abruptly_exit, str(self.path)],
            cwd=ROOT,
            timeout=10,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 17, result.stderr)
        with ExperimentStore(self.path) as store:
            with patch("webagentbench.store._now_ms", return_value=1500):
                self.assertEqual(
                    store.schedule(),
                    {
                        "plan_id": self.plan.id,
                        "pending": 2,
                        "queued": 1,
                        "leased": 1,
                        "expired": 0,
                    },
                )
                self.assertEqual(store.run(limit=1)["completed"], 1)
                self.assertEqual(store.run()["processed"], 0)
                self.assertEqual([row["position"] for row in store.query(state="pending")], [0])
            with patch("webagentbench.store._now_ms", return_value=2000):
                self.assertEqual(store.schedule()["expired"], 1)
                self.assertEqual(store.run()["completed"], 1)
            self.assertEqual([row["attempts"] for row in store.query()], [1, 1])
            self.assertEqual(store.verify(recompute=True)["trials"], 2)

    def test_stale_worker_cannot_overwrite_reclaimed_work(self):
        with ExperimentStore(self.path) as store:
            with patch("webagentbench.store._now_ms", return_value=1000):
                trial, expired_token, old_attempt = store._claim_next(self.plan, 1)
            with patch("webagentbench.store._now_ms", return_value=2500):
                replacement, token, attempt = store._claim_next(self.plan, 1)
                self.assertEqual(trial, replacement)
                self.assertNotEqual(expired_token, token)
                self.assertFalse(
                    store._commit_claim(
                        trial,
                        expired_token,
                        old_attempt,
                        "failed",
                        {"error": "stale"},
                        None,
                    )
                )
                self.assertEqual(store.schedule()["leased"], 1)
                self.assertTrue(
                    store._commit_claim(trial, token, attempt, *_evaluate(self.plan, trial))
                )
            result = next(store.query())
            self.assertEqual((result["state"], result["attempts"]), ("completed", 1))

    def test_readonly_schedule_handles_an_older_store_and_run_upgrades_it(self):
        with sqlite3.connect(self.path) as old_store:
            old_store.execute("DROP TABLE worker_leases")
        with ExperimentStore(self.path, readonly=True) as store:
            self.assertEqual(
                store.schedule(),
                {
                    "plan_id": self.plan.id,
                    "pending": 2,
                    "queued": 2,
                    "leased": 0,
                    "expired": 0,
                },
            )
        with ExperimentStore(self.path) as store:
            self.assertEqual(store.run()["completed"], 2)
            self.assertEqual(store.schedule()["pending"], 0)
            self.assertEqual(store.verify(recompute=True)["trials"], 2)

    def test_schedule_cli_and_lease_duration_validation(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        command = [sys.executable, "-m", "webagentbench"]
        result = subprocess.run(
            command + ["schedule", str(self.path)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["queued"], 2)
        result = subprocess.run(
            command + ["run", str(self.path), "--lease-seconds", "0"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Lease duration", result.stderr)
        self.assertEqual(result.stdout, "")
