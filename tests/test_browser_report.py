import copy
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from webagentbench import BenchmarkDataset, BrowserOutcome, BrowserPlan, BrowserRun
from webagentbench.browser_episode import EpisodeStep, EpisodeTrace
from webagentbench.browser_html import write_browser_report
from webagentbench.browser_report import (
    _read_run,
    _validated_plan,
    compare_browser_runs,
)
from webagentbench.model import fingerprint

_HTML = b'<output data-testid="reward">1</output>'
_FIXTURE = {"path": "task.html", "sha256": sha256(_HTML).hexdigest()}


def _id(index):
    return f"task-{index:02d}"


def _dataset(count=12):
    return BenchmarkDataset.from_dict(
        {
            "schema_version": 1,
            "name": "fixed-task-seeds",
            "cases": [
                {
                    "id": _id(index),
                    "expected": 1,
                    "group": "form" if index <= 5 else "navigation" if index <= 11 else "unused",
                }
                for index in range(1, count + 1)
            ],
        }
    )


def _plan(dataset, indices, *, target="submit", result="reward", fixture=_FIXTURE, body=_HTML):
    return BrowserPlan._from_manifest(
        {
            "schema_version": 1,
            "dataset_id": dataset.id,
            "fixtures": [fixture],
            "tasks": [
                {
                    "id": _id(index),
                    "page": fixture["path"],
                    "observation": {"type": "number", "target": result},
                    "actions": [{"type": "click", "target": target}],
                }
                for index in indices
            ],
        },
        lambda _: body,
    )


def _run(plan, outcomes, *, browser="160.0.8195.19", timeout=1_000):
    return BrowserRun(
        plan.dataset_id,
        plan.id,
        browser,
        timeout,
        tuple(outcomes),
        plan.schema_version,
    )


def _fixed_results(values):
    return [
        (
            BrowserOutcome(_id(index), value, 1, "task.html")
            if value != "timeout"
            else BrowserOutcome(_id(index), None, 0, "task.html", "timeout", "action")
        )
        for index, value in sorted(values.items())
    ]


def _episode_plan(dataset, signal, *, max_steps=1):
    return BrowserPlan._from_manifest(
        {
            "schema_version": 2,
            "dataset_id": dataset.id,
            "fixtures": [_FIXTURE],
            "tasks": [
                {
                    "id": _id(1),
                    "page": "task.html",
                    "observations": [{"name": signal, "type": "number", "target": "reward"}],
                    "result": signal,
                    "success": [{"observation": signal, "op": "eq", "value": 1}],
                    "failure": [{"observation": signal, "op": "eq", "value": 0}],
                    "max_steps": max_steps,
                    "policy": {
                        "initial_state": "observe",
                        "states": [{"name": "observe", "rules": []}],
                    },
                }
            ],
        },
        lambda _: _HTML,
    )


def _episode_result(signal, passed):
    terminal = "success" if passed else "terminal_failure"
    trace = EpisodeTrace(
        terminal,
        (EpisodeStep("task.html", "observe", ((signal, int(passed)),), None),),
    )
    return BrowserOutcome(
        _id(1),
        1 if passed else None,
        0,
        "task.html",
        None if passed else terminal,
        None if passed else "policy",
        trace,
    )


def _rehash(trace):
    trace["run_id"] = fingerprint({key: value for key, value in trace.items() if key != "run_id"})


