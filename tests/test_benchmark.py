import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from webagentbench import BenchmarkDataset, RecordedPredictions, evaluate_predictions

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "examples" / "benchmark-dataset.json"
PREDICTIONS = ROOT / "examples" / "benchmark-predictions.json"


def _predictions(dataset, *records):
    return {
        "schema_version": 1,
        "dataset_id": dataset.id,
        "source": {"name": "local", "version": "v1"},
        "predictions": [{"id": case_id, "value": value} for case_id, value in records],
    }


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.dataset = BenchmarkDataset.load(DATASET)
        self.predictions = RecordedPredictions.load(PREDICTIONS)

    def test_fixture_reports_all_outcomes_and_group_coverage(self):
        report = evaluate_predictions(self.dataset, self.predictions, details=True)
        self.assertEqual(report["dataset_id"], self.dataset.id)
        self.assertEqual(report["prediction_id"], self.predictions.id)
        self.assertEqual(report["source"], {"name": "example-runner", "version": "fixture-1"})
        self.assertEqual(
            report["metrics"],
            {
                "total": 6,
                "recorded": 5,
                "answered": 4,
                "passed": 2,
                "incorrect": 1,
                "invalid": 1,
                "abstained": 1,
                "missing": 1,
                "coverage": 4 / 6,
                "accuracy": 2 / 6,
                "answered_accuracy": 0.5,
            },
        )
        self.assertEqual(report["groups"]["numeric"]["coverage"], 1.0)
        self.assertEqual(report["groups"]["routing"]["coverage"], 0.5)
        self.assertEqual(report["groups"]["routing"]["accuracy"], 0.25)
        statuses = {row["id"]: row["status"] for row in report["cases"]}
        self.assertEqual(
            statuses,
            {
                "classification": "incorrect",
                "count": "invalid",
                "fallback": "abstained",
                "forecast": "passed",
                "routing": "passed",
                "unanswered": "missing",
            },
        )

    def test_hashes_are_stable_across_order_and_detect_mutated_answers_or_source(self):
        reordered = self.dataset.to_dict()
        reordered["cases"].reverse()
        self.assertEqual(self.dataset.id, BenchmarkDataset.from_dict(reordered).id)
        reordered["cases"][0]["expected"] = "other"
        changed = BenchmarkDataset.from_dict(reordered)
        self.assertNotEqual(self.dataset.id, changed.id)
        with self.assertRaisesRegex(ValueError, "dataset_id does not match"):
            evaluate_predictions(changed, self.predictions)

        artifact = self.predictions.to_dict()
        artifact["predictions"].reverse()
        self.assertEqual(self.predictions.id, RecordedPredictions.from_dict(artifact).id)
        artifact["source"]["version"] = "fixture-2"
        self.assertNotEqual(self.predictions.id, RecordedPredictions.from_dict(artifact).id)
        self.assertEqual(self.predictions.source["version"], "fixture-1")

    def test_numeric_tolerance_boundaries_and_large_integer_precision(self):
        dataset = BenchmarkDataset.from_dict(
            {
                "schema_version": 1,
                "name": "precision",
                "cases": [
                    {"id": "boundary", "expected": 1, "tolerance": 0.1},
                    {"id": "large", "expected": 9007199254740993},
                    {"id": "large-exponent", "expected": 1e308},
                    {"id": "unicode", "expected": "Straße", "casefold": True},
                ],
            }
        )
        predictions = RecordedPredictions.from_dict(
            _predictions(
                dataset,
                ("boundary", 1.1),
                ("large", 9007199254740992.0),
                ("large-exponent", 10**308),
                ("unicode", "STRASSE"),
            )
        )
        report = evaluate_predictions(dataset, predictions, details=True, require_complete=True)
        self.assertEqual(
            [case["status"] for case in report["cases"]],
            [
                "passed",
                "incorrect",
                "passed",
                "passed",
            ],
        )

    def test_empty_and_incomplete_artifacts_report_missing_coverage(self):
        empty = RecordedPredictions.from_dict(_predictions(self.dataset))
        report = evaluate_predictions(self.dataset, empty)
        self.assertNotIn("cases", report)
        self.assertEqual(report["metrics"]["missing"], 6)
        self.assertEqual(report["metrics"]["coverage"], 0.0)
        self.assertIsNone(report["metrics"]["answered_accuracy"])
        with self.assertRaisesRegex(ValueError, "1 missing, 1 abstained"):
            evaluate_predictions(self.dataset, self.predictions, require_complete=True)

    def test_rejects_unknown_or_duplicate_prediction_ids(self):
        artifact = _predictions(self.dataset, ("classification", "neutral"), ("unexpected", 2))
        with self.assertRaisesRegex(ValueError, "unknown case 'unexpected'"):
            evaluate_predictions(self.dataset, RecordedPredictions.from_dict(artifact))
        artifact["predictions"].append({"id": "classification", "value": "neutral"})
        with self.assertRaisesRegex(ValueError, "Duplicate prediction case ID"):
            RecordedPredictions.from_dict(artifact)

    def test_rejects_unsupported_cases_and_malformed_artifacts(self):
        for case, error in (
            ({"id": "a", "expected": True}, "finite number"),
            ({"id": "a", "expected": 4, "tolerance": -1}, "nonnegative"),
            ({"id": "a", "expected": 4, "casefold": True}, "Unsupported matching option"),
            ({"id": "a", "expected": "pass", "casefold": 1}, "must be a boolean"),
        ):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, error):
                BenchmarkDataset.from_dict(
                    {"schema_version": 1, "name": "invalid", "cases": [case]}
                )
        duplicate = {"id": "a", "expected": 1}
        with self.assertRaisesRegex(ValueError, "Duplicate benchmark case ID"):
            BenchmarkDataset.from_dict(
                {"schema_version": 1, "name": "duplicate", "cases": [duplicate, duplicate]}
            )
        for value in (float("inf"), True, {"answer": "text"}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "finite number"):
                RecordedPredictions.from_dict(_predictions(self.dataset, ("forecast", value)))
        artifact = _predictions(self.dataset)
        artifact["dataset_id"] = "not-a-digest"
        with self.assertRaisesRegex(ValueError, "lowercase SHA-256"):
            RecordedPredictions.from_dict(artifact)

    def test_cli_describes_dataset_scores_fixture_and_reports_strict_failure(self):
        cmd = [sys.executable, "-m", "webagentbench", "benchmark"]
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

        def cli(*args):
            return subprocess.run(
                cmd + [str(arg) for arg in args],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )

        result = cli("describe", DATASET)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "dataset_id": self.dataset.id,
                "name": "recorded-answer-basics",
                "cases": 6,
                "groups": {"numeric": 2, "routing": 4},
            },
        )
        result = cli("evaluate", DATASET, PREDICTIONS, "--details")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["metrics"]["passed"], 2)
        result = cli("evaluate", DATASET, PREDICTIONS, "--require-complete")
        self.assertEqual(result.returncode, 2)
        self.assertIn("1 missing, 1 abstained", result.stderr)
        self.assertEqual(result.stdout, "")
