import json
import re
import tempfile
import unittest
from base64 import b64decode, b64encode
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_browsergym_model_comparison import _model_run_fixture, _suite_cases

from webagentbench import write_browsergym_model_diagnostics_html
from webagentbench.cli import main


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

    def test_cli_publishes_a_selected_case_only_after_successful_rendering(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        left, right, output = (
            directory / name for name in ("left.json", "right.json", "view.html")
        )
        self.baseline.save(left)
        self.candidate.save(right)
        args = ["benchmark", "browsergym-model-diagnostics-html", str(left), str(right)]
        output.write_text("existing review")
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            main([*args, str(output), "--max-bytes", "128"])
        self.assertIn("exceeds its byte budget", error.getvalue())
        self.assertEqual(output.read_text(), "existing review")
        original = left.read_bytes()
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            main([*args, str(left)])
        self.assertIn("output must differ", error.getvalue())
        self.assertEqual(left.read_bytes(), original)
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main([*args, str(output), "--case", "shipment-121"]), 0)
        receipt = json.loads(stdout.getvalue())
        self.assertEqual(receipt["html_bytes"], output.stat().st_size)
        self.assertEqual(receipt["embedded_frames"], 3)
