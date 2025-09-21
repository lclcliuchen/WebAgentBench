import unittest

from test_miniwob_comparison import _case, _run

from agentlab import explain_miniwob_decision
from agentlab.model import fingerprint


def _rules_case():
    case, episode = _case("button", 42)
    action = {"type": "click", "label": "A"}
    case["policy"] = {
        "type": "rules",
        "rules": [
            {
                "when": [{"type": "label", "label": "Missing"}, {"type": "step", "index": 0}],
                "action": {"type": "click", "label": "B"},
            },
            {
                "when": [{"type": "step", "index": 0}, {"type": "label", "label": "A"}],
                "action": action,
            },
            {"when": [], "action": {"type": "click", "label": "B"}},
        ],
    }
    return case, episode


class MiniWoBDecisionTests(unittest.TestCase):
    def test_explains_the_rules_considered_and_the_conditions_actually_evaluated(self):
        declared, episode = _rules_case()
        suite, run = _run("rules", (declared, episode))
        summary = explain_miniwob_decision(suite, run, "button", 0)
        selection = summary["selection"]
        self.assertEqual(selection["type"], "rules")
        self.assertEqual(selection["policy_id"], fingerprint(declared["policy"]))
        self.assertEqual(selection["rule_index"], 1)
        first, matched = selection["evaluated_rules"]
        self.assertEqual(first["condition_count"], 2)
        self.assertEqual(
            first["evaluated_conditions"],
            [{"condition": {"type": "label", "label": "Missing"}, "matched": False}],
        )
        self.assertEqual(
            [item["matched"] for item in matched["evaluated_conditions"]], [True, True]
        )
        self.assertEqual(summary["action"], {"type": "click", "label": "A"})
        self.assertEqual(summary["previous_observation_id"], fingerprint(episode[1]))
        self.assertEqual(summary["raw_reward"], 1.0)
        self.assertEqual(summary["run_id"], run["run_id"])

    def test_identifies_script_and_reference_decisions_without_fabricated_rules(self):
        scripted = _case("script", 42)
        reference, data = _case("ref", 73, goal='Click on the "A" button.')
        reference["policy"] = {"type": "reference"}
        suite, run = _run("two approaches", scripted, (reference, data))
        script = explain_miniwob_decision(suite, run, "script", 0)["selection"]
        observed = explain_miniwob_decision(suite, run, "ref", 0)["selection"]
        self.assertEqual((script["type"], script["script_index"]), ("script", 0))
        self.assertEqual(
            (observed["type"], observed["task_class"]), ("reference", "ClickButtonTask")
        )
        for selection in (script, observed):
            self.assertNotIn("evaluated_rules", selection)

    def test_requires_a_recorded_action_and_verifies_partial_runs_from_the_full_plan(self):
        available, pending = _case("executed", 42), _case("pending", 73)
        planned, _ = _run("planned", available, pending)
        _, initial = _run("planned", available)
        report = explain_miniwob_decision(planned, initial, "executed", 0, allow_partial=True)
        self.assertEqual(report["planned_suite_id"], planned.id)
        self.assertEqual(report["run_id"], initial["run_id"])
        for invalid in (False, 1, -1):
            with self.subTest(step=invalid), self.assertRaisesRegex(ValueError, "recorded action"):
                explain_miniwob_decision(planned, initial, "executed", invalid, allow_partial=True)
        with self.assertRaisesRegex(ValueError, "has no case 'pending'"):
            explain_miniwob_decision(planned, initial, "pending", 0, allow_partial=True)
