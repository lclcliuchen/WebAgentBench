import unittest
from pathlib import Path

from agentlab import BrowserGymProtocol, BrowserGymStudy, BrowserPlan

_FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "browsergym"


class BrowserGymProtocolTests(unittest.TestCase):
    def test_compiles_seed_disjoint_studies_with_the_same_task_contracts(self):
        protocol = BrowserGymProtocol.load(_FIXTURE / "protocol.json")
        development, evaluation = (protocol.study(phase) for phase in ("development", "evaluation"))
        self.assertNotEqual(development.id, evaluation.id)
        self.assertEqual({case.seed for case in development.cohort.cases}, {100, 101})
        self.assertEqual({case.seed for case in evaluation.cohort.cases}, {102, 103})
        self.assertEqual({case.task_id for case in evaluation.cohort.cases}, {"stock", "routing"})
        self.assertEqual(len(development.schedule().cases), 12)
        self.assertEqual(BrowserGymProtocol.from_dict(protocol.to_dict()).id, protocol.id)
        self.assertEqual(BrowserGymStudy.from_dict(evaluation.to_dict()).id, evaluation.id)

        plan = BrowserPlan.load(_FIXTURE / "plan.json")
        evaluation.schedule().require_plan(plan)
        for before, after in zip(development.cohort.cases, evaluation.cohort.cases, strict=True):
            self.assertEqual(
                (before.registration, before.actions), (after.registration, after.actions)
            )

    def test_rejects_seed_overlap_fixed_template_seeds_and_phase_specific_policy_edits(self):
        protocol = BrowserGymProtocol.load(_FIXTURE / "protocol.json")
        body = protocol.to_dict()
        body["seeds"]["evaluation"] = [101, 102]
        with self.assertRaisesRegex(ValueError, "distinct within and across phases"):
            BrowserGymProtocol.from_dict(body)
        body["seeds"]["evaluation"] = [102, 103]
        body["tasks"][0]["seed"] = 0
        with self.assertRaisesRegex(ValueError, "leave case IDs and seeds"):
            BrowserGymProtocol.from_dict(body)
        body["tasks"][0].pop("seed")
        body["variants"]["observed"] = {"cases": {}}
        with self.assertRaisesRegex(ValueError, "BrowserGym protocol variant"):
            BrowserGymProtocol.from_dict(body)

    def test_bound_phase_identity_changes_when_other_phase_seeds_change(self):
        reference = BrowserGymProtocol.load(_FIXTURE / "protocol.json")
        amended = reference.to_dict()
        amended["seeds"]["development"] = [80, 81]
        other = BrowserGymProtocol.from_dict(amended)
        self.assertNotEqual(reference.id, other.id)
        self.assertNotEqual(reference.study("evaluation").id, other.study("evaluation").id)
        with self.assertRaisesRegex(ValueError, "development or evaluation"):
            other.study("training")
