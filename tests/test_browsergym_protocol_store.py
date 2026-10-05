import json
import shutil
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_browsergym import _FIXTURE, _cutoff_trace, _inputs
from test_browsergym_protocol import _audit_inputs, _blocked_definition

from webagentbench import BrowserGymProtocol, BrowserGymProtocolStore, BrowserGymRunStore
from webagentbench.browser_worker import _WorkerStopped
from webagentbench.browsergym import _identity, _select_evidence
from webagentbench.browsergym_runtime import _BrowserGymCaseError
from webagentbench.cli import main
from webagentbench.model import json_text


class BrowserGymProtocolStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        self.dataset, self.plan, _ = _inputs()
        self.protocol = BrowserGymProtocol.from_dict(_blocked_definition())
        self.packages = _cutoff_trace().to_dict()["runtime"]["packages"]
        self.store = self.enterContext(BrowserGymProtocolStore(self.root, create=True))
        with patch(
            "webagentbench.browsergym_protocol_store._check_dependencies", return_value=self.packages
        ):
            self.assertTrue(
                self.store.initialize(self.protocol, "evaluation", self.dataset, self.plan)
            )

    def test_cli_creates_prepares_and_reads_the_catalog(self):
        manifest = self.root / "definition.json"
        manifest.write_text(json.dumps(self.protocol.to_dict()))
        separate = self.root / "development"
        with (
            patch(
                "webagentbench.browsergym_protocol_store._check_dependencies", return_value=self.packages
            ),
            redirect_stdout(StringIO()) as output,
        ):
            main(
                [
                    "benchmark",
                    "browsergym-protocol-init",
                    str(manifest),
                    "development",
                    str(_FIXTURE / "dataset.json"),
                    str(_FIXTURE / "plan.json"),
                    str(separate),
                ]
            )
        self.assertTrue(json.loads(output.getvalue())["created"])
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-protocol-prepare", str(separate), "--limit", "1"])
        self.assertEqual(json.loads(output.getvalue())["created"], 1)
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-protocol-status", str(separate)])
        self.assertEqual(json.loads(output.getvalue())["blocks"][0]["queued"], 12)

    def test_catalog_fixes_workloads_and_reopens_without_original_files_or_browser_packages(self):
        initial = self.store.status()
        self.assertEqual(initial["scheduled_cases"], 42)
        self.assertEqual([block["cases"] for block in initial["blocks"]], [12, 12, 12, 6])
        self.assertFalse((self.root / "blocks").exists())
        with patch(
            "webagentbench.browsergym_protocol_store._check_dependencies", return_value=self.packages
        ):
            self.assertFalse(
                self.store.initialize(self.protocol, "evaluation", self.dataset, self.plan)
            )
            with self.assertRaisesRegex(ValueError, "different phase or runtime"):
                self.store.initialize(self.protocol, "development", self.dataset, self.plan)
        with patch(
            "webagentbench.browsergym_store._check_dependencies",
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

    def test_preview_keeps_a_global_limit_without_creating_any_block(self):
        catalog = self.root / "protocol.sqlite"
        before = catalog.read_bytes()
        with BrowserGymProtocolStore(self.root, readonly=True) as reader:
            result = reader.preview(limit=13, retry_failed=True, retry_order="fewest-failures")
            self.assertEqual((result["eligible"], result["selected_jobs"]), (42, 13))
            self.assertEqual([len(block["selected"]) for block in result["blocks"]], [12, 1, 0, 0])
            self.assertTrue(all(not block["prepared"] for block in result["blocks"]))
        self.assertFalse((self.root / "blocks").exists())
        self.assertEqual(catalog.read_bytes(), before)
        self.store.prepare(limit=1)
        after = self.store.preview(limit=13, retry_failed=True, retry_order="fewest-failures")
        self.assertTrue(after["blocks"][0]["prepared"])
        self.assertEqual(after["blocks"][0]["selected"], result["blocks"][0]["selected"])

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

    def test_restores_a_portable_catalog_with_identical_claims_without_a_runtime(self):
        workload = self.store.workload()
        original = self.store.preview(limit=13)
        with (
            patch(
                "webagentbench.browsergym_protocol_store._check_dependencies",
                side_effect=AssertionError("a portable phase does not require browser packages"),
            ),
            BrowserGymProtocolStore(self.root.parent / "replacement", create=True) as restored,
        ):
            self.assertTrue(restored.initialize_from_workload(workload))
            self.assertFalse(restored.initialize_from_workload(workload))
            self.assertEqual(restored.workload().to_dict(), workload.to_dict())
            self.assertEqual(restored.preview(limit=13), original)
            different = type(workload).from_inputs(
                self.protocol, "development", self.dataset, self.plan, self.packages
            )
            with self.assertRaisesRegex(ValueError, "different phase or runtime"):
                restored.initialize_from_workload(different)
            self.assertEqual(restored.preview(limit=13), original)


class BrowserGymProtocolExecutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        self.protocol, _, self.reference = _audit_inputs(blocked=True)
        self.native = _cutoff_trace()
        self.obs = self.native.to_dict()["cases"][0]
        self.runtime = self.native.to_dict()["runtime"]
        self.chromium = self.runtime["chromium"]
        self.cases, self.launches = [], []
        self.enterContext(patch("webagentbench.browsergym_store._open_browsergym", self.browser))
        self.enterContext(
            patch(
                "webagentbench.browsergym_store._check_dependencies",
                return_value=self.runtime["packages"],
            )
        )
        with (
            BrowserGymProtocolStore(self.root, create=True) as store,
            patch(
                "webagentbench.browsergym_protocol_store._check_dependencies",
                return_value=self.runtime["packages"],
            ),
        ):
            store.initialize(self.protocol, "evaluation", self.native.dataset, self.native.plan)

    @contextmanager
    def browser(self, plan):
        self.launches.append(plan.id)
        yield self.chromium, lambda case, add_image: self._observe(case.case_id, add_image)

    def _observe(self, case_id, add_image):
        self.cases.append(case_id)
        digest = self.obs["reset"]["image_id"]
        add_image(digest, self.native.png(digest))
        return {"reset": self.obs["reset"], "steps": self.obs["steps"]}

    def test_limit_applies_across_block_boundaries_and_resumes_in_order(self):
        with BrowserGymProtocolStore(self.root) as first:
            preview = first.preview(limit=3)
            receipt = first.run(limit=3)
            self.assertEqual((receipt["claimed"], receipt["completed"]), (3, 3))
            self.assertEqual([row["completed"] for row in receipt["blocks"]], [2, 1])
            self.assertEqual(
                [row["prepared"] for row in first.status()["blocks"]], [True, True, False]
            )
            self.assertEqual(
                self.cases,
                [job["case_id"] for block in preview["blocks"] for job in block["selected"]],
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
        self.assertEqual(len(self.launches), 2)

    def test_phase_reopens_the_shared_browser_after_a_disconnect(self):
        initial = self.protocol.study("evaluation", block=0).schedule().cases[0].case_id
        observe = self._observe

        def disconnect(case_id, add_image):
            if case_id == initial:
                raise _BrowserGymCaseError("disconnected", "closed fixture browser")
            return observe(case_id, add_image)

        with BrowserGymProtocolStore(self.root) as store:
            with patch.object(self, "_observe", disconnect):
                first = store.run()
            self.assertEqual((first["completed"], first["failed"]), (4, 1))
            self.assertEqual(len(self.launches), 2)
            self.assertEqual([row["completed"] for row in store.status()["blocks"]], [0, 2, 2])
            retained = [store.export(index).id for index in (1, 2)]
            resolved = store.run(retry_failed=True)
            self.assertEqual((resolved["claimed"], resolved["completed"]), (2, 2))
            self.assertEqual(len(self.launches), 3)
            self.assertEqual(store.status()["blocks"][0]["pending"], 0)
            self.assertEqual([store.export(index).id for index in (1, 2)], retained)

    def test_cli_applies_the_selected_block_and_claim_budget(self):
        arguments = [
            "benchmark",
            "browsergym-protocol-work",
            str(self.root),
            "--limit",
            "1",
            "--block",
            "2",
        ]
        catalog = self.root / "protocol.sqlite"
        before = catalog.read_bytes()
        with redirect_stdout(StringIO()) as preview:
            main([*arguments, "--dry-run"])
        self.assertEqual(catalog.read_bytes(), before)
        self.assertFalse((self.root / "blocks").exists())
        expected = json.loads(preview.getvalue())["blocks"][0]["selected"][0]["case_id"]
        with redirect_stdout(StringIO()) as output:
            main(arguments)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["completed"], 1)
        self.assertEqual([row["block"] for row in receipt["blocks"]], [2])
        self.assertEqual(self.cases, [expected])

        with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit) as stopped:
            main(
                [
                    "benchmark",
                    "browsergym-protocol-work",
                    str(self.root),
                    "--limit",
                    "0",
                    "--run-timeout",
                    "0",
                ]
            )
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("run timeout must be an integer", errors.getvalue())

    def test_run_deadline_is_shared_across_blocks_and_leaves_pending_cases_retryable(self):
        blocks = self.protocol.studies("evaluation")
        last_first = blocks[0].schedule().cases[-1].case_id
        first_second = blocks[1].schedule().cases[0].case_id
        with patch("webagentbench.browsergym_coordinator.monotonic", return_value=10) as clock:

            @contextmanager
            def worker(path, workload, seconds, stop):
                def execute(position, case_id, add_image):
                    if case_id == first_second:
                        clock.return_value = 14
                        self.assertTrue(stop.is_set())
                        raise _WorkerStopped
                    observed = self._observe(case_id, add_image)
                    if case_id == last_first:
                        clock.return_value = 13
                    return observed

                yield SimpleNamespace(version=self.chromium, execute=execute)

            with (
                BrowserGymProtocolStore(self.root) as store,
                patch("webagentbench.browsergym_store._BrowserGymWorker", worker),
            ):
                timed = store.run(run_timeout=4)
                self.assertTrue(timed["run_deadline_reached"])
                self.assertEqual(
                    (timed["claimed"], timed["completed"], timed["discarded"], timed["failed"]),
                    (3, 2, 1, 0),
                )
                self.assertFalse(store.status()["blocks"][2]["prepared"])
        with BrowserGymProtocolStore(self.root) as store:
            self.assertEqual(store.run()["completed"], 4)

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

    def test_import_and_export_restore_a_partial_block_without_a_browser(self):
        second = self.reference[1]
        subset = replace(second.suite, cases=second.suite.cases[:1])
        partial = _select_evidence(second, subset)
        with BrowserGymProtocolStore(self.root) as store:
            with self.assertRaisesRegex(ValueError, "declared case order"):
                store.import_trace(0, partial)
            self.assertFalse(store.status()["blocks"][0]["prepared"])
            with self.assertRaisesRegex(ValueError, "has not been prepared"):
                store.export(0)
            self.assertEqual(store.import_trace(1, partial)["imported"], 1)
            with self.assertRaisesRegex(ValueError, "pending cases"):
                store.export(1)
            self.assertEqual(store.export(1, allow_partial=True).id, partial.id)
            merged = store.import_trace(1, second)
            self.assertEqual((merged["imported"], merged["already_recorded"]), (1, 1))
            self.assertEqual(store.export(1).id, second.id)
            self.assertEqual(store.import_trace(1, second)["already_recorded"], 2)

            third = self.reference[2]
            document = third.to_dict()
            report = _identity(
                third.dataset,
                third.plan,
                third.suite,
                {**document["runtime"], "chromium": "different-chromium"},
                document["cases"],
            )
            mismatch = replace(third, _report=json_text(report))
            with self.assertRaisesRegex(ValueError, "import requires Chromium test-core"):
                store.import_trace(2, mismatch)
            self.assertFalse(store.status()["blocks"][2]["prepared"])
        self.assertEqual(self.launches, [])

    def test_cli_import_and_export_work_offline_and_protect_the_workspace_files(self):
        incoming = self.root / "source.json"
        output = self.root / "export.json"
        catalog = self.root / "protocol.sqlite"
        self.reference[1].save(incoming)
        with redirect_stdout(StringIO()) as receipt:
            main(["benchmark", "browsergym-protocol-import", str(self.root), "1", str(incoming)])
        self.assertEqual(json.loads(receipt.getvalue())["imported"], 2)
        arguments = ["benchmark", "browsergym-protocol-export", str(self.root), "1"]
        with redirect_stdout(StringIO()) as receipt:
            main([*arguments, str(output)])
        self.assertEqual(json.loads(receipt.getvalue())["trace_id"], self.reference[1].id)
        self.assertEqual(output.read_bytes(), incoming.read_bytes())
        before = catalog.read_bytes()
        for destination in (catalog, self.root / "blocks" / "00.sqlite-wal"):
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as denied:
                main([*arguments, str(destination)])
            self.assertEqual(denied.exception.code, 2)
            self.assertIn("output must differ", error.getvalue())
        self.assertEqual(catalog.read_bytes(), before)
        self.assertEqual(self.launches, [])
