"""Evaluate fixed answers through both plan lookup paths."""

import json
import unittest
from pathlib import Path

from webagentbench import Plan
from webagentbench.model import evaluate


class EvaluationVectors(unittest.TestCase):
    def test_observation_and_verdict(self):
        data = Path(__file__).with_name("evaluation_vectors.jsonl")
        seen = set()
        with data.open(encoding="utf-8") as stream:
            for line in stream:
                case = json.loads(line)
                with self.subTest(case=case["id"]):
                    self.assertNotIn(case["id"], seen)
                    seen.add(case["id"])
                    self.check_sample(case)
        self.assertTrue(seen)

    def check_sample(self, case):
        options = case["options"]
        matrix = {name: [value] for name, value in options.items()}
        matrix["method"] = (
            ["sum", "mean", "median"] if case["evaluator"] == "numeric" else ["first", "majority"]
        )
        plan = Plan.from_dict(
            {
                "name": "evaluation",
                "schema_version": 2,
                "evaluator": case["evaluator"],
                "matrix": matrix,
                "samples": [
                    {"id": case["id"], "values": case["values"], "expected": case["target"]}
                ],
            }
        )
        configuration, positions = plan.select_configuration({"method": options["method"]})
        self.assertEqual(configuration, options)
        (position,) = positions
        trial = plan.trial_at(position)
        self.assertEqual(trial, list(plan.trials())[position])
        self.assertEqual(trial.configuration, options)
        observed, passed = evaluate(plan.evaluator, trial)
        self.assertEqual(observed, case["observed"])
        self.assertIs(passed, case["passed"])
