import json
import tempfile
import unittest
from pathlib import Path

from agentlab import BrowserGymQualityCriteria


def _criteria(overall=None, tasks=None):
    return {
        "schema_version": 1,
        "overall": overall if overall is not None else {"min_matched_cases": 1},
        "tasks": tasks if tasks is not None else {},
    }


class BrowserGymQualityCriteriaTests(unittest.TestCase):
    def test_criteria_preserve_native_dataset_and_action_requirements(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "criteria.json"
        expected = _criteria(
            {"min_matched_cases": 10, "max_dataset_regressions": 0, "min_candidate_successes": 8},
            {"returns": {"min_matched_cases": 2, "max_added_actions": 0}},
        )
        path.write_text(json.dumps(expected))
        loaded = BrowserGymQualityCriteria.load(path)
        self.assertEqual(loaded.to_dict(), expected)
        self.assertEqual(loaded.id, BrowserGymQualityCriteria.from_dict(expected).id)

    def test_rejects_invalid_task_names_and_inapplicable_criteria(self):
        for document, message in (
            (_criteria(tasks={"": {"min_matched_cases": 1}}), "nonempty task identifiers"),
            (_criteria({"min_matched_cases": 33}), "must be from 1 to 32"),
            (
                _criteria({"min_matched_cases": 1, "max_reward_regressions": 0}),
                "Unknown BrowserGym",
            ),
            (_criteria(tasks={"stock": {"max_added_actions": 0}}), "need min_matched_cases"),
        ):
            with self.subTest(document=document), self.assertRaisesRegex(ValueError, message):
                BrowserGymQualityCriteria.from_dict(document)
