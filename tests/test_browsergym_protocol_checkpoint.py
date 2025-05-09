import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from test_browsergym_protocol import _audit_inputs

from agentlab import (
    BrowserGymProtocolCheckpoint,
    BrowserGymProtocolStore,
    BrowserGymProtocolWorkload,
    write_browsergym_protocol_checkpoint,
)
from agentlab.browsergym import _select_evidence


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
