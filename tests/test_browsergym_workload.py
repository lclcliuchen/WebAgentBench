import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _cutoff_trace

from webagentbench import BrowserGymRunStore, BrowserGymWorkload


class BrowserGymWorkloadTests(unittest.TestCase):
    def test_embedded_workload_uses_the_same_format_and_checksum_as_the_file(self):
        native = _cutoff_trace()
        workload = BrowserGymWorkload.from_inputs(
            native.dataset, native.plan, native.suite, native.to_dict()["runtime"]["packages"]
        )
        document = workload.to_dict()
        package = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workload.json"
        workload.save(package)
        self.assertEqual(document, json.loads(package.read_text()))
        self.assertEqual(BrowserGymWorkload.from_dict(document), workload)
        digest = next(iter(document["fixtures"]))
        document["fixtures"][digest] = "YQ=="
        with self.assertRaisesRegex(ValueError, "checksum"):
            BrowserGymWorkload.from_dict(document)

    def test_offline_worker_rebuilds_the_exact_schedule_before_any_case_runs(self):
        native = _cutoff_trace()
        expected = native.to_dict()["runtime"]["packages"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                BrowserGymRunStore(root / "dispatch.db", create=True) as source,
                patch("webagentbench.browsergym_store._check_dependencies", return_value=expected),
            ):
                source.initialize(native.dataset, native.plan, native.suite)
                workload = source.workload()
                self.assertEqual(workload.id, source.status()["workload_id"])
                assignment = source.partitions(2)
                pack = root / "workload.json"
                workload.save(pack)
            loaded = BrowserGymWorkload.load(pack)
            self.assertEqual(loaded, workload)
            with (
                BrowserGymRunStore(root / "worker.db", create=True) as worker,
                patch(
                    "webagentbench.browsergym_store._check_dependencies",
                    side_effect=AssertionError("dispatch must not require the runtime"),
                ),
            ):
                self.assertTrue(worker.initialize_from_workload(loaded))
                self.assertFalse(worker.initialize_from_workload(loaded))
                self.assertEqual(worker.partitions(2), assignment)
                self.assertEqual(worker.status()["completed"], 0)
                self.assertIsNone(worker.status()["runtime"]["chromium"])

    def test_workload_verifies_fixture_bytes_and_canonical_workload_identity(self):
        native = _cutoff_trace()
        workload = BrowserGymWorkload.from_inputs(
            native.dataset, native.plan, native.suite, native.to_dict()["runtime"]["packages"]
        )
        with tempfile.TemporaryDirectory() as directory:
            pack = Path(directory) / "workload.json"
            workload.save(pack)
            body = json.loads(pack.read_bytes())
            body["workload_id"] = "0" * 64
            pack.write_text(json.dumps(body), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "identity differs"):
                BrowserGymWorkload.load(pack)
            body["workload_id"] = workload.id
            digest = next(iter(body["fixtures"]))
            body["fixtures"][digest] = "YQ=="
            pack.write_text(json.dumps(body), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum"):
                BrowserGymWorkload.load(pack)
