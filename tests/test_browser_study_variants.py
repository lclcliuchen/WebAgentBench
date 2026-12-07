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
    compare_browser_variants,
    verify_browser_variants,
    write_browser_study_archive,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


class BrowserVariantComparisonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "study"

    def _run(self, runs, *, baseline="reference", limit=None):
        study = BrowserStudy.from_runs("variant comparison", runs, baseline=baseline)
        with (
            BrowserStudyStore(self.path, create=True) as store,
            patch("webagentbench.browser_store._open_chromium", _fake_browser),
        ):
            self.assertTrue(store.initialize(study))
            store.prepare()
            store.run(limit=limit)

    def test_common_slots_control_rank_and_holm_adjustment(self):
        dataset = _dataset("shared", 2)
        runs = []
        for seed in range(1, 9):
            arms = {
                "reference": {1: 0, 2: 1},
                "steady": {1: 1, 2: 0},
                "equal": {1: 1, 2: 1},
                "partial": {1: int(seed <= 6), 2: "timeout"},
            }
            runs.extend(_member(name, seed, dataset, values) for name, values in arms.items())
        self._run(runs)
        with BrowserStudyStore(self.path, readonly=True) as store:
            report = compare_browser_variants(store, ["steady", "partial", "equal"], details=True)
            reordered = compare_browser_variants(
                store, ["equal", "partial", "steady"], details=True
            )
            self.assertEqual(report, reordered)
            diagnostic = compare_browser_variants(store, ["steady"], details=True)
        self.assertEqual(
            diagnostic["comparisons"]["steady"]["matched"]["seed_weighted"]["delta"], 0
        )
        self.assertEqual(
            report["cohort"],
            {
                "total_case_slots": 16,
                "common_case_slots": 8,
                "excluded_case_slots": 8,
                "common_seeds": 8,
            },
        )
        self.assertEqual(
            report["ranking"],
            [
                {"candidates": ["equal", "steady"], "seed_weighted_delta_exact": [1, 1]},
                {"candidates": ["partial"], "seed_weighted_delta_exact": [3, 4]},
            ],
        )
        comparisons = report["comparisons"]
        self.assertEqual(comparisons["equal"]["matched"]["seed_direction"]["exact_p"], 2 / 256)
        self.assertEqual(comparisons["steady"]["holm_adjusted_p"], 6 / 256)
        self.assertEqual(comparisons["equal"]["holm_adjusted_p"], 6 / 256)
        self.assertEqual(comparisons["partial"]["holm_adjusted_p"], 2 / 64)
        self.assertEqual(
            comparisons["partial"]["pair_coverage"]["exclusion_reasons"], {"candidate_timeout": 8}
        )
        for row in report["cases"]:
            expected = ["partial"] if row["case_id"] == "case-2" else []
            self.assertEqual(row["unmeasured_candidates"], expected)

    def test_portable_comparison_has_no_ranking_for_disjoint_or_missing_runs(self):
        primary = _dataset("primary", 1)
        disjoint = _dataset("disjoint", 1)
        self._run(
            [
                _member("reference", 1, primary, {1: 1}),
                _member("offseed", 2, primary, {1: 1}),
                _member("offdata", 1, disjoint, {1: 1}),
            ],
            limit=1,
        )
        path = self.root / "portable.zip"
        write_browser_study_archive(self.path, path, allow_partial=True)
        archive = BrowserStudyArchive.load(path)
        report = compare_browser_variants(archive, details=True)
        self.assertEqual(report["cohort"]["common_case_slots"], 0)
        self.assertEqual(report["cohort"]["total_case_slots"], 3)
        self.assertEqual(report["ranking"], [])
        self.assertTrue(
            all(result["holm_adjusted_p"] is None for result in report["comparisons"].values())
        )
        self.assertTrue(all(row["unmeasured_candidates"] for row in report["cases"]))
        cached = compare_browser_variants(archive, details=True)
        self.assertEqual(cached, report)
        cached["ranking"].append("mutated")
        self.assertEqual(compare_browser_variants(archive, details=True), report)
        self.assertEqual(
            verify_browser_variants(archive, report)["analysis_id"], report["analysis_id"]
        )
        forged = {**report, "ranking": ["offseed"]}
        forged["analysis_id"] = fingerprint(
            {key: value for key, value in forged.items() if key != "analysis_id"}
        )
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browser_variants(archive, forged)
        with self.assertRaisesRegex(ValueError, "no reproducible options"):
            verify_browser_variants(archive, {})

    def test_cli_and_invalid_family_selection(self):
        dataset = _dataset("single", 1)
        self._run(
            [
                _member("reference", 1, dataset, {1: 0}),
                _member("other", 1, dataset, {1: 1}),
                _member("tie", 1, dataset, {1: 0}),
            ]
        )
        with BrowserStudyStore(self.path, readonly=True) as store:
            for candidate, error in (
                (["ghost"], "unique study variants"),
                (["other", "other"], "unique study variants"),
                ("other", "one or more study candidates"),
                ([], "one or more study candidates"),
            ):
                with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, error):
                    compare_browser_variants(store, candidate)
            with self.assertRaisesRegex(ValueError, "baseline must exist"):
                compare_browser_variants(store, baseline="ghost")
            with self.assertRaisesRegex(ValueError, "details must be boolean"):
                compare_browser_variants(store, details=1)
            with patch("webagentbench.browser_study_variants._MAX_ANALYSIS_BYTES", 10):
                with self.assertRaisesRegex(ValueError, "exceeds the report size limit"):
                    compare_browser_variants(store)
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(
                main(["benchmark", "study", "compare-variants", str(self.path), "other"]), 0
            )
        report = json.loads(output.getvalue())
        self.assertEqual(report["candidate_variants"], ["other"])
        path = self.root / "variants.json"
        path.write_text(json_text(report), encoding="utf-8")
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(
                main(["benchmark", "study", "verify-variants", str(self.path), str(path)]), 0
            )
        self.assertEqual(json.loads(output.getvalue())["analysis_id"], report["analysis_id"])
