import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from test_browsergym_study import _archive

from webagentbench import (
    diagnose_browsergym_study,
    diagnose_browsergym_traces,
    extract_browsergym_study_arm,
    verify_browsergym_study_diagnostics,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint


class BrowserGymStudyDiagnosticsTests(unittest.TestCase):
    def test_cli_recomputes_a_partial_pair_with_explicit_arm_selection(self):
        study, partial = _archive(recorded=(1,))
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest, evidence, report = [
            directory / name for name in ("study.json", "run.json", "diagnosis.json")
        ]
        manifest.write_text(json.dumps(study.to_dict()))
        partial.save(evidence)
        input_paths = [str(manifest), str(evidence)]
        with redirect_stdout(StringIO()) as output:
            main(
                [
                    "benchmark",
                    "browsergym-study-diagnose",
                    *input_paths,
                    "control",
                    "--baseline",
                    "pause",
                    "--allow-partial",
                ]
            )
        report.write_text(output.getvalue())
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-study-verify-diagnostics", *input_paths, str(report)])
        verified = json.loads(output.getvalue())
        self.assertEqual(verified["progress"]["baseline_only"], ["stock-cutoff"])
        self.assertEqual(
            verified["diagnostics_id"], json.loads(report.read_text())["diagnostics_id"]
        )

    def test_study_diagnosis_matches_the_individually_extracted_paired_traces(self):
        study, source = _archive()
        report = diagnose_browsergym_study(study, source, "pause", case_id="stock-cutoff")
        left = extract_browsergym_study_arm(study, source, "control")
        right = extract_browsergym_study_arm(study, source, "pause")
        separately = diagnose_browsergym_traces(left, right, case_id="stock-cutoff")
        self.assertEqual(report["paired_diagnostics"], separately)
        self.assertEqual(report["progress"]["both_recorded"], ["stock-cutoff"])
        verified = verify_browsergym_study_diagnostics(study, source, report)
        self.assertEqual(verified["diagnostics_id"], report["diagnostics_id"])
        self.assertEqual(verified["schedule_trace_id"], source.id)

        reverse = diagnose_browsergym_study(study, source, "control", baseline_arm="pause")
        self.assertEqual(reverse["paired_diagnostics"]["baseline_trace_id"], right.id)
        self.assertEqual(reverse["paired_diagnostics"]["candidate_trace_id"], left.id)

    def test_partial_diagnosis_retains_a_selected_case_before_its_pair_is_ready(self):
        study, source = _archive(recorded=(1,))
        with self.assertRaisesRegex(ValueError, "complete study schedule"):
            diagnose_browsergym_study(study, source, "pause")
        report = diagnose_browsergym_study(
            study, source, "pause", case_id="stock-cutoff", allow_partial=True
        )
        self.assertIsNone(report["paired_diagnostics"])
        self.assertEqual(report["progress"]["candidate_only"], ["stock-cutoff"])
        self.assertEqual(report["progress"]["baseline_only"], [])
        self.assertEqual(report["progress"]["neither_recorded"], [])
        self.assertEqual(
            verify_browsergym_study_diagnostics(study, source, report)["progress"],
            report["progress"],
        )
        with self.assertRaisesRegex(ValueError, "no planned case"):
            diagnose_browsergym_study(study, source, "pause", case_id="absent", allow_partial=True)
        report["progress"]["candidate_only"] = []
        report["diagnostics_id"] = fingerprint(
            {key: val for key, val in report.items() if key != "diagnostics_id"}
        )
        with self.assertRaisesRegex(ValueError, "differ from recomputed"):
            verify_browsergym_study_diagnostics(study, source, report)
