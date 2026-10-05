import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_editor import _editor_reference, _verify_editor_transition
from webagentbench._miniwob_pointer import _heat_band, _heat_reference, _planner_reference
from webagentbench.browser import _TaskError
from webagentbench.miniwob import TASKS, _fixture_location, _Frame, _verify_transition

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "workflow-suite.json"


def _frame(task, *, labels=(), value=None, **updates):
    return _Frame.from_dict(
        {
            "labels": list(labels),
            "checked": [],
            "value": value,
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
            **updates,
        },
        TASKS[task],
    )


class WorkflowMiniWoBTests(unittest.TestCase):
    def test_workflow_actions_reject_undeclared_targets_and_ranges(self):
        cases = (
            {"type": "probe", "x": 21, "y": 30},
            {"type": "point-click", "x": 154, "y": 124},
            {"type": "slot-range", "start": 18, "end": 20},
            {"type": "format-text", "label": "Blue", "text": "Visible word"},
            {"type": "orient", "face": 5},
        )
        for action in cases:
            self.assertEqual(MiniWoBAction.from_dict(action).to_dict(), action)
        for action in (
            {**cases[0], "x": 155},
            {**cases[1], "y": True},
            {**cases[2], "end": 21},
            {**cases[2], "start": -1},
            {**cases[3], "label": "custom CSS"},
            {**cases[3], "script": "console.log(1)"},
            {**cases[4], "face": False},
            {**cases[4], "face": 7},
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                MiniWoBAction.from_dict(action)
        manifest = MiniWoBSuite.load(EXAMPLE).to_dict()
        search = next(case for case in manifest["cases"] if case["id"] == "search")
        search["policy"] = {"type": "script", "actions": [cases[0]]}
        with self.assertRaisesRegex(ValueError, "unsupported"):
            MiniWoBSuite.from_dict({**manifest, "cases": [search]})

    def test_editor_replay_preserves_text_and_rejects_styles_outside_the_word(self):
        before = _frame("text-editor", context=["One quiet word"])
        action_json = _editor_reference(
            "Using the text editor, give the text quiet the color blue.", before
        )
        self.assertEqual(action_json, {"type": "format-text", "label": "Blue", "text": "quiet"})
        action = MiniWoBAction.from_dict(action_json)
        after = _frame("text-editor", context=["One quiet word", "Blue:4,9"])
        self.assertTrue(_verify_editor_transition(before, action, after))
        for fake in (["One quiet word", "Blue:0,9"], ["One quiet text", "Blue:4,9"]):
            with self.subTest(fake=fake), self.assertRaises(ValueError):
                _verify_editor_transition(before, action, _frame("text-editor", context=fake))

    def test_cube_replay_requires_the_requested_face(self):
        before = _frame("drag-cube", context=["6"])
        action = MiniWoBAction.from_dict({"type": "orient", "face": 5})
        with self.assertRaisesRegex(ValueError, "requested face"):
            _verify_transition(
                "drag-cube",
                TASKS["drag-cube"],
                before,
                action,
                _frame("drag-cube", context=["4"]),
                (),
            )

    def test_calendar_replay_rejects_a_changed_busy_slot_and_forged_draft(self):
        spec = TASKS["daily-calendar"]
        appointments = ["busy:12,14", "busy:27,29", "busy:38,41"]
        before = _frame("daily-calendar", value="", context=appointments)
        action = MiniWoBAction.from_dict({"type": "slot-range", "start": 16, "end": 18})
        for context, pattern in (
            ([*appointments, "draft:16,18"], "requested hours"),
            (["busy:11,14", *appointments[1:], "draft:16,19"], "existing appointment"),
        ):
            after = _frame("daily-calendar", value="", context=context)
            with self.subTest(context=context), self.assertRaisesRegex(ValueError, pattern):
                _verify_transition("daily-calendar", spec, before, action, after, ())

    def test_search_normalizes_only_an_empty_fragment_in_its_own_fixture(self):
        instance = SimpleNamespace(url="https://fixtures.invalid/miniwob/search-engine.html")
        page = Mock(spec_set=["url", "evaluate"])
        page.url = instance.url + "#"
        _fixture_location(page, instance, TASKS["search-engine"])
        page.evaluate.assert_called_once()
        page.evaluate.reset_mock()
        for target, task in (
            (instance.url + "#", "click-test"),
            (instance.url + "#result", "search-engine"),
            ("https://other.invalid/miniwob/search-engine.html#", "search-engine"),
        ):
            page.url = target
            with (
                self.subTest(task=task, target=target),
                self.assertRaisesRegex(_TaskError, "outside_fixture"),
            ):
                _fixture_location(page, instance, TASKS[task])
        page.evaluate.assert_not_called()

    def test_heat_policy_locates_a_corner_from_observed_signals(self):
        signals = ("HOT", "WARM", "COLD", "ICE COLD")
        wanted = (153, 117)
        steps = []
        frame = _frame("hot-cold", context=[""])
        visited = set()
        for _ in range(20):
            action = _heat_reference("hot-cold", "Find and click on the HOT area.", frame, steps)
            position = (action["x"], action["y"])
            if action["type"] == "point-click":
                self.assertEqual(_heat_band(wanted, position), 0)
                self.assertIn(position, visited)
                break
            self.assertNotIn(position, visited)
            visited.add(position)
            signal = signals[_heat_band(wanted, position)]
            frame = _frame("hot-cold", context=[signal])
            steps.append({"action": action, "after": frame.to_dict()})
        else:
            self.fail("The heat policy exhausted its local probe budget")

    def test_calendar_policy_uses_the_first_free_complete_range(self):
        goal = 'Create a 90 mins event named "Gym", between 12PM and 4PM.'
        frame = _frame(
            "daily-calendar", value="", context=["busy:12,14", "busy:25,28", "busy:38,40"]
        )
        self.assertEqual(
            _planner_reference("daily-calendar", goal, frame, []),
            {"type": "slot-range", "start": 28, "end": 30},
        )

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_real_workflow_example_and_typed_replay(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 18)
        episodes = {episode["id"]: episode for episode in trace["episodes"]}
        self.assertEqual(episodes.pop("button-wrong")["raw_reward"], -1.0)
        self.assertEqual(episodes.pop("calendar-budget")["reason"], "step_limit")
        for name, episode in episodes.items():
            with self.subTest(case=name):
                self.assertEqual(episode["reason"], "terminated")
                self.assertEqual(episode["raw_reward"], 1.0)
        digit = episodes["digit"]["steps"][-1]["after"]
        self.assertEqual("".join(str(int(bit)) for bit in digit["checked"]), digit["context"][0])
        self.assertEqual(
            episodes["copy-multiple"]["initial"]["context"][1],
            episodes["copy-multiple"]["steps"][0]["after"]["value"],
        )
        turn = episodes["cube"]["steps"][0]
        self.assertEqual(turn["action"], {"type": "orient", "face": 3})
        self.assertEqual(turn["after"]["context"], ["3"])
        self.assertEqual(len(episodes["cube"]["steps"]), 2)
