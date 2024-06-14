import copy
import os
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

from agentlab import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from agentlab._miniwob_canvas import _polygon_sides
from agentlab._miniwob_views import _read_labels
from agentlab.miniwob import (
    _FIXED_DEPENDENCIES,
    TASKS,
    _episode_summary,
    _Frame,
    _report,
)
from agentlab.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "exploration-suite.json"
RUNTIME = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}


def _single(case_id):
    example = MiniWoBSuite.load(EXAMPLE).to_dict()
    case = next(item for item in example["cases"] if item["id"] == case_id)
    return MiniWoBSuite.from_dict({**example, "cases": [case]})


def _digest(trace):
    return fingerprint({key: item for key, item in trace.items() if key != "run_id"})


class ExplorationStateTests(unittest.TestCase):
    def test_calendar_reads_a_full_month_in_one_dom_snapshot(self):
        days = [f"Day {i}" for i in range(1, 32)]
        for task, labels in (
            ("choose-date-easy", ["Date picker", *days]),
            ("choose-date-nodelay", ["Date picker", "Previous month", "Next month", *days]),
        ):
            controls = Mock(spec_set=["evaluate_all"])
            controls.evaluate_all.return_value = labels
            page = Mock(spec_set=["locator"])
            page.locator.return_value = controls
            with self.subTest(task=task):
                self.assertEqual(_read_labels(page, TASKS[task], monotonic() + 1), labels)
                controls.evaluate_all.assert_called_once()
                page.locator.assert_called_once_with(TASKS[task].labels)

    def test_new_actions_are_typed_and_cannot_cross_compound_control_groups(self):
        for action in (
            {"type": "hover", "label": "Playback"},
            {"type": "highlight", "label": "3rd"},
        ):
            with self.subTest(action=action):
                self.assertEqual(MiniWoBAction.from_dict(action).to_dict(), action)
                with self.assertRaises(ValueError):
                    MiniWoBAction.from_dict({**action, "selector": "external-element"})
        document = _single("form-fields").to_dict()
        for action in (
            {"type": "check", "label": "Text 2nd"},
            {"type": "fill-field", "label": "Radio 3rd", "text": "12"},
        ):
            document["cases"][0]["policy"] = {"type": "script", "actions": [action]}
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(ValueError, "different control"),
            ):
                MiniWoBSuite.from_dict(document)

    def test_polygon_outline_analysis_rejects_missing_or_degenerate_pixels(self):
        rectangle = [(y, 20, 80) for y in range(15, 65)]
        self.assertEqual(_polygon_sides(rectangle), 4)
        self.assertEqual(_polygon_sides([(y, 30 - y, 30 + y) for y in range(24)]), 3)
        for rows in ([], [(y, 20, 20) for y in range(10)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                _polygon_sides(rows)

    def test_tile_replay_needs_the_clicked_position_to_be_removed(self):
        document = _single("ascending").to_dict()
        document["cases"][0]["max_actions"] = 1
        suite = MiniWoBSuite.from_dict(document)
        labels = [f"Tile {i} 64" for i in (11, 23, 36, 50, 81)]
        initial = {
            "labels": labels,
            "checked": [],
            "value": None,
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
            "context": [f"{label}:{number}" for label, number in zip(labels, (3, 4, 1, 5, 2))],
        }
        observation = {
            **initial,
            "labels": [label for label in labels if label != labels[2]],
            "context": [],
        }
        case = _episode_summary(
            suite.cases[0],
            "Click on the numbers in ascending order.",
            initial,
            [{"action": {"type": "click", "label": labels[2]}, "after": observation}],
            "step_limit",
        )
        trace = _report(suite, RUNTIME, [case])
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 1)
        observation["labels"] = labels[:-1]
        trace["run_id"] = _digest(trace)
        with self.assertRaisesRegex(ValueError, "selected tile"):
            replay_miniwob(suite, trace)

    def test_canonical_frame_rejects_a_phantom_calendar(self):
        frame = {
            "labels": ["Date picker", "Day 23"],
            "checked": [],
            "value": "",
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
            "context": [],
        }
        with self.assertRaisesRegex(ValueError, "calendar controls disagree"):
            _Frame.from_dict(frame, TASKS["choose-date-nodelay"])


@unittest.skipUnless(
    os.environ.get("AGENTLAB_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialExplorationTests(unittest.TestCase):
    def test_native_exploration_records_real_rewards_and_deterministic_steps(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["AGENTLAB_MINIWOB_ASSETS"])
        trace = run_miniwob(suite, assets)
        negative = {"count-wrong", "form-wrong", "highlight-wrong"}
        budgets = {"calendar-budget", "menu-budget"}
        for record in trace["episodes"]:
            identifier = record["id"]
            with self.subTest(case=identifier):
                if identifier in budgets:
                    self.assertEqual((record["reason"], record["raw_reward"]), ("step_limit", 0.0))
                else:
                    expected = -1.0 if identifier in negative else 1.0
                    self.assertEqual(
                        (record["reason"], record["raw_reward"]), ("terminated", expected)
                    )
        self.assertEqual(trace["metrics"]["episodes"], 20)
        self.assertEqual(trace["metrics"]["successes"], 15)
        self.assertEqual(trace["metrics"]["terminated"], 18)
        by_id = {record["id"]: record for record in trace["episodes"]}
        self.assertEqual(by_id["count-sides"]["initial"]["context"], ["7"])
        self.assertEqual(by_id["addition"]["initial"]["context"], ["10", "1"])
        self.assertEqual(by_id["ascending"]["steps"][0]["after"]["context"], [])
        self.assertEqual(len(by_id["ascending"]["initial"]["context"]), 5)
        self.assertEqual(
            by_id["menu-icon"]["steps"][1]["action"], {"type": "hover", "label": "Playback"}
        )
        self.assertEqual(by_id["calendar-year"]["steps"][1]["action"]["label"], "Previous month")
        selected = by_id["highlight-third"]["steps"][0]["after"]["context"]
        self.assertEqual("".join(selected[-1].split()), "".join(selected[2].split()))
        self.assertEqual(
            replay_miniwob(suite, trace, assets=assets, rerun=True)["run_id"], trace["run_id"]
        )

        tampered = copy.deepcopy(trace)
        row = next(item for item in tampered["episodes"] if item["id"] == "highlight-third")
        row["steps"][0]["after"]["context"][-1] = "unobserved selection"
        tampered["run_id"] = _digest(tampered)
        with self.assertRaisesRegex(ValueError, "requested text selection"):
            replay_miniwob(suite, tampered)
