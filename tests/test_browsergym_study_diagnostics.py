import unittest

from test_browsergym_study import _archive

from agentlab import (
    diagnose_browsergym_study,
    diagnose_browsergym_traces,
    extract_browsergym_study_arm,
    verify_browsergym_study_diagnostics,
)
from agentlab.model import fingerprint


class BrowserGymStudyDiagnosticsTests(unittest.TestCase):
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
