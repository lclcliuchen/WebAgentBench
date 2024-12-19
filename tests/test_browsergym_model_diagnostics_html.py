import re
import unittest
from base64 import b64decode, b64encode
from dataclasses import replace
from hashlib import sha256
from io import StringIO

from test_browsergym_model_comparison import _model_run_fixture, _suite_cases

from agentlab import write_browsergym_model_diagnostics_html


class BrowserGymModelDiagnosticsHTMLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archives = _suite_cases("baseline")
        cls.baseline = _model_run_fixture("baseline", *archives)
        cls.candidate = _model_run_fixture("candidate", *archives)

    def test_selected_case_renders_the_verified_shared_reset_and_two_transitions(self):
        output = StringIO()
        receipt = write_browsergym_model_diagnostics_html(
            self.baseline, self.candidate, output, case_id="shipment-121"
        )
        data = output.getvalue()
        self.assertEqual(receipt["embedded_frames"], 3)
        self.assertEqual(receipt["html_bytes"], len(data.encode("utf-8")))
        self.assertIn("Action changed at decision 1", data)
        self.assertIn("Shared viewport before the decision", data)
        self.assertNotIn("shipment-122", data)
        images = re.findall(r'src="data:image/png;base64,([^"]+)"', data)
        baseline, candidate = (
            run.trace.to_dict()["cases"][0] for run in (self.baseline, self.candidate)
        )
        expected = [
            baseline["reset"]["image_id"],
            baseline["steps"][0]["observation"]["image_id"],
            candidate["steps"][0]["observation"]["image_id"],
        ]
        self.assertEqual([sha256(b64decode(image)).hexdigest() for image in images], expected)

    def test_protects_the_offline_page_and_does_not_emit_over_budget_documents(self):
        name = "</style><script>throw Error()</script>"
        candidate = replace(self.candidate, model_id=name)
        output = StringIO()
        write_browsergym_model_diagnostics_html(self.baseline, candidate, output)
        html = output.getvalue()
        self.assertIn("&lt;/style&gt;&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertIn("default-src 'none'", html)
        css = re.search(r"<style>(.*?)</style>", html, re.DOTALL).group(1)
        checksum = b64encode(sha256(css.encode("utf-8")).digest()).decode("ascii")
        self.assertIn(f"style-src 'sha256-{checksum}'", html)
        limited = StringIO()
        with self.assertRaisesRegex(ValueError, "exceeds its byte budget"):
            write_browsergym_model_diagnostics_html(
                self.baseline, candidate, limited, max_bytes=128
            )
        self.assertEqual(limited.getvalue(), "")

    def test_equal_behavior_uses_compact_case_rows(self):
        output = StringIO()
        receipt = write_browsergym_model_diagnostics_html(self.baseline, self.baseline, output)
        self.assertEqual((receipt["cases"], receipt["embedded_frames"]), (4, 0))
        self.assertIn("shipment-123", output.getvalue())
        self.assertIn("1 shared decision", output.getvalue())
