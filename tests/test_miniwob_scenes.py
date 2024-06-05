import copy
import os
import unittest
from pathlib import Path

from agentlab import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from agentlab.miniwob import TASKS, _Frame
from agentlab.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "scene-suite.json"


class SceneFormatTests(unittest.TestCase):
    def test_labeled_fill_and_scene_assets_are_strictly_typed(self):
        action = {"type": "fill-field", "label": "Language:", "text": "English"}
        self.assertEqual(MiniWoBAction.from_dict(action).to_dict(), action)
        with self.assertRaises(ValueError):
            MiniWoBAction.from_dict({**action, "target": "#tt2"})
        suite = MiniWoBSuite.load(EXAMPLE)
        self.assertEqual(len({case.task for case in suite.cases}), 15)
        self.assertIn("common/shapes.js", suite.assets)
        self.assertIn("common/special/navigate-tree/images/treeview-default.gif", suite.assets)

    def test_shape_observation_rejects_untyped_glyph_or_missing_control(self):
        frame = {
            "labels": ["Shape 1", "Shape 2", "Shape 3"],
            "checked": [],
            "value": None,
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
            "context": ["large blue circle", "small red letter Q", "large magenta digit 6"],
        }
        spec = TASKS["click-shape"]
        self.assertEqual(_Frame.from_dict(frame, spec).to_dict(), frame)
        with self.assertRaisesRegex(ValueError, "Invalid MiniWoB SVG"):
            _Frame.from_dict({**frame, "context": [*frame["context"][:2], "red digit"]}, spec)
        with self.assertRaisesRegex(ValueError, "controls do not match"):
            _Frame.from_dict({**frame, "labels": ["Shape 1", "Shape 2"]}, spec)


@unittest.skipUnless(
    os.environ.get("AGENTLAB_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialSceneTests(unittest.TestCase):
    def test_geometry_text_and_navigation_match_real_official_episode_state(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["AGENTLAB_MINIWOB_ASSETS"])
        trace = run_miniwob(suite, assets)
        self.assertEqual(trace["metrics"]["episodes"], 18)
        self.assertEqual(trace["metrics"]["successes"], 16)
        self.assertEqual(trace["metrics"]["terminated"], 17)
        cases = {episode["id"]: episode for episode in trace["episodes"]}
        self.assertEqual(cases["count-wrong"]["raw_reward"], -1.0)
        self.assertAlmostEqual(cases["parity-partial"]["raw_reward"], 1 / 3)
        self.assertEqual(cases["parity-partial"]["reward"], 1.0)
        self.assertEqual(cases["table-budget"]["reason"], "step_limit")
        self.assertEqual(cases["table-budget"]["steps"][0]["after"]["fields"], ["Female", ""])
        self.assertEqual(cases["table"]["steps"][1]["after"]["fields"], ["Female", "English"])
        self.assertEqual(cases["grid"]["steps"][0]["action"], {"type": "click", "label": "(2,-2)"})
        self.assertEqual(cases["unicode"]["steps"][0]["action"]["label"], "取消")
        tree = cases["tree"]
        self.assertEqual(tree["steps"][0]["action"], {"type": "click", "label": "Open Michel"})
        self.assertEqual(tree["steps"][-1]["action"], {"type": "click", "label": "Choose Augus"})
        self.assertNotIn("Choose Augus", tree["initial"]["labels"])
        self.assertEqual(
            [step["after"]["context"] for step in cases["disclosure"]["steps"]],
            [["true"], ["false"]],
        )
        self.assertEqual(
            replay_miniwob(suite, trace, assets=assets, rerun=True)["run_id"], trace["run_id"]
        )

        tampered = copy.deepcopy(trace)
        table = next(episode for episode in tampered["episodes"] if episode["id"] == "table")
        table["steps"][0]["after"]["fields"][1] = "changed unselected field"
        tampered["run_id"] = fingerprint(
            {name: value for name, value in tampered.items() if name != "run_id"}
        )
        with self.assertRaisesRegex(ValueError, "requested labeled field"):
            replay_miniwob(suite, tampered)
