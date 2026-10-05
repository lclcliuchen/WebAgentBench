import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_miniwob_comparison import _case, _run

from webagentbench import verify_miniwob_cases, write_miniwob_cases
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


class MiniWoBCaseTableTests(unittest.TestCase):
    def test_partial_table_preserves_every_planned_case_and_reward_kind(self):
        positive = _case("01-partial-credit", 42, 0.25)
        negative = _case("02-wrong-control", 73, -1.0)
        cutoff = _case("03-cutoff", 82, 0.0, reason="actions_exhausted")
        pending = _case("04-pending", 103)
        planned, _ = _run("checkpoint", positive, negative, cutoff, pending)
        subset, trace = _run("checkpoint", positive, negative, cutoff)
        with tempfile.TemporaryDirectory() as scratch:
            table = Path(scratch) / "cases.jsonl"
            receipt = write_miniwob_cases(planned, trace, table, allow_partial=True)
            data = table.read_bytes()
            rows = [json.loads(line) for line in data.splitlines()]
            self.assertEqual(
                verify_miniwob_cases(planned, trace, table, allow_partial=True), receipt
            )
        self.assertEqual(receipt["sha256"], sha256(data).hexdigest())
        self.assertEqual((receipt["rows"], receipt["recorded"], receipt["pending"]), (4, 3, 1))
        self.assertEqual(receipt["planned_suite_id"], planned.id)
        self.assertEqual(receipt["recorded_suite_id"], subset.id)
        self.assertEqual(
            [row["status"] for row in rows],
            ["terminal_positive", "terminal_negative", "truncated", "pending"],
        )
        self.assertEqual([row["raw_reward"] for row in rows], [0.25, -1.0, 0.0, None])
        self.assertEqual([row["reward"] for row in rows], [1.0, 0.0, 0.0, None])
        self.assertEqual([row["completed_actions"] for row in rows], [1, 1, 0, None])
        self.assertEqual(rows[2]["reason"], "actions_exhausted")
        self.assertIsNone(rows[3]["reset_id"])
        self.assertEqual(rows[1]["case_contract_id"], fingerprint(planned.cases[1].to_dict()))

    def test_table_verification_detects_edits_and_rejects_a_different_suite(self):
        first, second = _case("first", 1), _case("second", 2, -1.0)
        suite, trace = _run("intact", first, second)
        incompatible, _ = _run("intact", first, _case("second", 3, -1.0))
        with tempfile.TemporaryDirectory() as scratch:
            table = Path(scratch) / "cases.jsonl"
            receipt = write_miniwob_cases(suite, trace, table)
            original = table.read_bytes()
            self.assertEqual(verify_miniwob_cases(suite, trace, table), receipt)
            with self.assertRaisesRegex(ValueError, "case identity"):
                write_miniwob_cases(incompatible, trace, table)
            self.assertEqual(table.read_bytes(), original)
            first, second = (json.loads(line) for line in original.splitlines())
            second["raw_reward"] = 1.0
            table.write_text(json_text(first) + "\n" + json_text(second) + "\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "differs from recomputed evidence"):
                verify_miniwob_cases(suite, trace, table)

    def test_cli_verifies_partial_rows_and_preserves_trace_when_paths_alias(self):
        recorded, missing = _case("recorded", 42, -1.0), _case("pending", 73)
        planned, _ = _run("checkpoint", recorded, missing)
        _, trace = _run("checkpoint", recorded)
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            suite, source, table = root / "suite.json", root / "trace.json", root / "cases.jsonl"
            suite.write_text(json_text(planned.to_dict()), encoding="ascii")
            source.write_text(json_text(trace), encoding="ascii")
            args = [str(suite), str(source), str(table), "--allow-partial"]
            with redirect_stdout(StringIO()) as exported:
                main(["benchmark", "miniwob-cases", *args])
            with redirect_stdout(StringIO()) as verified:
                main(["benchmark", "miniwob-verify-cases", *args])
            self.assertEqual(json.loads(exported.getvalue()), json.loads(verified.getvalue()))
            self.assertEqual(json.loads(exported.getvalue())["pending"], 1)
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as exited:
                main(
                    [
                        "benchmark",
                        "miniwob-cases",
                        str(suite),
                        str(source),
                        str(source),
                        "--allow-partial",
                    ]
                )
            self.assertEqual(exited.exception.code, 2)
            self.assertIn("output must differ from its inputs", error.getvalue())
            self.assertEqual(source.read_text(encoding="ascii"), json_text(trace))
