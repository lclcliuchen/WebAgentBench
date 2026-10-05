import copy
import os
import unittest
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, call

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_gestures import _perform_gesture
from webagentbench._miniwob_views import _widget_context
from webagentbench.browser import _TaskError
from webagentbench.miniwob import TASKS, _Frame, _verify_widget_transition
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "widget-suite.json"


def _item(*, bounds=None, text="", **attributes):
    item = Mock()
    item.get_attribute.side_effect = lambda name, *, timeout: attributes[name]
    item.bounding_box.return_value = bounds
    item.inner_text.return_value = text
    return item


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

    def test_widget_observations_preserve_geometric_and_label_order(self):
        controls = Mock()
        deadline = monotonic() + 2
        controls.all.return_value = [_item(cx="19", cy="23"), _item(cx="11", cy="8")]
        self.assertEqual(_widget_context(controls, "points", deadline), ["19,23", "11,8"])

        controls.all.return_value = [_item(bounds={"x": 10.25, "y": -1, "width": 14, "height": 8})]
        self.assertEqual(_widget_context(controls, "bounds", deadline), ["10.25,-1,14,8"])
        controls.all.return_value = [_item()]
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _widget_context(controls, "bounds", deadline)

        controls.all.return_value = [
            _item(text=" 19 ", **{"data-index": "2"}),
            _item(text=" 12 ", **{"data-index": "0"}),
        ]
        self.assertEqual(_widget_context(controls, "cards", deadline), ["Card 3:19", "Card 1:12"])
        controls.all.return_value = [
            _item(style="background: rgb(213,10,90);"),
            _item(style="background: rgb(10, 15, 214);"),
        ]
        self.assertEqual(_widget_context(controls, "shades", deadline), ["red", "blue"])
        controls.all.return_value = [_item(style="")]
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _widget_context(controls, "shades", deadline)
        with self.assertRaisesRegex(ValueError, "Unknown MiniWoB widget observation"):
            _widget_context(controls, "unset", deadline)

    def test_scroll_reaches_either_edge_with_bounded_waits(self):
        for direction, target, wheel in (("top", 0, -2400), ("bottom", 100, 2400)):
            with self.subTest(direction=direction):
                page = Mock()
                control = _item(bounds={"x": 4, "y": 10, "width": 8, "height": 20})
                control.evaluate.side_effect = [[25, 100], [target, 100]]
                page.locator.return_value = control
                action = MiniWoBAction.from_dict({"type": "scroll-edge", "direction": direction})
                _perform_gesture(page, TASKS["scroll-text-2"], action, monotonic() + 2)
                self.assertEqual(page.mouse.mock_calls, [call.move(8, 20), call.wheel(0, wheel)])
                page.wait_for_timeout.assert_called_once_with(10)
                self.assertEqual(control.evaluate.call_count, 2)

    def test_pointer_releases_on_failure_and_rejects_outside_or_absent_controls(self):
        page = Mock()
        deadline = monotonic() + 2
        control = _item(bounds={"x": 10, "y": 70, "width": 29, "height": 34})
        page.locator.return_value = control
        page.mouse.move.side_effect = [None, RuntimeError("pointer interrupted")]
        drag = MiniWoBAction.from_dict({"type": "drag", "direction": "left"})
        with self.assertRaisesRegex(RuntimeError, "pointer interrupted"):
            _perform_gesture(page, TASKS["drag-single-shape"], drag, deadline)
        self.assertEqual(page.mouse.mock_calls[-1], call.up())

        mark = MiniWoBAction.from_dict({"type": "mark", "x": 50, "y": 39})
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _perform_gesture(page, TASKS["circle-center"], mark, deadline)
        control.click.assert_not_called()
        control.bounding_box.return_value = None
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _perform_gesture(page, TASKS["circle-center"], mark, deadline)

    def test_replay_rejects_gestures_with_different_observed_effects(self):
        examples = (
            (
                "scroll-text-2",
                {"type": "scroll-edge", "direction": "top"},
                ("20,50",),
                ("20,60",),
                "scroll edge",
            ),
            (
                "resize-textarea",
                {"type": "resize", "axis": "width", "direction": "larger"},
                ("0,0,20,20",),
                ("0,0,19,30",),
                "resize axis",
            ),
            (
                "drag-single-shape",
                {"type": "drag", "direction": "up"},
                ("0,0",),
                ("1,0",),
                "drag direction",
            ),
            (
                "find-greatest",
                {"type": "click", "label": "Card 1"},
                (),
                ("Card 2:30",),
                "clicked card",
            ),
        )
        for task, data, before, after, message in examples:
            with self.subTest(task=task), self.assertRaisesRegex(ValueError, message):
                _verify_widget_transition(
                    task,
                    TASKS[task],
                    SimpleNamespace(context=before),
                    MiniWoBAction.from_dict(data),
                    SimpleNamespace(context=after),
                )


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialWidgetTests(unittest.TestCase):
    def test_actual_widget_episodes_record_dynamic_state_failures_and_budget(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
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
