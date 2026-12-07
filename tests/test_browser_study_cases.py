import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_browser_study_analysis import _dataset, _fake_browser, _member

from webagentbench import (
    BrowserStudy,
    BrowserStudyArchive,
    BrowserStudyStore,
    browser_study_cases,
    verify_browser_study_cases,
    write_browser_study_archive,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


class BrowserStudyCaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / "study"
        dataset = _dataset("case accounting", 4)
        runs = [
            _member("reference", 2, dataset, {1: 1, 2: 0, 3: "timeout"}),
            _member("changed", 3, dataset, {1: "failed", 4: 1}),
        ]
        study = BrowserStudy.from_runs("case outcomes", runs)
        self.store = self.enterContext(BrowserStudyStore(self.directory, create=True))
        self.assertTrue(self.store.initialize(study))
        self.store.prepare()

    def _run(self, *, limit=None):
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            self.store.run(limit=limit)

    def test_case_report_preserves_outcome_and_denominator_details(self):
        self._run()
        report = browser_study_cases(self.store)
        totals = report["totals"]
        self.assertEqual(
            [totals[key] for key in ("case_slots", "planned", "attempted", "graded", "passed")],
            [8, 5, 5, 3, 2],
        )
        self.assertEqual(totals["completed_actions"], 3)
        self.assertEqual(
            totals["statuses"],
            {"failed": 1, "incorrect": 1, "not_planned": 3, "passed": 2, "timeout": 1},
        )
        self.assertEqual(
            totals["errors"],
            [
                {"error": "browser_error", "stage": "navigation", "count": 1},
                {"error": "timeout", "stage": "action", "count": 1},
            ],
        )
        rows = {(row["variant"], row["case_id"]): row for row in report["cases"]}
        self.assertEqual(rows["reference", "case-2"]["grade"], "incorrect")
        self.assertIsNone(rows["reference", "case-3"]["grade"])
        self.assertIsNone(rows["reference", "case-4"]["completed_actions"])
        self.assertEqual(rows["changed", "case-1"]["completed_actions"], 0)
        for row in rows.values():
            self.assertTrue(row["member_id"])
            self.assertTrue(row["plan_id"])
            self.assertEqual(row["browser_version"], "fixed-chromium")
            self.assertNotIn("value", row)
        self.assertEqual(sum(item["counts"]["attempted"] for item in report["groups"]), 5)
        cached = browser_study_cases(self.store)
        self.assertEqual(cached, report)
        cached["totals"]["attempted"] = 99
        self.assertEqual(browser_study_cases(self.store)["totals"]["attempted"], 5)

    def test_archived_snapshot_and_verification_remain_exact(self):
        self._run(limit=1)
        first = browser_study_cases(self.store)
        self.assertEqual(first["totals"]["attempted"], 1)
        self.assertEqual(first["totals"]["statuses"]["missing"], 4)
        archive_path = self.root / "partial.zip"
        write_browser_study_archive(self.directory, archive_path, allow_partial=True)
        archive = BrowserStudyArchive.load(archive_path)
        self.assertEqual(browser_study_cases(archive), first)
        self._run()
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browser_study_cases(self.store, first)
        self.assertEqual(
            verify_browser_study_cases(archive, first)["case_report_id"], first["case_report_id"]
        )
        first["totals"]["attempted"] = 2
        first["case_report_id"] = fingerprint(
            {key: value for key, value in first.items() if key != "case_report_id"}
        )
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browser_study_cases(archive, first)

    def test_filters_and_cli_close_over_the_saved_report(self):
        self._run()
        for options, error in (
            ({"seed": True}, "Study seeds"),
            ({"variant": "unavailable", "seed": 3}, "select no members"),
            ({"variant": "!"}, "Variant names"),
        ):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, error):
                browser_study_cases(self.store, **options)
        with (
            patch("webagentbench.browser_study_cases._MAX_ANALYSIS_BYTES", 50),
            self.assertRaisesRegex(ValueError, "exceeds the size limit"),
        ):
            browser_study_cases(self.store)
        with self.assertRaisesRegex(ValueError, "Expected a browser study case report"):
            verify_browser_study_cases(self.store, {})
        command = ["benchmark", "study", "case-report", str(self.directory)]
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main([*command, "--variant", "reference", "--seed", "2"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report, browser_study_cases(self.store, variant="reference", seed=2))
        self.assertEqual(report["totals"]["attempted"], 3)
        path = self.root / "cases.json"
        path.write_text(json_text(report), encoding="utf-8")
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(
                main(["benchmark", "study", "verify-case-report", str(self.directory), str(path)]),
                0,
            )
        self.assertEqual(json.loads(output.getvalue())["case_report_id"], report["case_report_id"])
