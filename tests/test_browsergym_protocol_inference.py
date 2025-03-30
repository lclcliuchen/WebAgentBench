import unittest

from test_browsergym_protocol import _audit_inputs

from agentlab import (
    analyze_browsergym_protocol_phase,
    analyze_browsergym_study,
    verify_browsergym_protocol_inference,
)
from agentlab.model import fingerprint


class BrowserGymProtocolInferenceTests(unittest.TestCase):
    def test_evaluation_across_blocks_excludes_semantic_development_reuse_when_requested(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        all_cases = analyze_browsergym_protocol_phase(
            protocol, "evaluation", evaluation, development=development, details=True
        )
        novel = analyze_browsergym_protocol_phase(
            protocol,
            "evaluation",
            evaluation,
            development=development,
            novel_only=True,
            details=True,
        )
        self.assertEqual(all_cases["coverage"]["matched_cases"], 3)
        self.assertEqual(novel["coverage"]["matched_cases"], 2)
        self.assertEqual(novel["coverage"]["matched_seeds"], 2)
        self.assertEqual(novel["coverage"]["cases_with_development_match"], 1)
        self.assertEqual(novel["coverage"]["exclusion_reasons"], {"development_reset_reused": 1})
        first, second, third = novel["cases"]
        self.assertEqual([row["block"] for row in novel["cases"]], [0, 1, 2])
        self.assertEqual(first["development_matches"], {"fixed": [3], "unchanged": [3]})
        self.assertEqual(first["exclusion"], "development_reset_reused")
        self.assertEqual(second["development_matches"], {})
        self.assertIsNone(third["exclusion"])
        self.assertEqual(
            verify_browsergym_protocol_inference(
                protocol, evaluation, novel, development=development
            )["analysis_id"],
            novel["analysis_id"],
        )

    def test_single_study_equivalence_and_unassessed_novelty(self):
        protocol, _, evaluation = _audit_inputs()
        single = analyze_browsergym_study(protocol.study("evaluation"), evaluation)
        phase = analyze_browsergym_protocol_phase(protocol, "evaluation", evaluation)
        self.assertEqual(phase["comparisons"], single["comparisons"])
        self.assertIsNone(phase["development"])
        self.assertIsNone(phase["coverage"]["cases_with_development_match"])
        with self.assertRaisesRegex(ValueError, "require evaluation and development archives"):
            analyze_browsergym_protocol_phase(protocol, "evaluation", evaluation, novel_only=True)

    def test_rejects_missing_block_and_recomputed_checksum_on_altered_evidence(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        with self.assertRaisesRegex(ValueError, "requires all 3 evaluation block archives"):
            analyze_browsergym_protocol_phase(protocol, "evaluation", evaluation[:2])
        result = analyze_browsergym_protocol_phase(
            protocol, "evaluation", evaluation, development=development
        )
        result["coverage"]["matched_cases"] += 1
        result["analysis_id"] = fingerprint(
            {key: value for key, value in result.items() if key != "analysis_id"}
        )
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_protocol_inference(
                protocol, evaluation, result, development=development
            )
