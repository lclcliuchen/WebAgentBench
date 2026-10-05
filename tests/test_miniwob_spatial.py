import copy
import os
import unittest
from pathlib import Path

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_spatial import _angle_reference
from webagentbench.miniwob import (
    _FIXED_DEPENDENCIES,
    TASKS,
    _episode_summary,
    _Frame,
    _report,
)
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "spatial-suite.json"
RUNTIME = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}


def _suite(identifier, **changes):
    document = MiniWoBSuite.load(EXAMPLE).to_dict()
    case = next(item for item in document["cases"] if item["id"] == identifier)
    return MiniWoBSuite.from_dict({**document, "cases": [{**case, **changes}]})


def _frame(labels=(), **values):
    return {
        "labels": list(labels),
        "checked": [],
        "value": None,
        "reward": 0.0,
        "raw_reward": 0.0,
        "terminated": False,
        **values,
    }


def _trace(suite, goal, initial, action, after):
    steps = [{"action": action, "after": after}]
    return _report(
        suite, RUNTIME, [_episode_summary(suite.cases[0], goal, initial, steps, "step_limit")]
    )


def _reseal(trace):
    trace["run_id"] = fingerprint({key: value for key, value in trace.items() if key != "run_id"})


class SpatialMiniWoBTests(unittest.TestCase):
    def test_angle_reference_stays_above_the_overlapping_submit_button(self):
        task = "bisect-angle"
        observation = _Frame.from_dict(_frame(context=["132,39", "36,56", "121,105"]), TASKS[task])
        action = _angle_reference(task, "Bisect the displayed angle.", observation)
        self.assertEqual(action["type"], "mark")
        self.assertLess(action["y"], 128)

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_occluded_angle_and_radial_targets_keep_official_outcomes(self):
        cases = []
        for task, seed, wrong in (
            ("bisect-angle", 81173, [{"type": "mark", "x": 145, "y": 5}, {"type": "submit"}]),
            (
                "click-pie",
                1729,
                [{"type": "click", "label": "Pie menu"}, {"type": "click", "label": "K"}],
            ),
            (
                "click-pie-nodelay",
                1729,
                [{"type": "click", "label": "Pie menu"}, {"type": "click", "label": "K"}],
            ),
        ):
            case = {"task": task, "seed": seed, "max_actions": 2, "timeout_ms": 12000}
            cases.extend(
                (
                    {**case, "id": task, "policy": {"type": "reference"}},
                    {**case, "id": f"{task}-wrong", "policy": {"type": "script", "actions": wrong}},
                )
            )
        suite = MiniWoBSuite.from_dict(
            {"schema_version": 1, "name": "visible targets", "cases": cases}
        )
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        for episode in trace["episodes"]:
            with self.subTest(case=episode["id"]):
                self.assertEqual(episode["reason"], "terminated")
                if episode["id"].endswith("-wrong"):
                    self.assertEqual(episode["raw_reward"], -1)
                else:
                    self.assertGreater(episode["raw_reward"], 0.99)
        self.assertEqual(replay_miniwob(suite, trace)["successes"], 3)

    def test_pointer_actions_are_bounded_and_task_specific(self):
        place = {"type": "place", "label": "Shape 1", "x": 44, "y": 100}
        stroke = {"type": "stroke", "points": [[2, 2], [148, 108]]}
        for action in (place, stroke):
            self.assertEqual(MiniWoBAction.from_dict(action).to_dict(), action)
        for action in (
            {**place, "x": True},
            {**place, "y": 128},
            {**place, "selector": "#other"},
            {**stroke, "points": [[2, 2]]},
            {**stroke, "points": [[2, 2], [2, 2]]},
            {**stroke, "points": [[2, 2]] * 38},
            {**stroke, "points": [[2, 2], [149, 20]]},
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                MiniWoBAction.from_dict(action)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            _suite("stroke-line", policy={"type": "script", "actions": [place]})
        with self.assertRaisesRegex(ValueError, "hexadecimal"):
            _suite(
                "color-name",
                policy={"type": "script", "actions": [{"type": "fill", "text": "blue"}]},
            )

    def test_drawing_replay_rejects_an_unrequested_path_endpoint(self):
        suite = _suite("stroke-wrong", max_actions=1)
        stroke = suite.to_dict()["cases"][0]["policy"]["actions"][0]
        initial = _frame(context=["129.3377,34.5050"])
        after = _frame(context=[initial["context"][0], "M25,25L44,25L63,25:25,25,38,0"])
        trace = _trace(suite, "Draw a circle around the marker.", initial, stroke, after)
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 1)
        trace["episodes"][0]["steps"][0]["after"]["context"][1] = "M25,25L44,25L62,25:25,25,37,0"
        _reseal(trace)
        with self.assertRaisesRegex(ValueError, "requested stroke"):
            replay_miniwob(suite, trace)

    def test_placement_replay_requires_only_the_requested_shape_to_move(self):
        action = {"type": "place", "label": "Shape 1", "x": 40, "y": 50}
        suite = _suite(
            "shapes-one-box", max_actions=1, policy={"type": "script", "actions": [action]}
        )
        labels = [f"Shape {i}" for i in range(1, 5)]
        shapes = [
            "circle:red:10,10,18,18",
            "rect:black:42,4,18,18",
            "polygon:blue:10,50,18,18",
            "rect:green:90,22,18,18",
        ]
        initial = _frame(labels, context=[*shapes, "box:20,25,80,45"])
        after = _frame(labels, context=["circle:red:31,41,18,18", *initial["context"][1:]])
        trace = _trace(suite, "Drag all circles into the black box.", initial, action, after)
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 1)
        for index, forged in (
            (0, "circle:red:32,43,18,18"),
            (1, "rect:black:43,4,18,18"),
            (4, "box:21,25,80,45"),
        ):
            forged_trace = copy.deepcopy(trace)
            forged_trace["episodes"][0]["steps"][0]["after"]["context"][index] = forged
            _reseal(forged_trace)
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "requested shape"):
                replay_miniwob(suite, forged_trace)

    def test_replay_requires_a_real_board_mark_and_legal_opponent_response(self):
        suite = _suite("board-draw", max_actions=1)
        labels = TASKS["tic-tac-toe"].fixed_labels
        start = ["O", "", "", "", "", "", "", "", ""]
        board = ["O", "", "O", "", "X", "", "", "", ""]
        action = {"type": "click", "label": "Cell 5"}
        trace = _trace(
            suite,
            "Playing as 'X', win a game of tic-tac-toe.",
            _frame(labels, context=start),
            action,
            _frame(labels, context=board),
        )
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 1)
        forged = ["", "O", "O", "", "X", "", "", "", ""]
        trace["episodes"][0]["steps"][0]["after"]["context"] = forged
        _reseal(trace)
        with self.assertRaisesRegex(ValueError, "opponent move"):
            replay_miniwob(suite, trace)

    def test_archive_rejects_fabricated_widget_observations(self):
        cases = (
            ("click-pie", _frame(("Pie menu", "A", "A", "B", "C")), "radial menu"),
            (
                "form-sequence-3",
                _frame(("Dropdown", "Yes", "No", "Maybe"), context=["other"]),
                "dropdown",
            ),
            ("use-colorwheel-2", _frame(value="AB2567", context=["pale blue"]), "color swatch"),
            ("draw-line", _frame(context=["145,115"]), "drawing anchor"),
        )
        for task, observation, reason in cases:
            with self.subTest(task=task), self.assertRaisesRegex(ValueError, reason):
                _Frame.from_dict(observation, TASKS[task])

    @unittest.skipUnless(
        os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB assets unavailable"
    )
    def test_spatial_example_preserves_official_rewards_and_typed_replay(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        trace = run_miniwob(suite, Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"]))
        episodes = {episode["id"]: episode for episode in trace["episodes"]}
        self.assertEqual(replay_miniwob(suite, trace)["episodes"], 19)
        self.assertEqual(episodes.pop("board-draw")["raw_reward"], -0.5)
        self.assertEqual(episodes.pop("stroke-wrong")["raw_reward"], -0.25)
        self.assertEqual(episodes.pop("calendar-budget")["reason"], "step_limit")
        for identifier, episode in episodes.items():
            with self.subTest(case=identifier):
                self.assertEqual(episode["reason"], "terminated")
                self.assertEqual(episode["reward"], 1.0)
        grid = episodes["grid"]["steps"][0]
        self.assertEqual(grid["action"], {"type": "reorder", "source": 6, "destination": 2})
        self.assertEqual(grid["after"]["labels"][2], episodes["grid"]["initial"]["labels"][6])
        self.assertEqual(len(episodes["shapes-two-boxes"]["steps"]), 6)
