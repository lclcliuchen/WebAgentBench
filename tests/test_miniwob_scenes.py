import copy
import os
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench._miniwob_views import _read_context, _read_labels
from webagentbench.browser import _TaskError
from webagentbench.miniwob import TASKS, _Frame
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "scene-suite.json"


def _control(tag, *, text="", **attributes):
    locator = Mock()
    locator.and_.side_effect = lambda selector: Mock(count=Mock(return_value=tag == selector))
    locator.get_attribute.side_effect = lambda key, *, timeout: attributes[key]
    locator.text_content.return_value = text
    locator.inner_text.return_value = text
    return locator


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

    def test_svg_observation_keeps_order_and_geometry_at_the_size_threshold(self):
        spec = TASKS["click-shape"]
        nodes = [
            _control("circle", fill="blue", r="10"),
            _control("rect", fill="red", width="19.9"),
            _control("polygon", fill="green", points="-6,4 14,6 3,9"),
            _control("text", text="8", fill="magenta", **{"font-size": "19px"}),
            _control("text", text="Q", fill="black", **{"font-size": "20"}),
        ]
        controls = Mock()
        controls.all.return_value = nodes
        page = Mock()
        page.locator.side_effect = lambda selector: (
            controls if selector == spec.context else selector
        )
        self.assertEqual(
            _read_context(page, spec, monotonic() + 1),
            [
                "large blue circle",
                "small red rectangle",
                "large green triangle",
                "small magenta digit 8",
                "large black letter Q",
            ],
        )

    def test_tree_controls_distinguish_navigation_from_terminal_selection(self):
        spec = TASKS["navigate-tree"]
        branch = _control(".expandable-hitarea")
        branch.locator.return_value.inner_text.return_value = "Utilities"
        terminal = _control("span", text="Settings")
        controls = Mock()
        controls.all.return_value = [branch, terminal]
        page = Mock()
        page.locator.side_effect = lambda selector: (
            controls if selector == spec.labels else selector
        )
        self.assertEqual(
            _read_labels(page, spec, monotonic() + 1), ["Open Utilities", "Choose Settings"]
        )
        branch.locator.assert_called_once_with("xpath=following-sibling::span[1]")
        self.assertEqual(_read_labels(page, TASKS["simple-algebra"], monotonic() + 1), [])

    def test_fixed_labels_reject_changed_controls(self):
        spec = TASKS["focus-text-2"]
        page = Mock()
        page.locator.return_value.count.return_value = 2
        with self.assertRaisesRegex(_TaskError, "changed_controls"):
            _read_labels(page, spec, monotonic() + 1)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialSceneTests(unittest.TestCase):
    def test_geometry_text_and_navigation_match_real_official_episode_state(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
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
