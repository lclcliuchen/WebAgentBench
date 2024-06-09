import copy
import os
import unittest
from pathlib import Path

from agentlab import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from agentlab.miniwob import TASKS, _Frame
from agentlab.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "widget-suite.json"


class WidgetActionTests(unittest.TestCase):
    def test_gestures_round_trip_with_bounded_point_and_direction_fields(self):
        for action in (
            {"type": "mark", "x": 34, "y": 82},
            {"type": "drag", "direction": "inside"},
            {"type": "resize", "axis": "width", "direction": "smaller"},
            {"type": "scroll-edge", "direction": "bottom"},
        ):
            with self.subTest(action=action):
                self.assertEqual(MiniWoBAction.from_dict(action).to_dict(), action)
        for action in (
            {"type": "mark", "x": 0, "y": 40},
            {"type": "mark", "x": 15, "y": 130},
            {"type": "mark", "x": 50.5, "y": 31},
            {"type": "drag", "direction": "down", "target": "arbitrary-selector"},
            {"type": "resize", "axis": "width", "direction": -3},
            {"type": "scroll-edge", "direction": []},
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                MiniWoBAction.from_dict(action)

    def test_widget_task_rejects_an_unavailable_gesture_and_nonfinite_state(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        self.assertEqual(len({case.task for case in suite.cases}), 17)
        self.assertIn("core/jquery-ui/images/ui-icons_444444_256x240.png", suite.assets)
        changed = suite.to_dict()
        drag = next(item for item in changed["cases"] if item["task"] == "drag-box")
        drag["policy"] = {"type": "script", "actions": [{"type": "drag", "direction": "down"}]}
        with self.assertRaisesRegex(ValueError, "drag direction unavailable"):
            MiniWoBSuite.from_dict(changed)
        frame = {
            "labels": [],
            "checked": [],
            "value": None,
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
            "context": ["nan,15"],
        }
        with self.assertRaisesRegex(ValueError, "invalid coordinate"):
            _Frame.from_dict(frame, TASKS["circle-center"])


@unittest.skipUnless(
    os.environ.get("AGENTLAB_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialWidgetTests(unittest.TestCase):
    def test_actual_widget_episodes_record_dynamic_state_failures_and_budget(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["AGENTLAB_MINIWOB_ASSETS"])
        trace = run_miniwob(suite, assets)
        self.assertEqual(trace["metrics"]["episodes"], 21)
        self.assertEqual(trace["metrics"]["successes"], 18)
        self.assertEqual(trace["metrics"]["terminated"], 20)
        cases = {record["id"]: record for record in trace["episodes"]}
        calendar = cases["calendar"]
        self.assertEqual(calendar["initial"]["labels"], ["Date picker"])
        self.assertIn("Day 13", calendar["steps"][0]["after"]["labels"])
        self.assertEqual(calendar["steps"][1]["after"]["labels"], ["Date picker"])
        self.assertEqual(calendar["steps"][1]["after"]["value"], "12/13/2016")
        self.assertEqual(cases["autocomplete"]["steps"][1]["after"]["value"], "Zambia")
        self.assertEqual(cases["cards"]["initial"]["context"], [])
        self.assertEqual(cases["cards"]["steps"][-2]["action"]["label"], "Card 2")
        self.assertEqual(cases["cards-partial"]["raw_reward"], 0.1)
        self.assertEqual(cases["center-wrong"]["raw_reward"], -1.0)
        self.assertEqual(cases["autocomplete-wrong"]["raw_reward"], -1.0)
        self.assertEqual(cases["guess-budget"]["reason"], "step_limit")
        offset, maximum = map(float, cases["scroll"]["steps"][0]["after"]["context"][0].split(","))
        self.assertAlmostEqual(offset, maximum, delta=1.0)
        verified = replay_miniwob(suite, trace, assets=assets, rerun=True)
        self.assertEqual(verified["run_id"], trace["run_id"])

        tampered = copy.deepcopy(trace)
        case = next(episode for episode in tampered["episodes"] if episode["id"] == "center")
        case["steps"][0]["after"]["context"][-1] = "2,2"
        tampered["run_id"] = fingerprint(
            {name: value for name, value in tampered.items() if name != "run_id"}
        )
        with self.assertRaisesRegex(ValueError, "requested plot mark"):
            replay_miniwob(suite, tampered)
