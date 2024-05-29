import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentlab import ExperimentStore, Plan, compare_experiments

ROOT = Path(__file__).resolve().parents[1]
NUMERIC = ROOT / "examples" / "numeric.json"


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.directory = Path(temporary)
        self.plan = Plan.load(NUMERIC)

    def create_store(self, filename, plan, *, limit=None):
        path = self.directory / filename
        with ExperimentStore(path, create=True) as store:
            store.initialize(plan)
            store.run(limit=limit)
        return path

    def test_compares_two_configurations_in_the_same_store(self):
        path = self.create_store("study SQLite.db", self.plan)
        report = compare_experiments(
            path,
            path,
            baseline_config={"method": "mean", "scale": 1},
            candidate_config={"method": "sum", "scale": 1.0},
            details=True,
            recompute=True,
        )
        self.assertEqual(report["baseline"]["plan_id"], self.plan.id)
        self.assertEqual(report["baseline"]["configuration"]["tolerance"], 0.0)
        self.assertEqual(report["candidate"]["passed"], 2)
        self.assertEqual(
            report["paired"],
            {
                "completed": 2,
                "unpaired": 0,
                "improved": 2,
                "regressed": 0,
                "both_passed": 0,
                "both_incorrect": 0,
                "baseline_pass_rate": 0.0,
                "candidate_pass_rate": 1.0,
                "pass_rate_delta": 1.0,
            },
        )
        self.assertEqual(
            report["changes"],
            [
                {
                    "sample_id": "pair",
                    "direction": "improved",
                    "baseline_observed": 2.0,
                    "candidate_observed": 4.0,
                },
                {
                    "sample_id": "signed",
                    "direction": "improved",
                    "baseline_observed": 1.0,
                    "candidate_observed": 3.0,
                },
            ],
        )
        self.assertTrue(report["recomputed"])

    def test_pairs_by_sample_id_and_separates_pending_and_failed_trials(self):
        baseline = self.plan.to_dict()
        baseline["matrix"] = {}
        baseline["samples"] = [
            {"id": "large", "values": [10], "expected": 10},
            {"id": "zero", "values": [0], "expected": 0},
            {"id": "small", "values": [1], "expected": 1},
        ]
        candidate = {
            **baseline,
            "name": "scaled",
            "matrix": {"scale": [1e308]},
            "samples": [baseline["samples"][1], baseline["samples"][0], baseline["samples"][2]],
        }
        first = self.create_store("baseline.sqlite", Plan.from_dict(baseline))
        second = self.create_store("candidate.sqlite", Plan.from_dict(candidate), limit=2)
        report = compare_experiments(first, second)
        self.assertNotEqual(report["baseline"]["plan_id"], report["candidate"]["plan_id"])
        self.assertEqual(report["sample_count"], 3)
        self.assertEqual(report["paired"]["completed"], 1)
        self.assertEqual(report["paired"]["both_passed"], 1)
        self.assertEqual(report["paired"]["unpaired"], 2)
        self.assertEqual(report["candidate"]["failed"], 1)
        self.assertEqual(report["candidate"]["pending"], 1)
        self.assertEqual(report["paired"]["pass_rate_delta"], 0.0)
        self.assertNotIn("changes", report)
        self.assertEqual(report["dataset_id"], compare_experiments(second, first)["dataset_id"])

    def test_no_completed_pairs_produces_null_rates(self):
        data = self.plan.to_dict()
        data["matrix"] = {}
        path = self.create_store("pending.sqlite", Plan.from_dict(data), limit=0)
        report = compare_experiments(path, path)
        self.assertEqual(report["paired"]["completed"], 0)
        self.assertEqual(report["paired"]["unpaired"], 2)
        for metric in ("baseline_pass_rate", "candidate_pass_rate", "pass_rate_delta"):
            self.assertIsNone(report["paired"][metric])

    def test_rejects_different_dataset_with_matching_sample_ids(self):
        data = self.plan.to_dict()
        data["matrix"] = {}
        first = self.create_store("baseline.sqlite", Plan.from_dict(data))
        data["samples"][0]["expected"] = 5
        second = self.create_store("candidate.sqlite", Plan.from_dict(data))
        with self.assertRaisesRegex(ValueError, "same sample IDs and definitions"):
            compare_experiments(first, second)

    def test_rejects_ambiguous_or_invalid_configuration_selectors(self):
        path = self.create_store("study.sqlite", self.plan)
        for selector, message in (
            (None, "ambiguous"),
            ({"method": "sum", "scale": 9}, "does not contain"),
            ({"mode": "sum"}, "Unknown configuration axes"),
            (["sum", 1], "must be a JSON object"),
        ):
            with self.subTest(selector=selector):
                with self.assertRaisesRegex(ValueError, message):
                    compare_experiments(path, path, baseline_config=selector)

    def test_rejects_tampered_or_missing_selected_trial(self):
        data = self.plan.to_dict()
        data["matrix"] = {}
        plan = Plan.from_dict(data)
        good = self.create_store("baseline.sqlite", plan)
        changed = self.create_store("tampered.sqlite", plan)
        missing = self.create_store("missing.sqlite", plan)
        with sqlite3.connect(changed) as connection:
            connection.execute(
                "UPDATE trials SET outcome = ? WHERE position = 0",
                ('{"observed":3,"passed":true}',),
            )
        with sqlite3.connect(missing) as connection:
            connection.execute("DELETE FROM trials WHERE position = 0")
        with self.assertRaisesRegex(ValueError, "Outcome checksum failed"):
            compare_experiments(good, changed)
        with self.assertRaisesRegex(ValueError, "Trial count does not match"):
            compare_experiments(good, missing)

    def test_compare_cli_reports_regressions_and_rejects_malformed_json(self):
        path = self.create_store("study SQLite.db", self.plan)
        command = [sys.executable, "-m", "agentlab", "compare", str(path), str(path)]
        environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        result = subprocess.run(
            command
            + [
                "--baseline-config",
                '{"method":"sum","scale":1}',
                "--candidate-config",
                '{"method":"mean","scale":1}',
                "--details",
            ],
            cwd=ROOT,
            env=environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["paired"]["regressed"], 2)
        self.assertEqual(report["paired"]["pass_rate_delta"], -1.0)
        self.assertEqual(report["changes"][0]["direction"], "regressed")

        result = subprocess.run(
            command + ["--baseline-config", '{"scale":1,"scale":2}'],
            cwd=ROOT,
            env=environment,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Duplicate JSON key", result.stderr)
        self.assertEqual(result.stdout, "")
