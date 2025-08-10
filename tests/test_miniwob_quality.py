import json
import tempfile
import unittest
from pathlib import Path

from agentlab import MiniWoBQualityCriteria


def _criteria(overall=None, tasks=None):
    return {
        "schema_version": 1,
        "overall": overall if overall is not None else {"min_matched_cases": 2},
        "tasks": tasks if tasks is not None else {},
    }


class MiniWoBQualityCriteriaTests(unittest.TestCase):
    def test_load_normalizes_order_and_preserves_the_requirements_id(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "criteria.json"
        original = _criteria(
            {"max_success_regressions": 0, "min_matched_cases": 4, "min_matched_seeds": 2},
            {"enter-text": {"min_matched_cases": 1}, "click-button": {"min_matched_cases": 2}},
        )
        path.write_text(json.dumps(original))
        criteria = MiniWoBQualityCriteria.load(path)
        self.assertEqual(criteria.to_dict(), original)
        self.assertEqual(list(criteria.to_dict()["tasks"]), ["click-button", "enter-text"])
        self.assertEqual(criteria.id, MiniWoBQualityCriteria.from_dict(criteria.to_dict()).id)

    def test_rejects_unknown_limits_task_names_and_missing_coverage_floors(self):
        examples = (
            (_criteria({"max_reward_regressions": 0}), "need min_matched_cases"),
            (_criteria({"min_matched_cases": 0}), "must be from 1 to 256"),
            (_criteria({"min_matched_cases": True}), "must be from 1 to 256"),
            (_criteria({"min_matched_cases": 1, "max_excluded_rows": 0.0}), "must be from 0"),
            (_criteria({"min_matched_cases": 1, "min_observations": 2}), "Unknown MiniWoB"),
            (_criteria(tasks={"arbitrary": {"min_matched_cases": 2}}), "recognized official tasks"),
            (
                _criteria(tasks={"enter-text": {"max_reward_regressions": 0}}),
                "need min_matched_cases",
            ),
        )
        for document, message in examples:
            with self.subTest(document=document), self.assertRaisesRegex(ValueError, message):
                MiniWoBQualityCriteria.from_dict(document)
