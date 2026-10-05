import json
import os
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_flights import _apply_flight_query, _flight_reference
from webagentbench._miniwob_market import _market_reference
from webagentbench._miniwob_terminal import _terminal_reference
from webagentbench.miniwob import TASKS, _action_positions, _Frame, _verify_transition

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/miniwob/fixture-workflows-suite.json"


def _frame(task, context, labels=(), *, raw=0, done=False, **fields):
    return _Frame.from_dict(
        {
            "labels": list(labels),
            "checked": [],
            "value": None,
            "reward": int(raw > 0),
            "raw_reward": raw,
            "terminated": done,
            "context": list(context),
            **fields,
        },
        TASKS[task],
    )


class MiniWoBFixtureWorkflowTests(unittest.TestCase):
    def test_airport_query_replaces_the_previous_menu_and_types_one_complete_value(self):
        page = Mock()
        field, suggestions = Mock(), Mock()
        page.locator.side_effect = [field, suggestions]
        suggestions.first.is_visible.return_value = True
        action = MiniWoBAction("flight-query", "To", field_text="Huntington, WV/Ashland, KY")
        _apply_flight_query(page, action, monotonic() + 3, TimeoutError)
        self.assertEqual([call.args[0] for call in field.press.call_args_list], ["Escape"])
        self.assertEqual([call.args[0] for call in field.fill.call_args_list], [action.field_text])
        field.press_sequentially.assert_not_called()
        self.assertEqual(
            [call.kwargs["state"] for call in suggestions.first.wait_for.call_args_list],
            ["hidden", "visible"],
        )

    def test_typed_fixture_actions_roundtrip_and_reject_extra_input(self):
        supported = (
            {"type": "flight-query", "label": "From", "text": "Eureka/Arcata, CA"},
            {"type": "buy-below", "cents": 4150},
            {"type": "list-mock-files"},
            {"type": "remove-mock-file", "name": "a.tar.gz"},
        )
        for data in supported:
            with self.subTest(data=data):
                self.assertEqual(MiniWoBAction.from_dict(data).to_dict(), data)
                with self.assertRaises(ValueError):
                    MiniWoBAction.from_dict({**data, "extra": "unsupported"})
        for data in (
            {"type": "flight-query", "label": "Date picker", "text": "LAX"},
            {"type": "flight-query", "label": "From", "text": "LA\n"},
            {"type": "buy-below", "cents": True},
            {"type": "buy-below", "cents": 20001},
            {"type": "remove-mock-file", "name": "../note.txt"},
            {"type": "remove-mock-file", "name": "*.txt"},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                MiniWoBAction.from_dict(data)

    def test_dialog_blocks_the_form_and_cannot_change_field_values(self):
        task = "login-user-popup"
        labels = ("Username", "Password")
        active = _frame(
            task, ("Dialog", ""), (*labels, "OK", "Cancel"), fields=["test", "", "", ""]
        )
        submit = MiniWoBAction("submit")
        cancel = MiniWoBAction("click", "Cancel")
        self.assertIsNone(_action_positions(active, submit, TASKS[task]))
        self.assertEqual(_action_positions(active, cancel, TASKS[task]), (3,))
        closed = _frame(task, ("Form", ""), labels, fields=["test", ""])
        _verify_transition(task, TASKS[task], active, cancel, closed, (3,))
        changed = _frame(task, ("Form", ""), labels, fields=["other", ""])
        with self.assertRaisesRegex(ValueError, "without typing"):
            _verify_transition(task, TASKS[task], active, cancel, changed, (3,))
        with self.assertRaisesRegex(ValueError, "fixture alphabet"):
            _frame(task, ("Form", ""), labels, fields=["test", "unbounded"])

    def test_results_grade_visible_price_and_duration_in_page_order(self):
        task = "book-flight"
        labels = ("Back", "Flight 1", "Flight 2", "Flight 3")
        frame = _frame(
            task, ("Results", "LAX to SEA", "12/08/2016", "80,90", "50,125", "65,90"), labels
        )
        for criterion, expected in (("shortest", "Flight 1"), ("cheapest", "Flight 2")):
            with self.subTest(criterion=criterion):
                self.assertEqual(
                    _flight_reference(
                        f"Book the {criterion} one-way flight from: LAX to: SEA on 12/08/2016.",
                        frame,
                    ),
                    {"type": "click", "label": expected},
                )
        back = MiniWoBAction("click", "Back")
        search = ("From", "To", "Date picker", "Search")
        form = ("Search", "Los Angeles, CA (LAX)", "Seattle, WA (SEA)", "12/08/2016", "")
        _verify_transition(task, TASKS[task], frame, back, _frame(task, form, search), (0,))
        with self.assertRaisesRegex(ValueError, "observed flight search"):
            wrong = (form[0], form[2], *form[2:])
            _verify_transition(task, TASKS[task], frame, back, _frame(task, wrong, search), (0,))

    def test_flight_calendar_and_airport_changes_must_match_the_action(self):
        task = "book-flight-nodelay"
        form = ("From", "To", "Date picker", "Search")
        initial = _frame(task, ("Search", "", "", "", ""), form)
        typed = MiniWoBAction("flight-query", "From", field_text="LAX")
        with self.assertRaisesRegex(ValueError, "requested airport"):
            swapped = _frame(task, ("Search", "", "LAX", "", ""), form)
            _verify_transition(task, TASKS[task], initial, typed, swapped, (0,))
        with self.assertRaisesRegex(ValueError, "outside the pinned calendar"):
            _frame(task, ("Search", "", "", "09/30/2016", ""), form)
        opened = _frame(task, ("Search", "LAX", "SEA", "", "December 2016"), (*form, "Day 8"))
        chosen = MiniWoBAction("click", "Day 8")
        wrong = _frame(task, ("Search", "LAX", "SEA", "12/09/2016", ""), form)
        with self.assertRaisesRegex(ValueError, "requested airport"):
            _verify_transition(task, TASKS[task], opened, chosen, wrong, (4,))

    def test_menu_replay_requires_exact_quantity_and_fixture_tags(self):
        task = "order-food"
        dishes = [f"Dish {name}" for name in "ABCDEFGHIJKL"]
        labels = tuple(f"{verb} {name}" for name in dishes for verb in ("Remove", "Add"))
        labels = (*labels, "Order!")
        items = [json.dumps([dish, ["vegan"], 0]) for dish in dishes]
        previous = _frame(task, items, labels)
        add = MiniWoBAction("click", "Add Dish A")
        expected = items.copy()
        expected[0] = json.dumps([dishes[0], ["vegan"], 1])
        _verify_transition(task, TASKS[task], previous, add, _frame(task, expected, labels), (1,))
        expected[1] = json.dumps([dishes[1], ["vegan"], 1])
        with self.assertRaisesRegex(ValueError, "requested menu adjustment"):
            _verify_transition(
                task, TASKS[task], previous, add, _frame(task, expected, labels), (1,)
            )
        expected[1] = json.dumps([dishes[1], ["vegan", "vegan"], 1])
        with self.assertRaisesRegex(ValueError, "dietary tag"):
            _frame(task, expected, labels)

    def test_terminal_fixture_file_selection_uses_the_prior_listing(self):
        task = "terminal"
        context = ("Files", "alpha", "beta.tar.gz", "gamma.txt")
        frame = _frame(task, context)
        expected = {"type": "remove-mock-file", "name": "alpha"}
        goal = "Use the terminal below to delete a file that has no file extension."
        self.assertEqual(_terminal_reference(goal, frame), expected)
        action = MiniWoBAction.from_dict(expected)
        self.assertEqual(_action_positions(frame, action, TASKS[task]), ())
        self.assertIsNone(_action_positions(_frame(task, ("Ready",)), action, TASKS[task]))
        result = _frame(task, ("Removal", "beta.tar.gz", *context[1:]), raw=-1, done=True)
        with self.assertRaisesRegex(ValueError, "requested file removal"):
            _verify_transition(task, TASKS[task], frame, action, result, ())
        with self.assertRaisesRegex(ValueError, "file listing"):
            _frame(task, ("Files", "alpha", "alpha", "beta.tar.gz"))

    def test_market_reference_matches_the_visible_symbol_and_cent_limit(self):
        task = "stock-market"
        frame = _frame(task, ("ABC",))
        goal = "Buy ABC stock when the price is less than $44.500."
        data = {"type": "buy-below", "cents": 4450}
        self.assertEqual(_market_reference(goal, frame), data)
        self.assertIsNone(_market_reference(goal, _frame(task, ("XYZ",))))
        action = MiniWoBAction.from_dict(data)
        terminal = _frame(task, ("ABC",), raw=-1, done=True)
        _verify_transition(task, TASKS[task], frame, action, terminal, ())
        with self.assertRaisesRegex(ValueError, "terminal result"):
            _verify_transition(task, TASKS[task], frame, action, frame, ())

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_nodelay_flight_query_replaces_visible_prefix_suggestions(self):
        target = "Suggestion Huntington, WV/Ashland, KY (HTS)"
        actions = [
            {"type": "flight-query", "label": "To", "text": "Hun"},
            {"type": "flight-query", "label": "To", "text": "Huntington, WV/Ashland, KY"},
            {"type": "click", "label": target},
        ]
        suite = MiniWoBSuite.from_dict(
            {
                "schema_version": 1,
                "name": "airport query menu replacement",
                "cases": [
                    {
                        "id": "complete-airport-name",
                        "task": "book-flight-nodelay",
                        "seed": 23719,
                        "max_actions": 3,
                        "timeout_ms": 6000,
                        "policy": {"type": "script", "actions": actions},
                    }
                ],
            }
        )
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        episode = trace["episodes"][0]
        self.assertEqual(episode["reason"], "step_limit")
        self.assertGreater(len(episode["steps"][0]["after"]["labels"]), 5)
        self.assertEqual(episode["steps"][1]["after"]["labels"][4:], [target])
        self.assertEqual(
            episode["steps"][2]["after"]["context"][2], target.removeprefix("Suggestion ")
        )
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 1)

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_pinned_fixture_workflows_match_and_replay_official_outcomes(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        replay = replay_miniwob(suite, trace)
        self.assertEqual((replay["episodes"], replay["successes"]), (28, 19))
        outcomes = {
            "password-blank": ("terminated", -1),
            "login-exit-dialog": ("terminated", -1),
            "food-empty": ("terminated", -1),
            "market-overpay": ("terminated", -1),
            "terminal-wrong-extension": ("terminated", -1),
            "text-shape-wrong": ("terminated", -1),
            "flight-budget": ("step_limit", 0),
            "terminal-budget": ("step_limit", 0),
            "terminal-unobserved": ("invalid_target", 0),
        }
        for episode in trace["episodes"]:
            with self.subTest(case=episode["id"]):
                self.assertEqual(
                    (episode["reason"], episode["raw_reward"]),
                    outcomes.get(episode["id"], ("terminated", 1)),
                )
