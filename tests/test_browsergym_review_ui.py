import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_browsergym import _FIXTURE, _cutoff_trace, _inputs

from webagentbench import (
    BrowserGymFeedback,
    BrowserGymSuite,
    run_browsergym_feedback,
    run_browsergym_suite,
    write_browsergym_review_ui,
)
from webagentbench.browsergym import _archive_document, _restore_bundle
from webagentbench.browsergym_review_ui import _script_data, _sha256_csp
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text

_PAYLOAD = re.compile(r'(<script id="review-data" type="application/json">)([^<]+)(</script>)')
_SCRIPT = re.compile(r"<script>(.*?)</script>", re.DOTALL)


def _write_page(source, path):
    with path.open("w", encoding="utf-8", newline="") as stream:
        return write_browsergym_review_ui(source, stream)


def _rewrite_payload(page, mutate, *, resign=False):
    raw = _PAYLOAD.search(page).group(2)
    payload = json.loads(raw)
    mutate(payload)
    encoded = _script_data(payload)
    output = page.replace(raw, encoded, 1)
    if resign:
        script = _SCRIPT.search(output).group(1)
        replacement = script.replace(
            sha256(raw.encode()).hexdigest(), sha256(encoded.encode()).hexdigest(), 1
        )
        output = output.replace(script, replacement, 1)
        output = output.replace(_sha256_csp(script), _sha256_csp(replacement), 1)
    return output