class BrowserReportTests(unittest.TestCase):
    def setUp(self):
        self.dataset = _dataset()
        self.baseline_plan = _plan(self.dataset, range(1, 12))
        self.candidate_plan = _plan(self.dataset, range(1, 12), target="candidate-submit")
        self.baseline = _run(
            self.baseline_plan,
            _fixed_results({1: 1, 2: 0, 3: 0, 4: 0, 5: 0, 6: 1, 7: 0, 8: "timeout", 9: 1, 11: 1}),
        )
        self.candidate = _run(
            self.candidate_plan,
            _fixed_results({1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 0, 7: 0, 8: 1, 9: "timeout", 10: 0}),
        )

    def compare_fixture(self, before=None, after=None, **kwargs):
        return compare_browser_runs(
            self.dataset,
            self.baseline_plan,
            self.baseline if before is None else before,
            self.candidate_plan,
            self.candidate if after is None else after,
            allow_partial=True,
            **kwargs,
        )

    def test_reuses_parsed_plan_validation_but_validates_constructed_plans(self):
        plan = _plan(self.dataset, range(1, 12))
        self.assertIs(_validated_plan(self.dataset, plan), plan)
        direct = BrowserPlan(
            plan.dataset_id, plan.fixtures, plan.tasks, plan.schema_version
        )
        verified = _validated_plan(self.dataset, direct)
        self.assertIsNot(verified, direct)
        self.assertEqual(verified.id, plan.id)
        with self.assertRaisesRegex(ValueError, "dataset_id"):
            _validated_plan(_dataset(3), plan)

    def test_reuses_validated_runs_without_skipping_completeness(self):
        plan = self.baseline_plan
        run, run_id, outcomes = _read_run(
            plan, self.baseline, role="Baseline", allow_partial=True
        )
        self.assertEqual(run, self.baseline)
        self.assertEqual(run_id, self.baseline.to_dict()["run_id"])
        self.assertEqual(set(outcomes), {item.case_id for item in self.baseline.outcomes})
        with patch(
            "webagentbench.browser_report._verify_outcome",
            side_effect=AssertionError("validated outcomes were checked again"),
        ):
            again, actual_id, actual_outcomes = _read_run(
                plan, run, role="Baseline", allow_partial=True
            )
        self.assertIs(again, run)
        self.assertEqual(actual_id, run_id)
        self.assertEqual(actual_outcomes, outcomes)
        with self.assertRaisesRegex(ValueError, "missing planned outcomes"):
            _read_run(plan, run, role="Baseline", allow_partial=False)

    def test_distinct_policies_share_exact_paired_statistics_and_full_run_identities(self):
        report = self.compare_fixture(details=True)
        self.assertNotEqual(self.baseline_plan.id, self.candidate_plan.id)
        self.assertEqual(report["runs"]["baseline"]["run_id"], self.baseline.to_dict()["run_id"])
        self.assertEqual(report["runs"]["candidate"]["run_id"], self.candidate.to_dict()["run_id"])
        self.assertEqual(report["runs"]["baseline"]["plan_id"], self.baseline_plan.id)
        self.assertEqual(report["runs"]["candidate"]["plan_id"], self.candidate_plan.id)
        self.assertEqual(
            report["paired"],
            {
                "pairs": 9,
                "both_passed": 1,
                "both_unsuccessful": 1,
                "improved": 5,
                "regressed": 2,
                "baseline_pass_rate": 3 / 9,
                "candidate_pass_rate": 6 / 9,
                "pass_rate_delta": 3 / 9,
                "exact_mcnemar_p": 58 / 128,
            },
        )
        self.assertEqual(
            report["scored_paired"],
            {
                "pairs": 7,
                "both_passed": 1,
                "both_unsuccessful": 1,
                "improved": 4,
                "regressed": 1,
                "baseline_pass_rate": 2 / 7,
                "candidate_pass_rate": 5 / 7,
                "pass_rate_delta": 3 / 7,
                "exact_mcnemar_p": 12 / 32,
            },
        )
        self.assertEqual(report["groups"]["form"]["paired"]["exact_mcnemar_p"], 2 / 16)
        self.assertIsNone(report["groups"]["unused"]["paired"]["pass_rate_delta"])
        self.assertEqual(
            report["comparison_id"],
            self.compare_fixture(self.baseline.to_dict(), self.candidate.to_dict())[
                "comparison_id"
            ],
        )

    def test_partial_outcomes_distinguish_missing_unplanned_and_timeout(self):
        report = self.compare_fixture(details=True)
        self.assertEqual(
            report["overlap"],
            {
                "planned_both": 11,
                "attempted_both": 9,
                "attempted_baseline_only": 1,
                "attempted_candidate_only": 1,
                "attempted_neither": 1,
            },
        )
        self.assertEqual(report["baseline"]["missing"], 1)
        self.assertEqual(report["baseline"]["not_planned"], 1)
        self.assertEqual(report["baseline"]["timeout"], 1)
        self.assertEqual(report["baseline"]["attempt_coverage"], 10 / 11)
        self.assertEqual(report["baseline"]["score_coverage"], 9 / 11)
        self.assertEqual(report["candidate"]["errors"], {"timeout": 1})
        rows = {row["id"]: row for row in report["cases"]}
        self.assertEqual(
            rows[_id(8)]["baseline"],
            {
                "status": "timeout",
                "error": "timeout",
                "stage": "action",
            },
        )
        self.assertEqual(rows[_id(10)]["baseline"], {"status": "missing"})
        self.assertEqual(rows[_id(12)]["candidate"], {"status": "not_planned"})
        with self.assertRaisesRegex(ValueError, "missing planned outcomes"):
            compare_browser_runs(
                self.dataset,
                self.baseline_plan,
                self.baseline,
                self.candidate_plan,
                self.candidate,
            )

    def test_rejects_tampered_and_reordered_traces_even_with_new_envelope_hash(self):
        trace = self.candidate.to_dict()
        trace["run_id"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "checksums differ"):
            self.compare_fixture(after=trace)
        trace = self.candidate.to_dict()
        trace["predictions"]["predictions"][0]["value"] = -1
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "checksums differ"):
            self.compare_fixture(after=trace)
        for change, error in (
            (lambda outcomes: outcomes.reverse(), "unique and in plan order"),
            (
                lambda outcomes: outcomes.__setitem__(1, copy.deepcopy(outcomes[0])),
                "unique and in plan order",
            ),
            (lambda outcomes: outcomes[0].update(id="not-planned"), "unplanned case"),
        ):
            with self.subTest(error=error):
                trace = self.candidate.to_dict()
                change(trace["outcomes"])
                _rehash(trace)
                with self.assertRaisesRegex(ValueError, error):
                    self.compare_fixture(after=trace)

    def test_validates_plan_contents_grading_environment_and_time_budget(self):
        duplicate = replace(self.dataset, cases=self.dataset.cases + self.dataset.cases[:1])
        with self.assertRaisesRegex(ValueError, "Duplicate benchmark case ID"):
            compare_browser_runs(
                duplicate,
                self.baseline_plan,
                self.baseline,
                self.candidate_plan,
                self.candidate,
                allow_partial=True,
            )
        different_html = b"updated fixture"
        fixture = {**_FIXTURE, "sha256": sha256(different_html).hexdigest()}
        for plan, error in (
            (
                _plan(self.dataset, range(1, 12), fixture=fixture, body=different_html),
                "same fixture",
            ),
            (
                _plan(self.dataset, range(1, 12), result="changed-reward"),
                "different pages or result",
            ),
            (
                replace(
                    self.candidate_plan,
                    fixtures=(replace(self.candidate_plan.fixtures[0], body=different_html),),
                ),
                "Fixture checksum mismatch",
            ),
        ):
            with self.subTest(error=error):
                candidate = _run(plan, self.candidate.outcomes)
                with self.assertRaisesRegex(ValueError, error):
                    compare_browser_runs(
                        self.dataset,
                        self.baseline_plan,
                        self.baseline,
                        plan,
                        candidate,
                        allow_partial=True,
                    )
        with self.assertRaisesRegex(ValueError, "same Chromium version"):
            self.compare_fixture(after=replace(self.candidate, browser_version="older"))
        with self.assertRaisesRegex(ValueError, "same per-case timeout"):
            self.compare_fixture(after=replace(self.candidate, timeout_ms=2_000))

    def test_explicit_terminal_failures_are_scored_and_signal_names_can_differ(self):
        baseline = _episode_plan(self.dataset, "reward")
        candidate = _episode_plan(self.dataset, "renamed")
        left = _run(baseline, [_episode_result("reward", True)])
        right = _run(candidate, [_episode_result("renamed", False)])
        report = compare_browser_runs(self.dataset, baseline, left, candidate, right)
        self.assertNotEqual(baseline.id, candidate.id)
        self.assertEqual(report["paired"]["regressed"], 1)
        self.assertEqual(report["scored_paired"]["regressed"], 1)
        self.assertEqual(report["candidate"]["terminal_failure"], 1)
        self.assertEqual(report["candidate"]["failed"], 0)
        self.assertEqual(report["candidate"]["recorded"], 0)
        self.assertEqual(report["candidate"]["score_coverage"], 1)
        different_budget = _episode_plan(self.dataset, "renamed", max_steps=2)
        with self.assertRaisesRegex(ValueError, "different grading or step budgets"):
            compare_browser_runs(
                self.dataset,
                baseline,
                left,
                different_budget,
                _run(different_budget, right.outcomes),
            )

    def test_matching_zero_score_in_static_and_terminal_traces_is_not_a_regression(self):
        data = _dataset(1).to_dict()
        data["cases"][0]["expected"] = 0
        dataset = BenchmarkDataset.from_dict(data)
        baseline = _plan(dataset, [1])
        candidate = _episode_plan(dataset, "observed_reward")
        left = _run(baseline, _fixed_results({1: 0}))
        right = _run(candidate, [_episode_result("observed_reward", False)])

        report = compare_browser_runs(dataset, baseline, left, candidate, right, details=True)
        self.assertEqual(report["paired"]["both_passed"], 1)
        self.assertEqual(report["scored_paired"]["both_passed"], 1)
        self.assertEqual(report["paired"]["regressed"], 0)
        self.assertEqual(report["candidate"]["terminal_failure"], 1)
        self.assertEqual(report["candidate"]["recorded"], 0)
        self.assertEqual(report["candidate"]["scored"], 1)
        self.assertEqual(
            report["cases"][0]["candidate"],
            {
                "status": "terminal_failure",
                "error": "terminal_failure",
                "stage": "policy",
                "value": 0,
                "score": "passed",
            },
        )

    def test_terminal_failure_without_an_observed_result_is_an_unscored_attempt(self):
        dataset = _dataset(1)
        manifest = _episode_plan(dataset, "reward").to_dict()
        task = manifest["tasks"][0]
        task["observations"][0]["optional"] = True
        task["observations"].append({"name": "finished", "type": "number", "target": "finished"})
        task["success"][0]["observation"] = "finished"
        task["failure"][0]["observation"] = "finished"
        plan = BrowserPlan._from_manifest(manifest, lambda _: _HTML)
        left = _run(
            plan,
            [
                BrowserOutcome(
                    _id(1),
                    1,
                    0,
                    "task.html",
                    episode=EpisodeTrace(
                        "success",
                        (
                            EpisodeStep(
                                "task.html", "observe", (("finished", 1), ("reward", 1)), None
                            ),
                        ),
                    ),
                ),
            ],
        )
        right = _run(
            plan,
            [
                BrowserOutcome(
                    _id(1),
                    None,
                    0,
                    "task.html",
                    "terminal_failure",
                    "policy",
                    EpisodeTrace(
                        "terminal_failure",
                        (
                            EpisodeStep(
                                "task.html", "observe", (("finished", 0), ("reward", None)), None
                            ),
                        ),
                    ),
                ),
            ],
        )
        report = compare_browser_runs(dataset, plan, left, plan, right)
        self.assertEqual(report["paired"]["regressed"], 1)
        self.assertEqual(report["scored_paired"]["pairs"], 0)
        self.assertEqual(report["candidate"]["terminal_failure"], 1)
        self.assertEqual(report["candidate"]["score_coverage"], 0)

    def test_unpaired_complete_runs_report_no_inference(self):
        before, after = _plan(self.dataset, [1]), _plan(self.dataset, [2])
        left = _run(before, _fixed_results({1: 1}))
        right = _run(after, _fixed_results({2: 0}))
        report = compare_browser_runs(self.dataset, before, left, after, right)
        self.assertEqual(report["paired"]["pairs"], 0)
        self.assertEqual(report["scored_paired"]["pairs"], 0)
        self.assertIsNone(report["paired"]["exact_mcnemar_p"])
        self.assertEqual(report["overlap"]["planned_both"], 0)
        self.assertEqual(report["overlap"]["attempted_baseline_only"], 1)
        self.assertEqual(report["overlap"]["attempted_candidate_only"], 1)

    def test_cli_compares_exported_partial_traces_with_details(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "task.html").write_bytes(_HTML)
            inputs = [
                ("dataset.json", self.dataset.to_dict()),
                ("baseline-plan.json", self.baseline_plan.to_dict()),
                ("baseline-run.json", self.baseline.to_dict()),
                ("candidate-plan.json", self.candidate_plan.to_dict()),
                ("candidate-run.json", self.candidate.to_dict()),
            ]
            arguments = []
            for filename, value in inputs:
                path = directory / filename
                path.write_text(json.dumps(value), encoding="utf-8")
                arguments.append(str(path))
            process = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "webagentbench",
                    "benchmark",
                    "browser-compare",
                    *arguments,
                    "--allow-partial",
                    "--details",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            report = json.loads(process.stdout)
        self.assertEqual(report["paired"]["pairs"], 9)
        self.assertEqual(report["scored_paired"]["exact_mcnemar_p"], 12 / 32)
        self.assertEqual(len(report["cases"]), 12)

    def test_html_report_escapes_names_and_scores_terminal_observations(self):
        dataset = replace(_dataset(1), name="<script>show()</script>")
        plan = _episode_plan(dataset, "signal")
        run = _run(plan, [_episode_result("signal", False)])
        output = StringIO()
        stats = write_browser_report(dataset, plan, run, output)
        rendered = output.getvalue()
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;show()&lt;/script&gt;", rendered)
        self.assertIn("Terminal failure", rendered)
        self.assertIn("Observed value score", rendered)
        self.assertIn("<dt>signal</dt><dd>0</dd>", rendered)
        self.assertEqual(stats["terminal_failure"], 1)
        self.assertEqual(stats["scored"], 1)
        self.assertEqual(stats["passed"], 0)

    def test_cli_html_rejects_trace_tampering_without_overwriting_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "task.html").write_bytes(_HTML)
            dataset, plan, trace, output = (
                directory / name for name in ("data.json", "plan.json", "trace.json", "report.html")
            )
            dataset.write_text(json.dumps(self.dataset.to_dict()), encoding="utf-8")
            plan.write_text(json.dumps(self.baseline_plan.to_dict()), encoding="utf-8")
            trace.write_text(json.dumps(self.baseline.to_dict()), encoding="utf-8")
            command = [
                sys.executable,
                "-m",
                "webagentbench",
                "benchmark",
                "browser-html",
                *map(str, (dataset, plan, trace, output)),
                "--allow-partial",
            ]
            valid = subprocess.run(command, check=True, text=True, capture_output=True, timeout=10)
            self.assertEqual(json.loads(valid.stdout)["missing"], 1)
            previous = output.read_bytes()
            self.assertIn(b"Not planned", previous)
            corrupted = self.baseline.to_dict()
            corrupted["outcomes"][0]["value"] = 0
            trace.write_text(json.dumps(corrupted), encoding="utf-8")
            invalid = subprocess.run(command, text=True, capture_output=True, timeout=10)
            self.assertEqual(invalid.returncode, 2)
            self.assertIn("predictions or checksums", invalid.stderr)
            self.assertEqual(output.read_bytes(), previous)
