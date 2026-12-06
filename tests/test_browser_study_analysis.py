import json
import os
import unittest
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from webagentbench import (
    BenchmarkDataset,
    BrowserOutcome,
    BrowserPlan,
    BrowserStudy,
    BrowserStudyArchive,
    BrowserStudyRun,
    BrowserStudyStore,
    write_browser_study_archive,
)
from webagentbench.browser_study_analysis import (
    analyze_browser_study,
    load_browser_study_analysis,
    verify_browser_study_analysis,
)
from webagentbench.model import fingerprint, json_text

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"
_HTML = b'<input data-testid="answer"><output data-testid="result">1</output>'
_FIXTURE = {"path": "case.html", "sha256": sha256(_HTML).hexdigest()}


def _dataset(name, count):
    return BenchmarkDataset.from_dict(
        {
            "schema_version": 1,
            "name": name,
            "cases": [
                {
                    "id": f"case-{index}",
                    "expected": 1,
                    "group": "form" if index <= 2 else "navigation",
                }
                for index in range(1, count + 1)
            ],
        }
    )


def _member(variant, seed, dataset, observations, *, timeout=1000):
    tasks = [
        {
            "id": f"case-{index}",
            "page": _FIXTURE["path"],
            "observation": {"type": "number", "target": "result"},
            "actions": [{"type": "fill", "target": "answer", "value": json.dumps(value)}],
        }
        for index, value in observations.items()
    ]
    plan = BrowserPlan._from_manifest(
        {"schema_version": 1, "dataset_id": dataset.id, "fixtures": [_FIXTURE], "tasks": tasks},
        lambda _: _HTML,
    )
    return BrowserStudyRun(variant, seed, dataset, plan, timeout)


@contextmanager
def _fake_browser(_plan):
    def execute(task, _timeout):
        result = json.loads(task.actions[0].value)
        if result == "timeout":
            return BrowserOutcome(task.case_id, None, 0, task.page, "timeout", "action")
        if result == "failed":
            return BrowserOutcome(task.case_id, None, 0, task.page, "browser_error", "navigation")
        return BrowserOutcome(task.case_id, result, 1, task.page)

    yield "fixed-chromium", execute


class BrowserStudyAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / "study"
        self.archive_path = self.root / "study.zip"

    def _run(self, study, *, limit=None):
        with (
            BrowserStudyStore(self.directory, create=True) as store,
            patch("webagentbench.browser_store._open_chromium", _fake_browser),
        ):
            self.assertTrue(store.initialize(study))
            store.prepare()
            store.run(limit=limit)

    def _analysis(self, **options):
        with BrowserStudyStore(self.directory, readonly=True) as store:
            return analyze_browser_study(store, "candidate", **options)

    def test_analysis_reuses_canonical_loaded_study(self):
        dataset = _dataset("canonical study", 2)
        runs = [
            _member("baseline", 1, dataset, {1: 1, 2: 0}),
            _member("candidate", 1, dataset, {1: 1, 2: 1}),
        ]
        self._run(
            BrowserStudy.from_runs("canonical study", runs, baseline="baseline")
        )
        with BrowserStudyStore(self.directory, readonly=True) as store:
            with store._transaction():
                store._load()
            with patch(
                "webagentbench.browser_study_analysis.BrowserStudy.from_runs",
                side_effect=AssertionError("canonical study revalidated"),
            ):
                report = analyze_browser_study(store, "candidate")
        self.assertEqual(report["overall"]["coverage"]["measured_pairs"], 2)

    def test_analysis_report_identity_cache_and_revision_invalidation(self):
        dataset = _dataset("identity cache", 2)
        runs = [
            _member("baseline", 1, dataset, {1: 1, 2: 0}),
            _member("candidate", 1, dataset, {1: 1, 2: 1}),
        ]
        self._run(
            BrowserStudy.from_runs("identity cache", runs, baseline="baseline")
        )
        member = runs[0]
        path = self.directory / "runs" / f"{member.id}.sqlite"
        import webagentbench.browser_study_analysis as analysis_module

        original = analysis_module._study_report
        calls = []

        def count_report(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        with BrowserStudyStore(self.directory, readonly=True) as store:
            first = analyze_browser_study(store, "candidate")
            with patch.object(analysis_module, "_study_report", count_report):
                second = analyze_browser_study(store, "candidate")
            self.assertEqual(calls, [])
            self.assertEqual(second, first)
            metadata = path.stat()
            os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1))
            with patch.object(analysis_module, "_study_report", count_report):
                third = analyze_browser_study(store, "candidate")
            self.assertEqual(len(calls), 1)
            self.assertEqual(third, first)

    def test_analysis_results_are_cached_per_snapshot_and_isolated(self):
        dataset = _dataset("analysis cache", 2)
        runs = [
            _member("baseline", 1, dataset, {1: 1, 2: 0}),
            _member("candidate", 1, dataset, {1: 1, 2: 1}),
        ]
        self._run(BrowserStudy.from_runs("analysis cache", runs, baseline="baseline"))
        member = runs[0]
        path = self.directory / "runs" / f"{member.id}.sqlite"
        import webagentbench.browser_study_analysis as analysis_module

        original = analysis_module._population
        calls = []

        def count_population(*args):
            calls.append(1)
            return original(*args)

        with BrowserStudyStore(self.directory, readonly=True) as store:
            with patch.object(analysis_module, "_population", count_population):
                first = analyze_browser_study(store, "candidate")
                first["overall"]["coverage"]["measured_pairs"] = 99
                second = analyze_browser_study(store, "candidate")
                detailed = analyze_browser_study(store, "candidate", details=True)
            self.assertEqual(calls, [1, 1])
            self.assertEqual(second["overall"]["coverage"]["measured_pairs"], 2)
            self.assertIn("cases", detailed)
            metadata = path.stat()
            os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1))
            with patch.object(analysis_module, "_population", count_population):
                third = analyze_browser_study(store, "candidate")
            self.assertEqual(calls, [1, 1, 1])
            self.assertEqual(third["overall"]["coverage"]["measured_pairs"], 2)
        write_browser_study_archive(self.directory, self.archive_path)
        archive = BrowserStudyArchive.load(self.archive_path)
        with patch.object(analysis_module, "_population", count_population):
            archived = analyze_browser_study(archive, "candidate")
            repeated = analyze_browser_study(archive, "candidate")
        self.assertEqual(calls, [1, 1, 1, 1])
        self.assertEqual(repeated, archived)

    def test_seed_weighted_and_case_weighted_estimands_follow_independent_arithmetic(self):
        dataset = _dataset("unequal clusters", 5)
        signals = [
            (1, {1: 0}, {1: 1}),
            (2, dict.fromkeys(range(1, 6), 1), dict.fromkeys(range(1, 6), 0)),
            (3, {1: 1, 2: 1}, {1: 1, 2: 1}),
            (4, {1: 0, 2: 0}, {1: 1, 2: 0}),
        ]
        runs = [
            _member(variant, seed, dataset, values)
            for seed, left, right in signals
            for variant, values in (("baseline", left), ("candidate", right))
        ]
        self._run(BrowserStudy.from_runs("independent calculations", runs, baseline="baseline"))
        report = self._analysis(details=True)
        overall = report["overall"]
        self.assertEqual(
            overall["paired"],
            {
                "both_passed": 2,
                "both_unsuccessful": 1,
                "improved": 2,
                "regressed": 5,
            },
        )
        self.assertEqual(overall["case_weighted"]["delta_exact"], [-3, 10])
        self.assertEqual(overall["seed_weighted"]["delta_exact"], [1, 8])
        self.assertEqual(overall["coverage"]["measured_pairs"], 10)
        self.assertEqual(overall["coverage"]["measured_seeds"], 4)
        direction = overall["seed_direction"]
        self.assertEqual(
            (direction["improved"], direction["regressed"], direction["tied"]), (2, 1, 1)
        )
        self.assertEqual(direction["exact_p"], 1.0)
        lower, upper = direction["positive_fraction_interval"]
        self.assertAlmostEqual(3 * lower**2 * (1 - lower) + lower**3, 0.025)
        self.assertAlmostEqual(1 - upper**3, 0.025)
        self.assertEqual(
            report["datasets"][0]["task_groups"]["navigation"]["coverage"]["measured_pairs"], 3
        )
        with BrowserStudyStore(self.directory, readonly=True) as store:
            reversed_report = analyze_browser_study(store, "baseline", baseline="candidate")
        self.assertEqual(reversed_report["overall"]["seed_weighted"]["delta_exact"], [-1, 8])
        self.assertEqual(
            reversed_report["overall"]["seed_direction"]["exact_p"], direction["exact_p"]
        )

    def test_unmatched_seeds_datasets_and_invalid_results_are_excluded_transparently(self):
        data = _dataset("expected population", 5)
        other = _dataset("other population", 2)
        runs = [
            _member("baseline", 1, data, {1: 1, 2: "invalid", 3: "timeout", 5: "failed"}),
            _member("candidate", 1, data, {1: 0, 2: 1, 3: 1, 4: 1, 5: "invalid"}),
            _member("baseline", 2, data, {1: 0}),
            _member("candidate", 3, data, {1: 1}),
            _member("baseline", 4, data, {1: 1}),
            _member("candidate", 4, other, {1: 1}),
            _member("baseline", 5, data, {1: 1}, timeout=950),
            _member("candidate", 5, data, {1: 1}, timeout=1000),
        ]
        self._run(BrowserStudy.from_runs("unequal populations", runs, baseline="baseline"))
        report = self._analysis(details=True)
        overall = report["overall"]
        self.assertEqual(overall["coverage"]["population_seeds"], 5)
        self.assertEqual(overall["coverage"]["measured_seeds"], 1)
        self.assertEqual(overall["coverage"]["case_slots"], 27)
        self.assertEqual(overall["coverage"]["measured_pairs"], 1)
        self.assertEqual(overall["coverage"]["attempted_pairs"], 5)
        self.assertEqual(overall["paired"]["regressed"], 1)
        exclusions = overall["coverage"]["exclusion_reasons"]
        for reason, count in (
            ("baseline_invalid", 1),
            ("baseline_timeout", 1),
            ("baseline_runtime_error", 1),
            ("candidate_invalid", 1),
            ("baseline_not_planned", 1),
            ("unmatched_seed", 10),
            ("dataset_mismatch", 7),
            ("incompatible_runs", 5),
        ):
            self.assertEqual(exclusions[reason], count)
        self.assertGreater(sum(exclusions.values()), overall["coverage"]["excluded_slots"])
        self.assertEqual(overall["baseline"]["error_counts"], {"browser_error": 1, "timeout": 1})
        self.assertEqual(overall["seed_direction"]["exact_p"], 1.0)
        self.assertAlmostEqual(overall["seed_direction"]["positive_fraction_interval"][1], 0.975)
        self.assertEqual(len(report["datasets"]), 2)
        self.assertEqual(
            [row["status"] for row in report["seed_inventory"]],
            [
                "matched",
                "excluded",
                "excluded",
                "excluded",
                "excluded",
            ],
        )

    def test_partial_and_archive_replay_preserve_exact_id_and_reject_tampering(self):
        data = _dataset("partial", 2)
        runs = [
            _member("baseline", 42, data, {1: 1, 2: 0}),
            _member("candidate", 42, data, {1: 0, 2: 1}),
        ]
        self._run(BrowserStudy.from_runs("partial pair", runs, baseline="baseline"), limit=1)
        before = self._analysis(details=True)
        self.assertEqual(before["overall"]["coverage"]["measured_pairs"], 0)
        self.assertIsNone(before["overall"]["seed_weighted"])
        self.assertIsNone(before["overall"]["seed_direction"]["exact_p"])
        self.assertEqual(before["seed_inventory"][0]["status"], "unobserved")
        self.assertTrue(all("value" not in item["baseline"] for item in before["cases"]))
        report_path = self.root / "analysis.json"
        report_path.write_text(json_text(before), encoding="utf-8")
        self.assertEqual(load_browser_study_analysis(report_path), before)
        with patch("webagentbench.browser_study_analysis._MAX_ANALYSIS_BYTES", 128):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                load_browser_study_analysis(report_path)
        write_browser_study_archive(self.directory, self.archive_path, allow_partial=True)
        self.directory.rename(self.root / "unavailable")
        archive = BrowserStudyArchive.load(self.archive_path)
        after = analyze_browser_study(archive, "candidate", details=True)
        self.assertEqual(before, after)
        self.assertEqual(
            verify_browser_study_analysis(archive, load_browser_study_analysis(report_path))[
                "analysis_id"
            ],
            before["analysis_id"],
        )
        after["overall"]["coverage"]["measured_pairs"] = 99
        after["analysis_id"] = fingerprint(
            {key: value for key, value in after.items() if key != "analysis_id"}
        )
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browser_study_analysis(archive, after)

        duplicate = replace(
            archive, study=replace(archive.study, runs=archive.study.runs + (runs[0],))
        )
        with self.assertRaisesRegex(ValueError, "Duplicate study run"):
            analyze_browser_study(duplicate, "candidate")

    def test_small_samples_exact_direction_confidence_and_degenerate_ties(self):
        data = _dataset("small seeds", 2)
        runs = [
            _member(variant, seed, data, values)
            for seed in (6, 8, 10)
            for variant, values in (
                ("baseline", {1: 0, 2: 1}),
                ("candidate", {1: 1, 2: 1}),
                ("ties", {1: 1, 2: 0}),
            )
        ]
        self._run(
            BrowserStudy.from_runs("exact small samples", list(reversed(runs)), baseline="baseline")
        )
        up = self._analysis(confidence=0.90)["overall"]["seed_direction"]
        self.assertEqual(up["exact_p"], 2 / 8)
        self.assertEqual(up["positive_fraction"], 1.0)
        self.assertAlmostEqual(up["positive_fraction_interval"][0], 0.05 ** (1 / 3))
        self.assertEqual(up["positive_fraction_interval"][1], 1.0)
        with BrowserStudyStore(self.directory, readonly=True) as store:
            tied_report = analyze_browser_study(store, "ties")["overall"]
        tied = tied_report["seed_direction"]
        self.assertEqual(tied_report["paired"]["improved"], 3)
        self.assertEqual(tied_report["paired"]["regressed"], 3)
        self.assertEqual(tied["exact_p"], 1.0)
        self.assertEqual(tied["tied"], 3)
        self.assertIsNone(tied["positive_fraction_interval"])

    def test_rejects_invalid_options_and_analysis_from_a_newer_snapshot(self):
        data = _dataset("changed", 1)
        runs = [
            _member("baseline", 1, data, {1: 1}),
            _member("candidate", 1, data, {1: 0}),
        ]
        self._run(BrowserStudy.from_runs("changed snapshot", runs, baseline="baseline"), limit=1)
        old = self._analysis()
        for confidence in (False, 0, 1, "0.95", float("nan")):
            with (
                self.subTest(confidence=confidence),
                self.assertRaisesRegex(ValueError, "Study confidence"),
            ):
                self._analysis(confidence=confidence)
        with BrowserStudyStore(self.directory) as store:
            with self.assertRaisesRegex(ValueError, "distinct"):
                analyze_browser_study(store, "baseline")
            with self.assertRaisesRegex(ValueError, "Both requested"):
                analyze_browser_study(store, "absent")
            with patch("webagentbench.browser_store._open_chromium", _fake_browser):
                store.run()
            with self.assertRaisesRegex(ValueError, "differs from recomputed"):
                verify_browser_study_analysis(store, old)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_real_chromium_saved_study_matches_hand_calculated_effects(self):
        definition = BrowserStudy.load(_EXAMPLE / "study.json")
        runs = []
        for member in definition.runs:
            if member.seed == 42:
                manifest = member.plan.to_dict()
                manifest["tasks"] = [
                    item for item in manifest["tasks"] if item["id"] == "calculated-total"
                ]
                assets = {fixture.path: fixture.body for fixture in member.plan.fixtures}
                member = replace(
                    member, plan=BrowserPlan._from_manifest(manifest, assets.__getitem__)
                )
            runs.append(member)
        study = BrowserStudy.from_runs("two local seeded slices", runs, baseline="control")
        with BrowserStudyStore(self.directory, create=True) as store:
            store.initialize(study)
            store.prepare()
            self.assertEqual(store.run()["claimed"], 10)
            actual = analyze_browser_study(store, "larger-order", details=True)
        write_browser_study_archive(self.directory, self.archive_path)
        archive = BrowserStudyArchive.load(self.archive_path)
        self.assertEqual(actual, analyze_browser_study(archive, "larger-order", details=True))
        overall = actual["overall"]
        self.assertEqual(overall["coverage"]["measured_pairs"], 5)
        self.assertEqual(
            overall["paired"],
            {
                "both_passed": 3,
                "both_unsuccessful": 0,
                "improved": 0,
                "regressed": 2,
            },
        )
        self.assertEqual(overall["case_weighted"]["delta_exact"], [-2, 5])
        self.assertEqual(overall["seed_weighted"]["delta_exact"], [-5, 8])
        self.assertEqual(overall["seed_direction"]["exact_p"], 0.5)
        with BrowserStudyStore(self.directory, readonly=True) as store:
            self.assertEqual(
                verify_browser_study_analysis(store, actual)["analysis_id"], actual["analysis_id"]
            )
