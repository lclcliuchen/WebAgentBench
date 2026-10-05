import unittest
from unittest.mock import Mock, patch

from webagentbench.browser import _act
from webagentbench.browser_types import _Action


class BrowserKeyActionTests(unittest.TestCase):
    def test_press_uses_the_declared_element_and_remaining_time(self):
        record = {"type": "press", "target": "reference", "value": "Enter"}
        action = _Action.from_dict(record)
        self.assertEqual(action.to_dict(), record)
        page = Mock()
        with patch("webagentbench.browser._remaining", return_value=750):
            _act(page, action, 3)
        page.get_by_test_id.assert_called_once_with("reference")
        page.get_by_test_id.return_value.press.assert_called_once_with("Enter", timeout=750)

    def test_press_rejects_modifiers_unknown_keys_and_untyped_values(self):
        for value in ("Shift+Tab", "a", "Return", "", ["Enter"], None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _Action.from_dict({"type": "press", "target": "reference", "value": value})
        with self.assertRaises(ValueError):
            _Action.from_dict({"type": "press", "target": "reference"})
