import json
import tempfile
import unittest
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_browsergym import _cutoff_trace
from test_browsergym_comparison import _reframe, _terminal_trace

from webagentbench import diagnose_browsergym_traces, write_browsergym_diagnostics_html
from webagentbench.cli import main


class BrowserGymDiagnosticsHTMLTests(unittest.TestCase):
    def test_embeds_the_shared_reset_and_each_archived_result_without_network_dependencies(self):
        baseline, candidate = _terminal_trace(accepted=True), _terminal_trace(accepted=False)
        destination = StringIO()
        receipt = write_browsergym_diagnostics_html(baseline, candidate, destination)
        report = diagnose_browsergym_traces(baseline, candidate)
        change = report["cases"][0]["first_difference"]
        html = destination.getvalue()
        self.assertEqual(receipt["diagnostics_id"], report["diagnostics_id"])
        self.assertEqual(receipt["embedded_frames"], 3)
        self.assertEqual(receipt["html_bytes"], len(html.encode("utf-8")))
        self.assertEqual(html.count("data:image/png;base64,"), 3)
        rendered = (
            (baseline, change["baseline"]["before_image_id"]),
            (baseline, change["baseline"]["after_image_id"]),
            (candidate, change["candidate"]["after_image_id"]),
        )
        for trace, image in rendered:
            self.assertIn(b64encode(trace.png(image)).decode("ascii"), html)
        css = html.split("<style>", 1)[1].split("</style>", 1)[0]
        css_hash = b64encode(sha256(css.encode("utf-8")).digest()).decode("ascii")
        self.assertIn(f"style-src 'sha256-{css_hash}'", html)
        self.assertIn("default-src 'none'; img-src data:", html)
        self.assertIn("Action changed at action 1", html)
        self.assertIn("<dt>Final status</dt><dd>Success</dd>", html)
        self.assertIn("<dt>Final status</dt><dd>Wrong action</dd>", html)
        self.assertNotIn("<script", html)

    def test_excluded_cases_and_unchanged_cases_do_not_embed_unrelated_viewports(self):
        baseline = _cutoff_trace()
        both = StringIO()
        same = write_browsergym_diagnostics_html(baseline, baseline, both, case_id="stock-cutoff")
        self.assertEqual(same["embedded_frames"], 0)
        self.assertIn("2 shared transitions", both.getvalue())
        row = baseline.to_dict()["cases"][0]
        row["reset"]["accessibility"] = []
        candidate = _reframe(baseline, baseline.suite.cases, [row])
        mismatch = StringIO()
        result = write_browsergym_diagnostics_html(baseline, candidate, mismatch)
        self.assertEqual(result["embedded_frames"], 0)
        self.assertIn("Reset changed", mismatch.getvalue())

    def test_size_failure_leaves_the_destination_untouched(self):
        baseline, candidate = _terminal_trace(accepted=True), _terminal_trace(accepted=False)
        destination = StringIO("saved output")
        with self.assertRaisesRegex(ValueError, "exceeds its byte budget"):
            write_browsergym_diagnostics_html(baseline, candidate, destination, max_bytes=64)
        self.assertEqual(destination.getvalue(), "saved output")

    def test_cli_atomically_publishes_the_selected_review_and_keeps_both_archives(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        baseline, candidate, destination = [
            root / name for name in ("a.json", "b.json", "review.html")
        ]
        _terminal_trace(accepted=True).save(baseline)
        _terminal_trace(accepted=False).save(candidate)
        arguments = ["benchmark", "browsergym-diagnostics-html", str(baseline), str(candidate)]
        with redirect_stdout(StringIO()) as output:
            main([*arguments, str(destination), "--case", "stock-limit-success"])
        self.assertEqual(json.loads(output.getvalue())["embedded_frames"], 3)
        prior = destination.read_bytes()
        old_archive = baseline.read_bytes()
        for path, flags, error in (
            (destination, ["--max-bytes", "64"], "exceeds its byte budget"),
            (baseline, [], "output must differ"),
        ):
            with redirect_stderr(StringIO()) as failure, self.assertRaises(SystemExit) as stopped:
                main([*arguments, str(path), *flags])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn(error, failure.getvalue())
        self.assertEqual(destination.read_bytes(), prior)
        self.assertEqual(baseline.read_bytes(), old_archive)