class BrowserGymReviewUITests(unittest.TestCase):
    def test_page_contains_only_verified_evidence_and_encodes_observation_text(self):
        bundle = _archive_document(_cutoff_trace())
        report = bundle["trace"]
        malicious_looking = "</script><button autofocus>untrusted text</button>"
        report["cases"][0]["reset"]["accessibility"][0]["name"] = malicious_looking
        report.pop("trace_id")
        report["trace_id"] = fingerprint(report)
        trace = _restore_bundle(bundle)
        stream = StringIO()
        receipt = write_browsergym_review_ui(trace, stream, case_id="stock-cutoff", step=0)
        page = stream.getvalue()
        script = _SCRIPT.search(page).group(1)
        raw = _PAYLOAD.search(page).group(2)
        payload = json.loads(raw)
        self.assertEqual(receipt["bytes"], len(page.encode("utf-8")))
        self.assertEqual(receipt["decisions"], 1)
        self.assertEqual(payload["review"]["source_trace_id"], trace.id)
        self.assertEqual(
            payload["review"]["cases"][0]["decisions"][0]["observation"]["accessibility"][0][
                "name"
            ],
            malicious_looking,
        )
        self.assertNotIn(malicious_looking, page)
        self.assertIn(sha256(raw.encode("ascii")).hexdigest(), script)
        self.assertIn(_sha256_csp(script), page)
        self.assertIn("connect-src 'none'", page)
        self.assertNotIn("unsafe-inline", page)
        self.assertNotIn("unsafe-eval", page)

    def test_cli_is_atomic_and_protects_the_source_archive(self):
        source = _cutoff_trace()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, page = root / "source.json", root / "review.html"
            source.save(archive)
            before = archive.read_bytes()
            page.write_text("existing page", encoding="ascii")
            args = ["benchmark", "browsergym-review-ui", str(archive)]
            for target, extra, message in (
                (archive, [], "output must differ"),
                (page, ["--max-bytes", "1024"], "exceeds its byte budget"),
                (page, ["--step", "1"], "requires a case ID"),
            ):
                with (
                    redirect_stderr(StringIO()) as stderr,
                    self.assertRaises(SystemExit) as failure,
                ):
                    main([*args, str(target), *extra])
                self.assertEqual(failure.exception.code, 2)
                self.assertIn(message, stderr.getvalue())
                self.assertEqual(page.read_text(encoding="ascii"), "existing page")
                self.assertEqual(archive.read_bytes(), before)
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main([*args, str(page)]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["bytes"], page.stat().st_size)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymReviewUIChromiumTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dataset, plan, _ = _inputs()
        suite = BrowserGymSuite.load(_FIXTURE / "policy-suite.json").to_dict()
        suite["cases"] = [row for row in suite["cases"] if row["id"] == "heldout-routing-script"]
        cls.source = run_browsergym_suite(dataset, plan, BrowserGymSuite.from_dict(suite))

    def test_offline_keyboard_authoring_export_stale_import_and_corrected_chromium_case(self):
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "review.html"
            _write_page(self.source, output)
            network = []
            with sync_playwright() as playwright:
                executable = Path(playwright.chromium.executable_path).resolve(strict=True)
                browser = playwright.chromium.launch(
                    executable_path=str(executable),
                    headless=True,
                    args=["--disable-gpu", "--renderer-process-limit=1"],
                )
                try:
                    context = browser.new_context(offline=True, accept_downloads=True)
                    page = context.new_page()
                    page.on(
                        "request",
                        lambda event: (
                            network.append(event.url)
                            if event.url.startswith(("http:", "https:"))
                            else None
                        ),
                    )
                    page.goto(output.as_uri())
                    page.get_by_role("status").get_by_text(
                        "Evidence verified", exact=False
                    ).wait_for()
                    step = page.get_by_role("button", name="Step 1 · confirm")
                    step.focus()
                    step.press("Enter")
                    self.assertEqual(step.get_attribute("aria-current"), "true")
                    alternative = page.get_by_label("Alternative action")
                    alternative.focus()
                    alternative.press("s")
                    self.assertEqual(alternative.input_value(), "select-east")
                    continuation = page.get_by_label("Next continuation action")
                    continuation.focus()
                    continuation.press("c")
                    self.assertEqual(continuation.input_value(), "confirm")
                    page.get_by_role("button", name="Add step").press("Enter")
                    continuation.select_option("send")
                    page.get_by_role("button", name="Add step").press("Enter")
                    reason = "The fixture requests the “east” depot."
                    note = page.get_by_label("Rationale")
                    note.focus()
                    page.keyboard.insert_text(reason)
                    page.get_by_role("button", name="Save label").press("Enter")
                    page.get_by_role("status").get_by_text("Saved label", exact=False).wait_for()
                    with page.expect_download() as exported:
                        page.get_by_role("button", name="Download labels").press("Enter")
                    labels_path = root / "labels.json"
                    exported.value.save_as(str(labels_path))
                    feedback = BrowserGymFeedback.load(labels_path)
                    self.assertEqual(
                        labels_path.read_bytes(),
                        (json_text(feedback.to_dict()) + "\n").encode("ascii"),
                    )
                    label = feedback.to_dict()["labels"][0]
                    self.assertEqual(label["rationale"], reason)
                    self.assertEqual(label["continuation"], ["confirm", "send"])
                    self.assertEqual(label["original_action"], "confirm")
                    self.assertEqual(label["step"], 1)

                    page.reload()
                    page.get_by_role("status").get_by_text(
                        "Evidence verified", exact=False
                    ).wait_for()
                    import_file = page.get_by_label("Import labels")
                    import_file.set_input_files(str(labels_path))
                    page.get_by_role("status").get_by_text(
                        "Imported 1 label", exact=False
                    ).wait_for()
                    malformed = feedback.to_dict()
                    malformed["labels"][0]["observation_id"] = "0" * 64
                    stale = root / "stale.json"
                    stale.write_text(json_text(malformed), encoding="ascii")
                    import_file.set_input_files(str(stale))
                    page.get_by_role("alert").get_by_text("stale", exact=False).wait_for()
                    self.assertTrue(page.get_by_role("button", name="Download labels").is_enabled())
                finally:
                    browser.close()
            self.assertEqual(network, [])
            result = run_browsergym_feedback(self.source, feedback)
            self.assertEqual(result.to_dict()["corrections"][0]["final_reward"], 1.0)
            self.assertEqual(
                [step["action"] for step in result.corrected.to_dict()["cases"][0]["steps"]],
                ["select-west", "select-east", "confirm", "send"],
            )

    def test_changed_payload_and_png_disable_authoring_before_any_label_can_save(self):
        from playwright.sync_api import sync_playwright

        stream = StringIO()
        write_browsergym_review_ui(self.source, stream)
        source_page = stream.getvalue()

        def mutation(payload):
            first = next(iter(payload["pngs"]))
            payload["pngs"][first] = "AA=="

        with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=str(Path(playwright.chromium.executable_path).resolve(strict=True)),
                headless=True,
                args=["--disable-gpu", "--renderer-process-limit=1"],
            )
            try:
                page = browser.new_context(offline=True).new_page()
                for resign, expected in (
                    (False, "review did not pass"),
                    (True, "screenshot did not pass"),
                ):
                    with self.subTest(resign=resign):
                        path = Path(temp) / f"modified-{resign}.html"
                        path.write_text(
                            _rewrite_payload(source_page, mutation, resign=resign), encoding="utf-8"
                        )
                        page.goto(path.as_uri())
                        page.get_by_role("alert").get_by_text(expected, exact=False).wait_for()
                        self.assertFalse(page.get_by_role("main").is_visible())
                        self.assertFalse(
                            page.get_by_role("button", name="Download labels").is_visible()
                        )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
