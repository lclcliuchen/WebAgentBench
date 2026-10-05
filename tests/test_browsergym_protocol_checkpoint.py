import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path

from test_browsergym_protocol import _audit_inputs

from webagentbench import (
    BrowserGymProtocolCheckpoint,
    BrowserGymProtocolStore,
    BrowserGymProtocolWorkload,
    merge_browsergym_protocol_checkpoints,
    write_browsergym_protocol_checkpoint,
)
from webagentbench.browsergym import (
    _case_evidence,
    _identity,
    _Images,
    _select_evidence,
    _verify_trace,
)
from webagentbench.cli import main


class BrowserGymProtocolCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "phase.jsonl"
        self.protocol, _, self.evaluation = _audit_inputs(blocked=True)
        reference = self.evaluation[0]
        self.workload = BrowserGymProtocolWorkload.from_inputs(
            self.protocol,
            "evaluation",
            reference.dataset,
            reference.plan,
            reference.to_dict()["runtime"]["packages"],
        )

    def test_round_trip_verifies_sparse_progress_and_preserves_canonical_bytes(self):
        first = self.evaluation[0]
        partial = _select_evidence(first, replace(first.suite, cases=first.suite.cases[:1]))
        blocks = [(0, partial), (2, self.evaluation[2])]
        receipt = write_browsergym_protocol_checkpoint(self.workload, iter(blocks), self.path)
        self.assertEqual(receipt["recorded_cases"], 3)
        self.assertEqual(receipt["planned_cases"], 6)
        self.assertFalse(receipt["complete"])
        self.assertEqual([row["recorded_cases"] for row in receipt["blocks"]], [1, 0, 2])
        reopened = BrowserGymProtocolCheckpoint.load(self.path)
        self.assertEqual(reopened.workload.to_dict(), self.workload.to_dict())
        self.assertEqual(reopened.report(), receipt)
        second = self.root / "second.jsonl"
        write_browsergym_protocol_checkpoint(self.workload, iter(blocks), second)
        self.assertEqual(self.path.read_bytes(), second.read_bytes())

    def test_writer_rejects_wrong_blocks_without_replacing_prior_progress(self):
        full = write_browsergym_protocol_checkpoint(
            self.workload, enumerate(self.evaluation), self.path
        )
        self.assertTrue(full["complete"])
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "case order or contract"):
            write_browsergym_protocol_checkpoint(
                self.workload, [(0, self.evaluation[1])], self.path
            )
        with self.assertRaisesRegex(ValueError, "distinct and in schedule order"):
            write_browsergym_protocol_checkpoint(
                self.workload, [(1, self.evaluation[1]), (0, self.evaluation[0])], self.path
            )
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(sorted(self.root.iterdir()), [self.path])

    def test_verification_rejects_changed_stage_inventory_and_incomplete_streams(self):
        write_browsergym_protocol_checkpoint(self.workload, enumerate(self.evaluation), self.path)
        original = self.path.read_bytes()
        *records, footer = original.splitlines(keepends=True)
        updated = json.loads(footer)
        updated["checkpoint"]["recorded_cases"] = 5
        cases = (
            (b"".join(records) + json.dumps(updated).encode() + b"\n", "inventory differs"),
            (b"".join(records), "missing, oversized, or incomplete"),
            (original + b"{}\n", "inventory differs"),
        )
        for malformed, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.path.write_bytes(malformed)
                BrowserGymProtocolCheckpoint.load(self.path)

    def test_reopening_a_verified_checkpoint_rejects_a_replaced_block(self):
        write_browsergym_protocol_checkpoint(self.workload, enumerate(self.evaluation), self.path)
        checkpoint = BrowserGymProtocolCheckpoint.load(self.path)
        first = self.evaluation[0]
        altered = _select_evidence(first, replace(first.suite, cases=first.suite.cases[-1:]))
        write_browsergym_protocol_checkpoint(self.workload, [(0, altered)], self.path)
        saved = []
        with self.assertRaisesRegex(ValueError, "block changed after verification"):
            checkpoint._consume(self.path, lambda *args: saved.append(args))
        self.assertEqual(saved, [])

    def test_workspace_checkpoint_reads_the_catalog_and_existing_traces_only(self):
        source = self.root / "source"
        with BrowserGymProtocolStore(source, create=True) as store:
            store.initialize_from_workload(self.workload)
            store.prepare(limit=1)
            store.import_trace(2, self.evaluation[2])
        catalog = source / "protocol.sqlite"
        block = source / "blocks" / "02.sqlite"
        before = {path: path.read_bytes() for path in (catalog, block)}
        with BrowserGymProtocolStore(source, readonly=True) as store:
            for protected in (catalog, block, catalog.with_name("protocol.sqlite-wal")):
                with (
                    self.subTest(path=protected.name),
                    self.assertRaisesRegex(ValueError, "output must differ from its inputs"),
                ):
                    store.checkpoint(protected)
            report = store.checkpoint(self.path)
        self.assertEqual([row["recorded_cases"] for row in report["blocks"]], [0, 0, 2])
        self.assertEqual(BrowserGymProtocolCheckpoint.load(self.path).report(), report)
        self.assertFalse((source / "blocks" / "01.sqlite").exists())
        self.assertTrue(all(path.read_bytes() == data for path, data in before.items()))

    def test_restore_keeps_sparse_committed_results_and_is_safe_to_repeat(self):
        first = self.evaluation[0]
        partial = _select_evidence(first, replace(first.suite, cases=first.suite.cases[:1]))
        input_report = write_browsergym_protocol_checkpoint(
            self.workload, [(0, partial), (2, self.evaluation[2])], self.path
        )
        output = self.root / "restored.jsonl"
        root = self.root / "replacement"
        with BrowserGymProtocolStore(root, create=True) as store:
            receipt = store.restore_checkpoint(self.path)
            self.assertTrue(receipt["created"])
            self.assertEqual(receipt["checkpoint_id"], input_report["checkpoint_id"])
            self.assertEqual((receipt["imported"], receipt["already_recorded"]), (3, 0))
            self.assertFalse((root / "blocks" / "01.sqlite").exists())
            self.assertEqual(store.preview()["eligible"], 3)
            self.assertEqual(store.export(0, allow_partial=True).id, partial.id)
            self.assertEqual(store.export(2).id, self.evaluation[2].id)
            repeated = store.restore_checkpoint(self.path)
            self.assertEqual((repeated["created"], repeated["imported"]), (False, 0))
            self.assertEqual(repeated["already_recorded"], 3)
            self.assertEqual(store.checkpoint(output), input_report)
        self.assertEqual(output.read_bytes(), self.path.read_bytes())

    def test_restore_verifies_the_entire_stream_before_adopting_any_block(self):
        write_browsergym_protocol_checkpoint(self.workload, enumerate(self.evaluation), self.path)
        self.path.write_bytes(self.path.read_bytes() + b"{}\n")
        root = self.root / "replacement"
        with BrowserGymProtocolStore(root, create=True) as store:
            store.initialize_from_workload(self.workload)
            initial = store.status()
            with self.assertRaisesRegex(ValueError, "inventory differs"):
                store.restore_checkpoint(self.path)
            self.assertEqual(store.status(), initial)
        self.assertFalse((root / "blocks").exists())

    def test_cli_verifies_restores_and_republishes_checkpoint_evidence(self):
        expected = write_browsergym_protocol_checkpoint(
            self.workload, enumerate(self.evaluation), self.path
        )
        source = self.root / "workspace"
        checked = ["benchmark", "browsergym-protocol-verify-checkpoint", str(self.path)]
        restored = ["benchmark", "browsergym-protocol-restore", str(self.path), str(source)]
        with redirect_stdout(StringIO()) as verified:
            main(checked)
        self.assertEqual(json.loads(verified.getvalue()), expected)
        with redirect_stdout(StringIO()) as receipt:
            main(restored)
        self.assertEqual(json.loads(receipt.getvalue())["imported"], 6)
        again = self.root / "republished.jsonl"
        with redirect_stdout(StringIO()) as report:
            main(["benchmark", "browsergym-protocol-checkpoint", str(source), str(again)])
        self.assertEqual(json.loads(report.getvalue()), expected)
        self.assertEqual(again.read_bytes(), self.path.read_bytes())
        broken = self.root / "broken.jsonl"
        broken.write_bytes(self.path.read_bytes() + b"{}\n")
        untouched = self.root / "untouched"
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as rejected:
            main(["benchmark", "browsergym-protocol-restore", str(broken), str(untouched)])
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("inventory differs", stderr.getvalue())
        self.assertFalse(untouched.exists())

    def test_merge_joins_result_fragments_and_keeps_bytes_independent_of_input_order(self):
        first = self.evaluation[0]
        before = _select_evidence(first, replace(first.suite, cases=first.suite.cases[:1]))
        after = _select_evidence(first, replace(first.suite, cases=first.suite.cases[1:]))
        second = self.root / "second.jsonl"
        expected = self.root / "expected.jsonl"
        output = self.root / "merged.jsonl"
        reverse = self.root / "reverse.jsonl"
        write_browsergym_protocol_checkpoint(self.workload, [(0, before)], self.path)
        write_browsergym_protocol_checkpoint(
            self.workload, [(0, after), (2, self.evaluation[2])], second
        )
        receipt = write_browsergym_protocol_checkpoint(
            self.workload, [(0, first), (2, self.evaluation[2])], expected
        )
        self.assertEqual(
            merge_browsergym_protocol_checkpoints((self.path, second), output), receipt
        )
        self.assertEqual(
            merge_browsergym_protocol_checkpoints((second, self.path), reverse), receipt
        )
        self.assertEqual(output.read_bytes(), expected.read_bytes())
        self.assertEqual(output.read_bytes(), reverse.read_bytes())

    def test_conflicting_merged_case_preserves_the_prior_destination(self):
        trace = self.evaluation[0]
        original = trace.to_dict()
        case = trace.suite.cases[0]
        first, *unchanged = original["cases"]
        reset = {**first["reset"], "values": {**first["reset"]["values"], "requested": 8}}
        changed = _case_evidence(case, {"reset": reset, "steps": first["steps"]})
        images = _Images()
        for digest, data in trace._images:
            images.add(digest, data)
        report = _identity(
            trace.dataset, trace.plan, trace.suite, original["runtime"], [changed, *unchanged]
        )
        conflicting = _verify_trace(trace.dataset, trace.plan, trace.suite, report, images)
        second = self.root / "second.jsonl"
        destination = self.root / "previous.jsonl"
        write_browsergym_protocol_checkpoint(self.workload, [(0, trace)], self.path)
        write_browsergym_protocol_checkpoint(self.workload, [(0, conflicting)], second)
        write_browsergym_protocol_checkpoint(self.workload, [(2, self.evaluation[2])], destination)
        previous = destination.read_bytes()
        with self.assertRaisesRegex(ValueError, "imported evidence conflicts for case"):
            merge_browsergym_protocol_checkpoints((self.path, second), destination)
        self.assertEqual(destination.read_bytes(), previous)
        with self.assertRaisesRegex(ValueError, "output must differ"):
            merge_browsergym_protocol_checkpoints((self.path, second), self.path)

    def test_cli_merge_reports_the_canonical_checkpoint_identity(self):
        second = self.root / "second.jsonl"
        destination = self.root / "merged.jsonl"
        write_browsergym_protocol_checkpoint(self.workload, [(0, self.evaluation[0])], self.path)
        write_browsergym_protocol_checkpoint(self.workload, [(2, self.evaluation[2])], second)
        with redirect_stdout(StringIO()) as receipt:
            main(
                [
                    "benchmark",
                    "browsergym-protocol-merge-checkpoints",
                    str(destination),
                    str(self.path),
                    str(second),
                ]
            )
        report = json.loads(receipt.getvalue())
        self.assertEqual(report["recorded_cases"], 4)
        self.assertEqual(BrowserGymProtocolCheckpoint.load(destination).report(), report)
