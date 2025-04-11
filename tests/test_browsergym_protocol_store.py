import shutil
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _cutoff_trace, _inputs
from test_browsergym_protocol import _audit_inputs, _blocked_definition

from agentlab import BrowserGymProtocol, BrowserGymProtocolStore, BrowserGymRunStore


class BrowserGymProtocolStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        self.dataset, self.plan, _ = _inputs()
        self.protocol = BrowserGymProtocol.from_dict(_blocked_definition())
        self.packages = _cutoff_trace().to_dict()["runtime"]["packages"]
        self.store = self.enterContext(BrowserGymProtocolStore(self.root, create=True))
        with patch(
            "agentlab.browsergym_protocol_store._check_dependencies", return_value=self.packages
        ):
            self.assertTrue(
                self.store.initialize(self.protocol, "evaluation", self.dataset, self.plan)
            )

    def test_catalog_fixes_workloads_and_reopens_without_original_files_or_browser_packages(self):
        initial = self.store.status()
        self.assertEqual(initial["scheduled_cases"], 42)
        self.assertEqual([block["cases"] for block in initial["blocks"]], [12, 12, 12, 6])
        self.assertFalse((self.root / "blocks").exists())
        with patch(
            "agentlab.browsergym_protocol_store._check_dependencies", return_value=self.packages
        ):
            self.assertFalse(
                self.store.initialize(self.protocol, "evaluation", self.dataset, self.plan)
            )
            with self.assertRaisesRegex(ValueError, "different phase or runtime"):
                self.store.initialize(self.protocol, "development", self.dataset, self.plan)
        with patch(
            "agentlab.browsergym_store._check_dependencies",
            side_effect=AssertionError("prepare is offline"),
        ):
            self.assertEqual(self.store.prepare(limit=1)["created"], 1)
            with BrowserGymProtocolStore(self.root, readonly=True) as reader:
                progress = reader.status()
                self.assertEqual(
                    [block["prepared"] for block in progress["blocks"]], [True, False, False, False]
                )
                self.assertEqual(progress["blocks"][0]["queued"], 12)
                self.assertEqual(progress["blocks"][3]["pending"], 6)
                with self.assertRaisesRegex(ValueError, "read-only"):
                    reader.prepare()
            with BrowserGymProtocolStore(self.root) as resumed:
                self.assertEqual(resumed.prepare()["created"], 3)
                self.assertEqual(resumed.prepare()["created"], 0)
        actual = self.store.status()
        self.assertEqual(
            [row["workload_id"] for row in actual["blocks"]],
            [row["workload_id"] for row in initial["blocks"]],
        )
        self.assertTrue(
            all(row["prepared"] and row["chromium"] is None for row in actual["blocks"])
        )

    def test_failed_block_preparation_leaves_the_catalog_resumable(self):
        with (
            patch.object(
                BrowserGymRunStore,
                "initialize_from_workload",
                side_effect=ValueError("write failed"),
            ),
            self.assertRaisesRegex(ValueError, "write failed"),
        ):
            self.store.prepare(limit=1)
        self.assertEqual(list((self.root / "blocks").iterdir()), [])
        self.assertEqual(self.store.prepare(limit=1)["prepared"], 1)

    def test_catalog_rejects_another_blocks_database_even_under_the_expected_name(self):
        self.store.prepare(limit=2)
        first, second = [self.root / "blocks" / name for name in ("00.sqlite", "01.sqlite")]
        shutil.copyfile(first, second)
        with self.assertRaisesRegex(ValueError, "block 1 differs from the sealed workload"):
            self.store.status()

    def test_catalog_rejects_a_changed_workspace_identity(self):
        self.store.connection.execute("UPDATE protocol_queue SET workspace_id = 'changed'")
        with self.assertRaisesRegex(ValueError, "catalog checksum"):
            self.store.status()


class BrowserGymProtocolExecutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        self.protocol, _, _ = _audit_inputs(blocked=True)
        self.native = _cutoff_trace()
        self.obs = self.native.to_dict()["cases"][0]
        self.runtime = self.native.to_dict()["runtime"]
        self.chromium = self.runtime["chromium"]
        self.cases, self.launches = [], []
        self.enterContext(patch("agentlab.browsergym_store._open_browsergym", self.browser))
        self.enterContext(
            patch(
                "agentlab.browsergym_store._check_dependencies",
                return_value=self.runtime["packages"],
            )
        )
        with (
            BrowserGymProtocolStore(self.root, create=True) as store,
            patch(
                "agentlab.browsergym_protocol_store._check_dependencies",
                return_value=self.runtime["packages"],
            ),
        ):
            store.initialize(self.protocol, "evaluation", self.native.dataset, self.native.plan)

    @contextmanager
    def browser(self, plan):
        self.launches.append(plan.id)

        def execute(case, add_image):
            self.cases.append(case.case_id)
            digest = self.obs["reset"]["image_id"]
            add_image(digest, self.native.png(digest))
            return {"reset": self.obs["reset"], "steps": self.obs["steps"]}

        yield self.chromium, execute

    def test_limit_applies_across_block_boundaries_and_resumes_in_order(self):
        with BrowserGymProtocolStore(self.root) as first:
            receipt = first.run(limit=3)
            self.assertEqual((receipt["claimed"], receipt["completed"]), (3, 3))
            self.assertEqual([row["completed"] for row in receipt["blocks"]], [2, 1])
            self.assertEqual(
                [row["prepared"] for row in first.status()["blocks"]], [True, True, False]
            )
        with BrowserGymProtocolStore(self.root) as resumed:
            receipt = resumed.run()
            self.assertEqual((receipt["claimed"], receipt["completed"]), (3, 3))
            self.assertEqual([row["block"] for row in receipt["blocks"]], [1, 2])
            self.assertEqual(resumed.status()["chromium"], self.chromium)
            self.assertEqual(resumed.run()["claimed"], 0)
        expected = [
            case.case_id
            for block in self.protocol.studies("evaluation")
            for case in block.schedule().cases
        ]
        self.assertEqual(self.cases, expected)
        self.assertEqual(len(self.launches), 4)

    def test_runtime_mismatch_cannot_write_or_pin_a_fresh_block(self):
        with BrowserGymProtocolStore(self.root) as store:
            self.assertEqual(store.run(block=0)["completed"], 2)
            self.chromium = "different-chromium"
            with self.assertRaisesRegex(ValueError, "protocol requires Chromium test-core"):
                store.run(block=1)
            second = store.status()["blocks"][1]
            self.assertIsNone(second["chromium"])
            self.assertEqual((second["queued"], second["completed"]), (2, 0))
        self.assertEqual(len(self.cases), 2)
