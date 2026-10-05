import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_browsergym_model_comparison import _model_run_fixture, _suite_cases

from webagentbench import verify_browsergym_model_calls, write_browsergym_model_calls
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


class BrowserGymModelCallTableTests(unittest.TestCase):
    def setUp(self):
        self.table = Path(self.enterContext(tempfile.TemporaryDirectory())) / "calls.jsonl"

    def test_joins_usage_and_native_transitions_to_the_verified_call_sequence(self):
        run = _model_run_fixture("baseline", *_suite_cases("baseline"))
        receipt = write_browsergym_model_calls(run, self.table)
        raw = self.table.read_bytes()
        header, *rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(header["model_run_id"], run.id)
        self.assertTrue(header["usage_captured"])
        self.assertEqual(receipt["rows"], len(run.calls))
        self.assertEqual(receipt["sha256"], sha256(raw).hexdigest())
        self.assertEqual(receipt, verify_browsergym_model_calls(run, self.table))
        traces = {case["id"]: case for case in run.trace.to_dict()["cases"]}
        for index, (row, call) in enumerate(zip(rows, run.calls, strict=True)):
            self.assertEqual(row["call_index"], index)
            self.assertEqual(row["request_id"], call.request.id)
            self.assertEqual(row["response_id"], fingerprint(call.to_dict()["response"]))
            self.assertIsNone(row["input_image_id"])
            if call.action_id is None:
                self.assertEqual(row["case_id"], "shipment-123")
                self.assertIsNone(row["transition"])
                self.assertIsNone(row["usage"])
            else:
                transition = traces[row["case_id"]]["steps"][row["step"]]
                self.assertEqual(row["transition"]["reward"], transition["reward"])
                self.assertEqual(row["transition"]["terminated"], transition["terminated"])
                observed = {name: value for name, _, value in call.request.observations}
                self.assertEqual(row["observation_id"], observed["browsergym.observation_id"])
                self.assertEqual(row["usage"]["prompt_tokens"], 10)
                self.assertEqual(row["usage"]["cached_prompt_tokens"], 2)

    def test_a_selected_case_without_a_call_keeps_the_archive_binding(self):
        run = _model_run_fixture("baseline", *_suite_cases("baseline"), max_calls=1)
        case_id = run.source_suite.cases[-1].case_id
        receipt = write_browsergym_model_calls(
            replace(run, usage=None), self.table, case_id=case_id
        )
        header = json.loads(self.table.read_bytes())
        self.assertEqual((receipt["rows"], receipt["planned_cases"]), (0, 1))
        self.assertEqual(header["cases_without_calls"], [case_id])
        self.assertEqual(header["case_stops"], {case_id: "total_call_budget"})
        self.assertFalse(header["usage_captured"])
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_model_calls(run, self.table, case_id=case_id)
        self.assertEqual(
            receipt,
            verify_browsergym_model_calls(replace(run, usage=None), self.table, case_id=case_id),
        )

    def test_tampered_rows_and_reconstructed_decisions_fail_verification(self):
        run = _model_run_fixture("baseline", *_suite_cases("baseline"))
        write_browsergym_model_calls(run, self.table)
        rows = [json.loads(line) for line in self.table.read_bytes().splitlines()]
        rows[1]["request_id"] = rows[2]["request_id"]
        tampered = "".join(json_text(row) + "\n" for row in rows).encode("ascii")
        self.table.write_bytes(tampered)
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_model_calls(run, self.table)
        forged = replace(
            run, calls=(replace(run.calls[0], action_id="select-east"), *run.calls[1:])
        )
        with self.assertRaisesRegex(ValueError, "differs from the executed action"):
            write_browsergym_model_calls(forged, self.table)
        with self.assertRaisesRegex(ValueError, "no planned case"):
            write_browsergym_model_calls(run, self.table, case_id="unknown")
        self.assertEqual(self.table.read_bytes(), tampered)

    def test_cli_verifies_a_selected_case_and_guards_the_original_archive(self):
        run = _model_run_fixture("baseline", *_suite_cases("baseline"))
        archive = self.table.with_name("model.json")
        run.save(archive)
        before = archive.read_bytes()
        export = ["benchmark", "browsergym-model-export-calls", str(archive)]
        verify = ["benchmark", "browsergym-model-verify-calls", str(archive), str(self.table)]
        scope = ["--case", "shipment-123"]
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main([*export, str(self.table), *scope]), 0)
            self.assertEqual(main([*verify, *scope]), 0)
        first, second = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(first, second)
        self.assertEqual((first["rows"], first["rows_with_usage"]), (1, 0))
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            main([*export, str(archive)])
        self.assertIn("output must differ", error.getvalue())
        self.assertEqual(archive.read_bytes(), before)
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            main(verify)
        self.assertIn("differs from recomputed", error.getvalue())
