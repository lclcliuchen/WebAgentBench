import copy
import os
import unittest
from math import ceil, cos, sin, tau
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_canvas import _polygon_sides
from webagentbench._miniwob_views import _read_context, _read_labels
from webagentbench.browser import _TaskError
from webagentbench.miniwob import (
    _FIXED_DEPENDENCIES,
    TASKS,
    _act,
    _episode_summary,
    _Frame,
    _report,
)
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "exploration-suite.json"
RUNTIME = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}


def _single(case_id):
    example = MiniWoBSuite.load(EXAMPLE).to_dict()
    case = next(item for item in example["cases"] if item["id"] == case_id)
    return MiniWoBSuite.from_dict({**example, "cases": [case]})


def _digest(trace):
    return fingerprint({key: item for key, item in trace.items() if key != "run_id"})


def _observation(labels=(), **values):
    return {
        "labels": list(labels),
        "checked": [],
        "value": None,
        "reward": 0.0,
        "raw_reward": 0.0,
        "terminated": False,
        **values,
    }


def _terminal(frame):
    return {**frame, "reward": 1.0, "raw_reward": 1.0, "terminated": True}


def _record(suite, goal, initial, steps, reason="terminated"):
    return _report(suite, RUNTIME, [_episode_summary(suite.cases[0], goal, initial, steps, reason)])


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

    def test_regular_polygon_count_is_invariant_under_rasterized_rotation(self):
        for sides in range(3, 8):
            for degrees in range(0, 180, 11):
                phase = degrees * tau / 360
                angles = [phase + index * tau / sides for index in range(sides)]
                corners = [(75.25 + 35 * cos(angle), 50.5 + 35 * sin(angle)) for angle in angles]
                edges = list(zip(corners, corners[1:] + corners[:1], strict=True))
                rows = []
                for y in range(100):
                    crossings = [
                        x1 + (x2 - x1) * (y - y1) / (y2 - y1)
                        for (x1, y1), (x2, y2) in edges
                        if min(y1, y2) <= y < max(y1, y2)
                    ]
                    if crossings:
                        rows.append((y, int(min(crossings)), ceil(max(crossings))))
                with self.subTest(sides=sides, degrees=degrees):
                    self.assertEqual(_polygon_sides(rows), sides)

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_official_rotated_triangle_retains_correct_and_wrong_raw_rewards(self):
        document = _single("count-sides").to_dict()
        case = {**document["cases"][0], "seed": 92821}
        wrong = {"type": "script", "actions": [{"type": "click", "label": "4"}]}
        document["cases"] = [case, {**case, "id": "count-sides-wrong", "policy": wrong}]
        suite = MiniWoBSuite.from_dict(document)
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        correct, incorrect = trace["episodes"]
        self.assertEqual(correct["initial"]["context"], ["3"])
        self.assertEqual(correct["steps"][0]["action"], {"type": "click", "label": "3"})
        self.assertEqual((correct["raw_reward"], incorrect["raw_reward"]), (1, -1))
        self.assertEqual(replay_miniwob(suite, trace)["successes"], 1)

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

    def test_observations_reject_data_outside_the_declared_widgets(self):
        sliders = _observation(
            TASKS["form-sequence"].fixed_labels, checked=[False] * 4, context=["1"]
        )
        fields = _observation(
            TASKS["form-sequence-2"].fixed_labels, checked=[False] * 6, fields=[""] * 6
        )
        icons = _observation(("Menu", "Save"), context=["ui-icon-disk", "Save:ui-icon-disk"])
        cases = (
            ("form-sequence", sliders, {"checked": [True, False, False, False]}, "selection group"),
            ("form-sequence", sliders, {"context": ["201"]}, "slider observation"),
            ("form-sequence-2", fields, {"fields": [""] * 3}, "field values"),
            ("form-sequence-2", fields, {"fields": ["6", "", "", "", "", ""]}, "input group"),
            ("click-menu-2", icons, {"context": ["unexpected"]}, "prompt icon"),
            (
                "click-menu-2",
                icons,
                {"context": ["ui-icon-disk", "Open:ui-icon-folder"]},
                "icon menu observation",
            ),
            (
                "count-sides",
                _observation(("3", "4"), context=["3"]),
                {"context": ["8"]},
                "side count",
            ),
            (
                "visual-addition",
                _observation(value="", context=["2", "10"]),
                {"context": ["0", "10"]},
                "visible blocks",
            ),
            (
                "ascending-numbers",
                _observation(("Tile 20 50",), context=[]),
                {"labels": ["Tile 20 50"] * 2},
                "tile position",
            ),
        )
        for task, initial, changes, message in cases:
            with self.subTest(task=task, changes=changes):
                spec = TASKS[task]
                self.assertEqual(_Frame.from_dict(initial, spec).to_dict(), initial)
                with self.assertRaisesRegex(ValueError, message):
                    _Frame.from_dict({**initial, **changes}, spec)

    def test_replay_rejects_a_calendar_jump_or_wrong_selected_date(self):
        suite = _single("calendar-short")
        initial = _observation(("Date picker",), value="", context=[])
        december = _observation(
            ("Date picker", "Previous month", "Day 25"), value="", context=["December 2016"]
        )
        november = _observation(
            ("Date picker", "Next month", "Day 25"), value="", context=["November 2016"]
        )
        selected = {**initial, "value": "11/25/2016"}
        trace = _record(
            suite,
            "Select 11/25/2016 as the date and hit submit.",
            initial,
            [
                {"action": {"type": "click", "label": "Date picker"}, "after": december},
                {"action": {"type": "click", "label": "Previous month"}, "after": november},
                {"action": {"type": "click", "label": "Day 25"}, "after": selected},
                {"action": {"type": "submit"}, "after": _terminal(selected)},
            ],
        )
        self.assertEqual(replay_miniwob(suite, trace)["successes"], 1)
        for position, field, bad_value, message in (
            (1, "context", ["October 2016"], "move by the requested month"),
            (2, "value", "11/24/2016", "selected date"),
            (2, "value", "12/25/2016", "outside the observed calendar page"),
        ):
            with self.subTest(value=bad_value):
                tampered = copy.deepcopy(trace)
                tampered["episodes"][0]["steps"][position]["after"][field] = bad_value
                tampered["run_id"] = _digest(tampered)
                with self.assertRaisesRegex(ValueError, message):
                    replay_miniwob(suite, tampered)

    def test_menu_replay_cannot_retarget_the_prompt_icon(self):
        suite = _single("menu-icon")
        initial = _observation(("Menu",), context=["ui-icon-stop"])
        opened = _observation(("Menu", "Playback"), context=["ui-icon-stop"])
        submenu = _observation(
            ("Menu", "Playback", "Stop"), context=["ui-icon-stop", "Stop:ui-icon-stop"]
        )
        trace = _record(
            suite,
            'Click the "Menu" button, and then find and click on the item with the "ui-icon-stop" icon.',
            initial,
            [
                {"action": {"type": "click", "label": "Menu"}, "after": opened},
                {"action": {"type": "hover", "label": "Playback"}, "after": submenu},
                {"action": {"type": "click", "label": "Stop"}, "after": _terminal(submenu)},
            ],
        )
        self.assertEqual(replay_miniwob(suite, trace)["successes"], 1)
        opened["context"] = ["ui-icon-play"]
        trace["run_id"] = _digest(trace)
        with self.assertRaisesRegex(ValueError, "changed its prompt icon"):
            replay_miniwob(suite, trace)

    def test_replay_distinguishes_a_missing_target_from_a_claimed_terminal(self):
        document = _single("calendar-short").to_dict()
        case = document["cases"][0]
        case["policy"] = {"type": "script", "actions": [{"type": "click", "label": "Day 25"}]}
        suite = MiniWoBSuite.from_dict(document)
        goal = "Select 11/25/2016 as the date and hit submit."
        closed = _observation(("Date picker",), value="", context=[])
        trace = _record(suite, goal, closed, [], "invalid_target")
        result = replay_miniwob(suite, trace)
        self.assertEqual((result["episodes"], result["successes"]), (1, 0))
        opened = _observation(("Date picker", "Day 25"), value="", context=["November 2016"])
        false_failure = _record(suite, goal, opened, [], "invalid_target")
        with self.assertRaisesRegex(ValueError, "terminal record"):
            replay_miniwob(suite, false_failure)

    def test_tiles_keep_their_rendered_position_without_reading_hidden_numbers(self):
        spec = TASKS["ascending-numbers"]
        text_selector = Mock()
        visible = Mock()
        visible.and_.return_value.count.return_value = 1
        visible.bounding_box.return_value = {"x": 45.1, "y": 71.2}
        visible.text_content.return_value = "1"
        rect = Mock()
        rect.and_.return_value.count.return_value = 0
        rect.get_attribute.side_effect = lambda name, **_: {"x": "40.1", "y": "21.2"}[name]
        controls = Mock()
        controls.all.return_value = [visible]
        page = Mock()
        page.locator.side_effect = {spec.labels: controls, "text": text_selector}.__getitem__
        deadline = monotonic() + 1
        self.assertEqual(_read_labels(page, spec, deadline), ["Tile 45 71"])
        self.assertEqual(_read_context(page, spec, deadline), ["Tile 45 71:1"])
        controls.all.return_value = [rect]
        self.assertEqual(_read_labels(page, spec, deadline), ["Tile 45 71"])
        self.assertEqual(_read_context(page, spec, deadline), [])
        rect.text_content.assert_not_called()
        controls.all.return_value = [visible]
        visible.bounding_box.return_value = None
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _read_labels(page, spec, deadline)

    def test_menu_reads_visible_leaf_icons_while_ignoring_disclosure_carets(self):
        spec = TASKS["click-menu-2"]

        def menu_item(label, *classes):
            item = Mock()
            item.inner_text.return_value = label
            icons = [Mock() for _ in classes]
            for icon, value in zip(icons, classes, strict=True):
                icon.get_attribute.return_value = value
            item.locator.return_value.all.return_value = icons
            return item

        region = Mock()
        region.all.return_value = [
            menu_item("Playback", "ui-icon ui-icon-caret-1-e"),
            menu_item("Stop", "ui-icon ui-icon-stop"),
        ]
        page = Mock()
        page.locator.side_effect = {
            spec.context: region,
            "#query": menu_item("", "ui-icon ui-icon-stop"),
        }.__getitem__
        self.assertEqual(
            _read_context(page, spec, monotonic() + 1), ["ui-icon-stop", "Stop:ui-icon-stop"]
        )

    def test_compound_actions_route_to_their_own_locator_groups(self):
        task = TASKS["form-sequence-2"]
        frame = _Frame.from_dict(
            _observation(task.fixed_labels, checked=[False] * 6, fields=[""] * 6), task
        )
        instance = SimpleNamespace(url="https://fixture.invalid/miniwob/form-sequence-2.html")
        page, controls, fields, radios = (Mock() for _ in range(4))
        page.url = instance.url
        controls.count.return_value = 6
        fields.count.return_value = 3
        radios.count.return_value = 3
        page.locator.side_effect = {
            task.labels: controls,
            task.fields: fields,
            task.checks: radios,
        }.__getitem__
        fill = MiniWoBAction.from_dict({"type": "fill-field", "label": "Text 3rd", "text": "12"})
        check = MiniWoBAction.from_dict({"type": "check", "label": "Radio 2nd"})
        _act(page, instance, task, fill, frame, monotonic() + 1, TimeoutError)
        fields.nth.assert_called_once_with(2)
        self.assertEqual(fields.nth.return_value.fill.call_args.args, ("12",))
        _act(page, instance, task, check, frame, monotonic() + 1, TimeoutError)
        radios.nth.assert_called_once_with(1)
        radios.nth.return_value.check.assert_called_once()
        fields.count.return_value = 2
        fields.nth.reset_mock()
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _act(page, instance, task, fill, frame, monotonic() + 1, TimeoutError)
        fields.nth.assert_not_called()

    def test_hover_routes_to_the_visible_branch_and_waits_for_its_submenu(self):
        task = TASKS["click-menu"]
        frame = _Frame.from_dict(_observation(("Leaf", "Branch")), task)
        instance = SimpleNamespace(url="https://fixture.invalid/miniwob/click-menu.html")
        page = Mock()
        page.url = instance.url
        controls = page.locator.return_value
        controls.count.return_value = 2
        controls.all_inner_texts.return_value = ["Leaf", "Branch"]
        branch = controls.nth.return_value
        submenu = branch.locator.return_value
        submenu.count.return_value = 1
        action = MiniWoBAction.from_dict({"type": "hover", "label": "Branch"})
        _act(page, instance, task, action, frame, monotonic() + 1, TimeoutError)
        controls.nth.assert_called_once_with(1)
        branch.hover.assert_called_once()
        submenu.wait_for.assert_called_once()
        self.assertEqual(submenu.wait_for.call_args.kwargs["state"], "visible")
        branch.click.assert_not_called()


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialExplorationTests(unittest.TestCase):
    def test_native_exploration_records_real_rewards_and_deterministic_steps(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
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
