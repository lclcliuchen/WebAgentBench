import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_miniwob_comparison import _case, _run

from webagentbench import explain_miniwob_decision, verify_miniwob_steps, write_miniwob_steps
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


def _sample():
    fill, submit = {"type": "fill", "text": "other"}, {"type": "submit"}
    initial = {
        "labels": [],
        "checked": [],
        "value": "",
        "terminated": False,
        "reward": 0.0,
        "raw_reward": 0.0,
    }
    filled = dict(initial, value="other")
    text = (
        _case("enter", 42, task="enter-text")[0]
        | {"policy": {"type": "script", "actions": [fill, submit]}},
        (
            'Enter "requested" into the field.',
            initial,
            [
                {"action": fill, "after": filled},
                {"action": submit, "after": dict(filled, terminated=True, raw_reward=-1.0)},
            ],
            "terminated",
        ),
    )
    cutoff = _case("cutoff", 73, 0, reason="actions_exhausted")
    planned, _ = _run("progress", text, cutoff, _case("pending", 90))
    _, recorded = _run("progress", text, cutoff)
    return planned, recorded


class MiniWoBStepTableTests(unittest.TestCase):
    def test_action_rows_retain_one_linked_observation_chain_and_the_terminal_reward(self):
        suite, trace = _sample()
        with tempfile.TemporaryDirectory() as scratch:
            table = Path(scratch) / "steps.jsonl"
            receipt = write_miniwob_steps(suite, trace, table, allow_partial=True)
            self.assertEqual(verify_miniwob_steps(suite, trace, table, allow_partial=True), receipt)
            first, second = (json.loads(line) for line in table.read_bytes().splitlines())
            self.assertEqual(receipt["sha256"], sha256(table.read_bytes()).hexdigest())
        self.assertEqual(
            (
                receipt["planned_cases"],
                receipt["recorded_cases"],
                receipt["cases_without_actions"],
                receipt["rows"],
            ),
            (3, 2, 1, 2),
        )
        self.assertEqual(first["case_id"], "enter")
        self.assertEqual((first["step"], second["step"]), (0, 1))
        self.assertEqual(first["previous_observation_id"], fingerprint(first["initial"]))
        self.assertEqual(first["observation_id"], fingerprint(first["observation"]))
        self.assertEqual(second["previous_observation_id"], first["observation_id"])
        self.assertEqual(second["observation"]["raw_reward"], -1.0)
        self.assertIsNone(first["reason"])
        self.assertEqual(second["reason"], "terminated")
        self.assertNotIn("initial", second)
        self.assertNotIn("decision", second)

    def test_decision_rows_match_standalone_explanations_and_reject_modified_selections(self):
        suite, trace = _sample()
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch) / "decisions.jsonl"
            options = {"allow_partial": True, "include_decisions": True}
            receipt = write_miniwob_steps(suite, trace, output, **options)
            rows = [json.loads(line) for line in output.read_bytes().splitlines()]
            self.assertTrue(receipt["include_decisions"])
            self.assertEqual(verify_miniwob_steps(suite, trace, output, **options), receipt)
            for row in rows:
                explained = explain_miniwob_decision(
                    suite, trace, row["case_id"], row["step"], allow_partial=True
                )
                self.assertEqual(row["decision"], explained["selection"])
            rows[0]["decision"]["script_index"] = 1
            output.write_text("".join(json_text(row) + "\n" for row in rows))
            with self.assertRaisesRegex(ValueError, "differs from recomputed evidence"):
                verify_miniwob_steps(suite, trace, output, **options)

    def test_selected_pending_case_and_recorded_cutoff_have_distinct_receipts(self):
        suite, trace = _sample()
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "steps.jsonl"
            cutoff = write_miniwob_steps(suite, trace, path, case_id="cutoff", allow_partial=True)
            pending = write_miniwob_steps(suite, trace, path, case_id="pending", allow_partial=True)
            self.assertEqual(path.read_bytes(), b"")
            self.assertEqual(
                verify_miniwob_steps(suite, trace, path, case_id="pending", allow_partial=True),
                pending,
            )
            self.assertEqual(
                (cutoff["recorded_cases"], cutoff["cases_without_actions"], cutoff["rows"]),
                (1, 1, 0),
            )
            self.assertEqual(
                (pending["recorded_cases"], pending["cases_without_actions"], pending["rows"]),
                (0, 0, 0),
            )
            with self.assertRaisesRegex(ValueError, "no planned case 'absent'"):
                write_miniwob_steps(suite, trace, path, case_id="absent", allow_partial=True)

    def test_size_failure_preserves_the_existing_file_and_verification_rejects_extra_bytes(self):
        suite, trace = _sample()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            path = root / "steps.jsonl"
            write_miniwob_steps(suite, trace, path, allow_partial=True)
            original = path.read_bytes()
            with patch("webagentbench.miniwob_step_table._MAX_BYTES", 1):
                with self.assertRaisesRegex(ValueError, "byte budget"):
                    write_miniwob_steps(suite, trace, path, allow_partial=True)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(root.iterdir()), [path])
            path.write_bytes(original + b"\n")
            with self.assertRaisesRegex(ValueError, "unexpected trailing data"):
                verify_miniwob_steps(suite, trace, path, allow_partial=True)

    def test_cli_step_verification_binds_the_specific_case_filter(self):
        suite, trace = _sample()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            manifest, source, table = root / "suite.json", root / "trace.json", root / "steps.jsonl"
            manifest.write_text(json_text(suite.to_dict()), encoding="ascii")
            source.write_text(json_text(trace), encoding="ascii")
            args = [str(manifest), str(source), str(table), "--allow-partial"]
            selection = ["--case", "enter", "--decisions"]
            with redirect_stdout(StringIO()) as exported:
                main(["benchmark", "miniwob-steps", *args, *selection])
            with redirect_stdout(StringIO()) as verified:
                main(["benchmark", "miniwob-verify-steps", *args, *selection])
            self.assertEqual(json.loads(exported.getvalue()), json.loads(verified.getvalue()))
            first = json.loads(table.read_bytes().splitlines()[0])
            self.assertEqual(first["selected_case_id"], "enter")
            self.assertEqual(first["decision"]["script_index"], 0)
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as exited:
                main(["benchmark", "miniwob-verify-steps", *args, "--decisions"])
            self.assertEqual(exited.exception.code, 2)
            self.assertIn("differs from recomputed evidence", error.getvalue())
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as missing:
                main(["benchmark", "miniwob-verify-steps", *args, "--case", "enter"])
            self.assertEqual(missing.exception.code, 2)
