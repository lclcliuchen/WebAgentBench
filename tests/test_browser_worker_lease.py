import sqlite3
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from webagentbench.browser_worker import _monitor_leases
from webagentbench.store import _LEASE_SCHEMA


class BrowserWorkerLeaseTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "queue.sqlite"
        self.peer = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.peer.close)
        self.peer.execute(_LEASE_SCHEMA)
        self.peer.execute("INSERT INTO worker_leases VALUES (0, 'worker', 2000)")
        self.wall = self.enterContext(patch("webagentbench.browser_worker._now_ms", return_value=1_000))
        self.clock = self.enterContext(patch("webagentbench.browser_worker.monotonic", return_value=0.0))

    def expires(self):
        return self.peer.execute(
            "SELECT expires_at_ms FROM worker_leases WHERE position = 0"
        ).fetchone()[0]

    def test_live_owner_extends_its_claim_and_cannot_renew_a_peer_claim(self):
        with _monitor_leases(self.path) as watch, watch.claim(0, "worker", lease_seconds=1):
            self.assertEqual(self.expires(), 2_000)
            self.wall.return_value = 1_400
            self.clock.return_value = 0.4
            self.assertFalse(watch.is_set())
            self.assertEqual(self.expires(), 2_400)
            self.peer.execute("UPDATE worker_leases SET token = 'peer' WHERE position = 0")
            self.wall.return_value = 1_900
            self.clock.return_value = 0.9
            self.assertTrue(watch.is_set())
            self.assertEqual(self.expires(), 2_400)

    def test_an_expired_claim_stays_expired_even_when_the_token_still_matches(self):
        with _monitor_leases(self.path) as watch, watch.claim(0, "worker", lease_seconds=1):
            self.wall.return_value = 2_000
            self.clock.return_value = 1.0
            self.assertTrue(watch.is_set())
            self.assertEqual(self.expires(), 2_000)

    def test_busy_sqlite_allows_deadline_polling_and_retries_the_renewal(self):
        with _monitor_leases(self.path) as watch, watch.claim(0, "worker", lease_seconds=1):
            self.wall.return_value = 1_400
            self.clock.return_value = 0.4
            self.peer.execute("BEGIN IMMEDIATE")
            try:
                self.assertFalse(watch.is_set())
                self.assertEqual(self.expires(), 2_000)
            finally:
                self.peer.rollback()
            self.assertFalse(watch.is_set())
            self.assertEqual(self.expires(), 2_400)

    def test_coordinator_stop_takes_precedence_over_renewal(self):
        stopping = Event()
        with (
            _monitor_leases(self.path, stopping) as watch,
            watch.claim(0, "worker", lease_seconds=1),
        ):
            self.wall.return_value = 1_400
            self.clock.return_value = 0.4
            stopping.set()
            self.assertTrue(watch.is_set())
            self.assertEqual(self.expires(), 2_000)
