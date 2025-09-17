import unittest
from io import StringIO

from test_miniwob_comparison import _case, _run

from agentlab import diagnose_miniwob_runs, write_miniwob_diagnostics_html


class MiniWoBDiagnosticsHtmlTests(unittest.TestCase):
    def test_renders_verified_observations_and_escapes_local_fixture_values(self):
        baseline = _run("before", _case("old<case>", 42, labels=("A", "<cell>")))
        candidate = _run("after", _case("new", 42, -1, labels=("A", "<cell>")))
        out = StringIO()
        receipt = write_miniwob_diagnostics_html(*baseline, *candidate, out, case_id="new")
        proof = diagnose_miniwob_runs(*baseline, *candidate, case_id="new", include_frames=True)
        html = out.getvalue()
        self.assertEqual(receipt["diagnostics_id"], proof["diagnostics_id"])
        self.assertEqual(receipt["html_bytes"], len(html.encode("utf-8")))
        self.assertEqual(receipt["embedded_frames"], 4)
        self.assertIn("old&lt;case&gt;", html)
        self.assertIn("&lt;cell&gt;", html)
        self.assertIn("after.raw_reward", html)
        self.assertIn("Recorded observation", html)
        self.assertNotIn("<cell>", html)

    def test_reports_excluded_resets_and_honors_the_output_byte_limit(self):
        baseline = _run("before", _case("case", 42))
        candidate = _run("after", _case("case", 42, labels=("A", "new choice")))
        out = StringIO()
        receipt = write_miniwob_diagnostics_html(*baseline, *candidate, out, case_id="case")
        self.assertEqual(receipt["embedded_frames"], 2)
        self.assertIn("Reset mismatch", out.getvalue())
        self.assertIn("initial.labels", out.getvalue())
        limited = StringIO()
        with self.assertRaisesRegex(ValueError, "byte budget"):
            write_miniwob_diagnostics_html(*baseline, *candidate, limited, max_bytes=90)
        self.assertEqual(limited.getvalue(), "")
