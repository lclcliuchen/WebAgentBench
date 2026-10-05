import json
import tempfile
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from io import StringIO
from itertools import product
from pathlib import Path

from test_browsergym_study import _archive

from webagentbench import (
    BrowserGymStudy,
    analyze_browsergym_study,
    verify_browsergym_study_inference,
)
from webagentbench.browsergym import _case_evidence, _identity, _Images, _verify_trace
from webagentbench.browsergym_inference import _sign_flip_p
from webagentbench.browsergym_study import _scheduled_id
from webagentbench.cli import main


class BrowserGymInferenceTests(unittest.TestCase):
    def test_exact_sign_flip_handles_a_full_phase_of_unequal_seed_effects(self):
        effects = tuple(Fraction(index, index + 2) for index in range(1, 33))
        self.assertEqual(_sign_flip_p(effects), Fraction(1, 1 << 31))

    def test_cli_exports_and_verifies_inference_with_local_artifacts(self):
        study, trace = _archive()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            definition = root / "study.json"
            definition.write_text(json.dumps(study.to_dict()), encoding="utf-8")
            archive = root / "trace.json"
            trace.save(archive)
            with redirect_stdout(StringIO()) as received:
                main(
                    [
                        "benchmark",
                        "browsergym-study-infer",
                        str(definition),
                        str(archive),
                        "--details",
                    ]
                )
            report = root / "inference.json"
            report.write_text(received.getvalue(), encoding="utf-8")
            with redirect_stdout(StringIO()) as verified:
                main(
                    [
                        "benchmark",
                        "browsergym-study-verify-inference",
                        str(definition),
                        str(archive),
                        str(report),
                    ]
                )
            self.assertEqual(json.loads(verified.getvalue())["study_id"], study.id)

    def test_exact_sign_flip_matches_direct_enumeration_with_unequal_seed_effects(self):
        for values in ((), (0, 0), (1, 0, 1), (1, Fraction(1, 2), Fraction(-1, 2))):
            with self.subTest(values=values):
                randomization = [
                    sum(sign * value for sign, value in zip(signs, values, strict=True))
                    for signs in product((-1, 1), repeat=len(values))
                ]
                probability = (
                    Fraction(
                        sum(abs(sample) >= abs(sum(values)) for sample in randomization),
                        len(randomization),
                    )
                    if values
                    else None
                )
                self.assertEqual(_sign_flip_p(values), probability)

    def test_inference_binds_the_full_study_and_recomputes_report(self):
        study, trace = _archive()
        report = analyze_browsergym_study(study, trace, confidence=0.9, details=True)
        self.assertEqual(report["coverage"]["matched_cases"], 1)
        self.assertEqual(report["comparisons"]["pause"]["paired_probability_exact"], [1, 1])
        self.assertEqual(report["comparisons"]["pause"]["holm_adjusted_p"], 1.0)
        self.assertFalse(report["comparisons"]["pause"]["reject_at_family_level"])
        self.assertEqual(
            verify_browsergym_study_inference(study, trace, report)["analysis_id"],
            report["analysis_id"],
        )
        report["comparisons"]["pause"]["seed_effects"][0]["delta_exact"] = [1, 1]
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_study_inference(study, trace, report)
        _, partial = _archive(recorded=(1,))
        with self.assertRaisesRegex(ValueError, "complete study schedule"):
            analyze_browsergym_study(study, partial)

    def test_single_arm_reset_difference_excludes_the_case_for_all_candidates(self):
        original, trace = _archive()
        spec = original.to_dict()
        spec["variants"]["different-reset"] = {}
        study = BrowserGymStudy.from_dict(spec)
        suite = study.schedule()
        records, raw = [], trace.to_dict()
        baseline = raw["cases"][0]
        images = _Images()
        digest = baseline["reset"]["image_id"]
        images.add(digest, trace.png(digest))
        drifting = _scheduled_id(study.id, "different-reset", study.cohort.cases[0].case_id)
        for case in suite.cases:
            reset = baseline["reset"]
            if case.case_id == drifting:
                reset = {**reset, "values": {**reset["values"], "requested": 2}}
            records.append(
                _case_evidence(
                    case, {"reset": reset, "steps": baseline["steps"] if case.script else []}
                )
            )
        report = _identity(trace.dataset, trace.plan, suite, raw["runtime"], records)
        verified = _verify_trace(trace.dataset, trace.plan, suite, report, images)
        inference = analyze_browsergym_study(study, verified, details=True)
        self.assertEqual(inference["coverage"]["matched_cases"], 0)
        self.assertEqual(inference["cases"][0]["reset_mismatches"], ["different-reset"])
        for comparison in inference["comparisons"].values():
            self.assertIsNone(comparison["paired_probability"])
            self.assertIsNone(comparison["holm_adjusted_p"])
            self.assertIsNone(comparison["reject_at_family_level"])
