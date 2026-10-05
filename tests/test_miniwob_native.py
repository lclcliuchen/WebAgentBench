import copy
import os
import unittest
from pathlib import Path

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench.miniwob import _action_positions, _Frame
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "native-suite.json"


class NativeActionTests(unittest.TestCase):
    def test_native_actions_round_trip_and_validate_typed_targets(self):
        for action in (
            {"type": "focus", "label": "1st"},
            {"type": "select-many", "labels": ["Dominica", "Bahrain"]},
            {"type": "reorder", "source": 3, "destination": 1},
            {"type": "adjust", "label": "Slider 2", "number": -3},
        ):
            with self.subTest(action=action):
                self.assertEqual(MiniWoBAction.from_dict(action).to_dict(), action)
        for action in (
            {"type": "focus", "selector": "#tt1"},
            {"type": "select-many", "labels": ["Bahrain", "Bahrain"]},
            {"type": "select-many", "labels": "Bahrain"},
            {"type": "reorder", "source": 1, "destination": 1},
            {"type": "reorder", "source": 3, "destination": True},
            {"type": "reorder", "source": 2, "coordinates": [12, 6]},
            {"type": "adjust", "label": "Slider 2", "number": 201},
            {"type": "adjust", "label": "Slider 2", "number": 1.5},
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                MiniWoBAction.from_dict(action)

    def test_duplicate_native_option_selects_one_exact_label(self):
        frame = _Frame(("Congo", "France", "Congo"), (False, False, False), None, 0, 0, False)
        action = MiniWoBAction.from_dict({"type": "select-many", "labels": ["Congo", "France"]})
        self.assertEqual(_action_positions(frame, action), (0, 1))
        self.assertIsNone(
            _action_positions(
                frame, MiniWoBAction.from_dict({"type": "select-many", "labels": ["missing"]})
            )
        )


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialNativeTests(unittest.TestCase):
    def test_native_example_replays_actual_official_rewards_and_observations(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
        trace = run_miniwob(suite, assets)
        self.assertEqual(trace["metrics"]["episodes"], 12)
        self.assertEqual(trace["metrics"]["successes"], 10)
        self.assertEqual(trace["metrics"]["terminated"], 11)
        self.assertEqual(trace["metrics"]["truncated"], 1)
        items = {episode["id"]: episode for episode in trace["episodes"]}
        dialog = items["dialog"]
        self.assertEqual(dialog["initial"]["labels"], ["Close"])
        self.assertEqual(dialog["steps"][0]["after"]["labels"], [])
        selected = items["multi-select"]["steps"][0]["after"]
        self.assertEqual(
            {
                label
                for label, state in zip(selected["labels"], selected["checked"], strict=True)
                if state
            },
            {"Bahrain", "Dominica"},
        )
        self.assertEqual(items["focus-wrong-input"]["raw_reward"], -1.0)
        self.assertTrue(items["focus-wrong-input"]["terminated"])
        self.assertEqual(items["sort-budget"]["reason"], "step_limit")
        self.assertNotEqual(
            items["sort-budget"]["initial"]["labels"],
            items["sort-budget"]["steps"][-1]["after"]["labels"],
        )
        self.assertEqual(
            items["set-three-sliders"]["steps"][-1]["after"]["context"], ["11", "12", "11"]
        )
        self.assertEqual(items["time"]["steps"][0]["after"]["value"], "13:58")
        self.assertEqual(
            replay_miniwob(suite, trace, assets=assets, rerun=True)["run_id"], trace["run_id"]
        )

        for case, key, replacement, message in (
            ("multi-select", "checked", [False] * len(selected["labels"]), "selected options"),
            ("sort-budget", "labels", items["sort-budget"]["initial"]["labels"], "list movement"),
        ):
            tampered = copy.deepcopy(trace)
            target = next(episode for episode in tampered["episodes"] if episode["id"] == case)
            target["steps"][0]["after"][key] = replacement
            tampered["run_id"] = fingerprint(
                {name: value for name, value in tampered.items() if name != "run_id"}
            )
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, message):
                replay_miniwob(suite, tampered)
