import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from test_browsergym_study import _archive

from webagentbench import verify_browsergym_study_cases, write_browsergym_study_cases
from webagentbench.cli import main


class BrowserGymCaseTableTests(unittest.TestCase):
    def test_case_rows_bind_the_scheduled_evidence_and_detect_reordered_output(self):
        study, trace = _archive()
        with tempfile.TemporaryDirectory() as directory:
            table = Path(directory) / "evaluation.jsonl"
            receipt = write_browsergym_study_cases(study, trace, table)
            self.assertEqual(receipt["rows"], 2)
            lines = table.read_text().splitlines()
            baseline, candidate = (json.loads(line) for line in lines)
            self.assertTrue(baseline["baseline"])
            self.assertFalse(candidate["baseline"])
            self.assertTrue(baseline["common_cohort"] and candidate["common_cohort"])
            self.assertEqual(baseline["outcome"]["end"], "time_limit")
            self.assertEqual(candidate["outcome"]["end"], "script_exhausted")
            self.assertEqual(
                {baseline["scheduled_case_id"], candidate["scheduled_case_id"]},
                {case.case_id for case in trace.suite.cases},
            )
            self.assertEqual(verify_browsergym_study_cases(study, trace, table), receipt)
            table.write_text("\n".join(reversed(lines)) + "\n")
            with self.assertRaisesRegex(ValueError, "differs from recomputed"):
                verify_browsergym_study_cases(study, trace, table)
            _, partial = _archive(recorded=(1,))
            with self.assertRaisesRegex(ValueError, "complete study schedule"):
                write_browsergym_study_cases(study, partial, table)

    def test_cli_rejects_overwriting_evidence_and_verifies_written_table(self):
        study, trace = _archive()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            definition, archive, table = (
                root / "study.json",
                root / "trace.json",
                root / "cases.jsonl",
            )
            definition.write_text(json.dumps(study.to_dict()), encoding="utf-8")
            trace.save(archive)

            def cli(command, destination):
                with redirect_stdout(StringIO()) as received:
                    main(["benchmark", command, str(definition), str(archive), str(destination)])
                return json.loads(received.getvalue())

            with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit):
                cli("browsergym-study-export-cases", archive)
            self.assertIn("output must differ from its inputs", errors.getvalue())
            exported = cli("browsergym-study-export-cases", table)
            self.assertEqual(cli("browsergym-study-verify-cases", table), exported)
