import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_miniwob_comparison import _case, _run

from webagentbench import diagnose_miniwob_runs, write_miniwob_diagnostics_html
from webagentbench.cli import main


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
        self.assertEqual(receipt["html_sha256"], sha256(html.encode("utf-8")).hexdigest())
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

    def test_cli_publishes_a_verified_review_without_overwriting_source_evidence(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        original = _run("baseline", _case("case", 42))
        updated = _run("candidate", _case("case", 42, -1))
        inputs = []
        for label, (suite, trace) in (("before", original), ("after", updated)):
            suite_path = root / f"{label}-suite.json"
            trace_path = root / f"{label}-trace.json"
            suite_path.write_text(json.dumps(suite.to_dict()))
            trace_path.write_text(json.dumps(trace))
            inputs.extend((str(suite_path), str(trace_path)))
        argv = ["benchmark", "miniwob-diagnostics-html", *inputs]
        output = root / "trajectory-review.html"
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main([*argv, str(output), "--case", "case"]), 0)
        receipt = json.loads(stdout.getvalue())
        retained = output.read_bytes()
        self.assertEqual(receipt["html_sha256"], sha256(retained).hexdigest())
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as rejected:
            main([*argv, inputs[1]])
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("output must differ from its inputs", stderr.getvalue())
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main([*argv, str(output), "--max-bytes", "20"])
        self.assertEqual(output.read_bytes(), retained)
