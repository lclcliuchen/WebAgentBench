import copy
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from webagentbench import MiniWoBSuite, compare_miniwob_runs, verify_miniwob_comparison
from webagentbench.cli import main
from webagentbench.miniwob import _FIXED_DEPENDENCIES, _episode_summary, _report
from webagentbench.model import fingerprint, json_text

RUNTIME = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}


def _case(
    identifier,
    seed,
    raw=1.0,
    *,
    task="click-button",
    reason="terminated",
    labels=("A", "B"),
    budget=2,
    timeout_ms=6000,
    goal="Click the named control.",
):
    initial = {
        "labels": list(labels),
        "checked": [],
        "value": None,
        "reward": 0.0,
        "raw_reward": 0.0,
        "terminated": False,
    }
    actions, steps = [], []
    if reason == "terminated":
        action = {"type": "click", "label": labels[0]}
        actions.append(action)
        steps.append(
            {
                "action": action,
                "after": dict(initial, raw_reward=raw, reward=float(raw > 0), terminated=True),
            }
        )
    if raw is None:
        goal = initial = None
    case = {
        "id": identifier,
        "task": task,
        "seed": seed,
        "max_actions": budget,
        "timeout_ms": timeout_ms,
        "policy": {"type": "script", "actions": actions},
    }
    return case, (goal, initial, steps, reason)


def _run(name, *fixtures, runtime=RUNTIME):
    records = {case["id"]: observation for case, observation in fixtures}
    suite = MiniWoBSuite.from_dict(
        {"schema_version": 1, "name": name, "cases": [row[0] for row in fixtures]}
    )
    return suite, _report(
        suite, runtime, [_episode_summary(case, *records[case.identifier]) for case in suite.cases]
    )


class MiniWoBComparisonTests(unittest.TestCase):
    def test_partial_comparison_keeps_missing_episodes_in_the_planned_denominators(self):
        selected_left = _case("matched", 1, -1.0)
        selected_right = _case("matched", 1, 1.0)
        left_only = _case("candidate-pending", 2, 0.0, reason="actions_exhausted")
        right_only = _case("baseline-pending", 3, 0.5)
        pending = _case("both-pending", 4)
        left, _ = _run("baseline", selected_left, left_only, right_only, pending)
        right, _ = _run("candidate", selected_right, left_only, right_only, pending)
        _, before = _run("baseline", selected_left, left_only)
        _, after = _run("candidate", selected_right, right_only)
        with self.assertRaisesRegex(ValueError, "one result per suite case"):
            compare_miniwob_runs(left, before, right, after)
        report = compare_miniwob_runs(left, before, right, after, details=True, allow_partial=True)
        coverage = report["overall"]["coverage"]
        for arm in ("baseline", "candidate"):
            self.assertEqual(
                (
                    coverage[f"{arm}_planned_cases"],
                    coverage[f"{arm}_cases"],
                    coverage[f"{arm}_pending_cases"],
                ),
                (4, 2, 2),
            )
        self.assertEqual(coverage["matched_cases"], 1)
        self.assertEqual(
            coverage["exclusion_reasons"],
            {"baseline_pending": 1, "both_pending": 1, "candidate_pending": 1},
        )
        self.assertEqual(report["overall"]["matched"]["mean_raw_reward_delta"], 2.0)
        unrecorded = next(row for row in report["cases"] if row["exclusion"] == "both_pending")
        self.assertEqual(
            unrecorded["planned_case_ids"],
            {"baseline": "both-pending", "candidate": "both-pending"},
        )
        self.assertIsNone(unrecorded["baseline"])
        self.assertIsNone(unrecorded["candidate"])
        self.assertEqual(report["sources"]["baseline"]["recorded_suite_id"], before["suite_id"])
        self.assertEqual(
            verify_miniwob_comparison(left, before, right, after, report)["comparison_id"],
            report["comparison_id"],
        )

    def test_partial_alignment_preserves_shared_ids_and_declared_budget_mismatches(self):
        first, second = _case("first", 11), _case("second", 11)
        left, _ = _run("baseline", first, second, _case("budget", 19, budget=2))
        right, _ = _run("candidate", first, second, _case("budget", 19, budget=3))
        _, before = _run("baseline", first)
        _, after = _run("candidate", second)
        report = compare_miniwob_runs(left, before, right, after, allow_partial=True)
        coverage = report["overall"]["coverage"]
        self.assertEqual(coverage["matched_cases"], 0)
        self.assertEqual(
            coverage["exclusion_reasons"],
            {"baseline_pending": 1, "budget_unmatched": 2, "candidate_pending": 1},
        )
        self.assertIsNone(report["overall"]["seed_weighted_raw_reward_delta"])

    def test_raw_rewards_actions_and_shared_seeds_have_distinct_denominators(self):
        left = _run(
            "baseline",
            _case("old-cutoff", 10, 0, reason="actions_exhausted"),
            _case("old-link", 10, task="click-link"),
            _case("old-partial", 20, -1),
            _case("old-tie", 30, 0.25),
        )
        right = _run(
            "candidate",
            _case("new-cutoff", 10),
            _case("new-link", 10, -1, task="click-link"),
            _case("new-partial", 20, -0.25),
            _case("new-tie", 30, 0.25),
        )
        report = compare_miniwob_runs(*left, *right, details=True)
        overall = report["overall"]
        stats = overall["matched"]
        self.assertEqual(overall["coverage"]["matched_cases"], 4)
        self.assertEqual(stats["raw_reward_sum"], {"baseline": 0.25, "candidate": 0.0})
        self.assertEqual(
            overall["baseline"]["raw_reward_counts"],
            {"negative": 1, "zero": 1, "partial_positive": 1, "full_positive": 1},
        )
        self.assertEqual(stats["mean_raw_reward_delta"], -0.0625)
        self.assertAlmostEqual(overall["seed_weighted_raw_reward_delta"], 1 / 12)
        self.assertEqual(
            [cluster["mean_raw_reward_delta"] for cluster in overall["seed_clusters"]],
            [-0.5, 0.75, 0.0],
        )
        self.assertEqual(
            stats["raw_reward_directions"], {"increased": 2, "decreased": 1, "tied": 1}
        )
        self.assertEqual(stats["completed_actions"], {"baseline": 3, "candidate": 4})
        self.assertEqual(stats["completed_action_delta"], 1)
        self.assertIn(
            {"baseline": "truncated", "candidate": "terminal_positive", "cases": 1},
            stats["outcome_transitions"],
        )
        self.assertEqual(overall["seed_direction"]["non_tied"], 2)
        self.assertEqual(report["tasks"]["click-link"]["matched"]["mean_raw_reward_delta"], -2.0)
        self.assertEqual(report["cases"][0]["baseline"]["case_id"], "old-cutoff")
        self.assertEqual(report["cases"][0]["candidate"]["case_id"], "new-cutoff")

    def test_every_excluded_outcome_and_unmatched_family_is_reported(self):
        left = _run(
            "baseline",
            _case("budget", 1, budget=1),
            _case("reset", 2),
            _case("initial-error", 3, None, reason="browser_error"),
            _case("link", 4, task="click-link"),
        )
        right = _run(
            "candidate",
            _case("budget", 1, budget=2),
            _case("reset", 2, labels=("A", "Other")),
            _case("initial-error", 3),
        )
        report = compare_miniwob_runs(*left, *right, details=True)
        overall = report["overall"]
        self.assertEqual(
            overall["coverage"],
            {
                "baseline_cases": 4,
                "candidate_cases": 3,
                "matched_cases": 0,
                "baseline_excluded_cases": 4,
                "candidate_excluded_cases": 3,
                "excluded_rows": 5,
                "exclusion_reasons": {
                    "budget_unmatched": 2,
                    "reset_mismatch": 1,
                    "baseline_reset_unobserved": 1,
                    "baseline_only": 1,
                },
            },
        )
        self.assertEqual(overall["baseline"]["unobserved_raw_reward_cases"], 1)
        self.assertEqual(overall["baseline"]["end_reasons"], {"browser_error": 1, "terminated": 3})
        self.assertIsNone(overall["matched"]["mean_raw_reward_delta"])
        self.assertIsNone(overall["seed_weighted_raw_reward_delta"])
        self.assertEqual(overall["measured_seed_clusters"], 0)
        self.assertEqual(
            overall["seed_clusters"][2]["exclusion_reasons"], {"baseline_reset_unobserved": 1}
        )
        self.assertEqual(report["tasks"]["click-link"]["baseline"]["raw_reward_sum"], 1.0)
        self.assertEqual(report["tasks"]["click-link"]["matched"]["cases"], 0)

    def test_repeated_contracts_match_shared_ids_and_leave_ambiguous_rows_visible(self):
        left = _run("baseline", *(_case(name, 8) for name in ("common", "left-a", "left-b")))
        right = _run("candidate", *(_case(name, 8) for name in ("common", "right-a", "right-b")))
        report = compare_miniwob_runs(*left, *right, details=True)
        coverage = report["overall"]["coverage"]
        self.assertEqual(coverage["matched_cases"], 1)
        self.assertEqual(coverage["exclusion_reasons"], {"ambiguous_contract": 4})
        self.assertEqual(report["cases"][0]["baseline"]["case_id"], "common")
        self.assertEqual(report["cases"][0]["candidate"]["case_id"], "common")

    def test_runtime_and_timeout_mismatches_preserve_both_arms(self):
        left = _run("baseline", _case("a", 1))
        different_timeout = _run("candidate", _case("a", 1, timeout_ms=7000))
        different_runtime = _run(
            "candidate", _case("a", 1), runtime={**RUNTIME, "chromium": "161.0"}
        )
        report = compare_miniwob_runs(*left, *different_timeout)
        self.assertEqual(
            report["overall"]["coverage"]["exclusion_reasons"], {"budget_unmatched": 2}
        )
        report = compare_miniwob_runs(*left, *different_runtime)
        self.assertFalse(report["runtime_match"])
        self.assertEqual(
            report["overall"]["coverage"]["exclusion_reasons"], {"runtime_mismatch": 1}
        )
        self.assertEqual(report["overall"]["candidate"]["raw_reward_mean"], 1.0)
        self.assertEqual(report["overall"]["baseline"]["raw_reward_mean"], 1.0)
        self.assertNotIn("cases", report)

    def test_rehashed_report_or_altered_action_cannot_pass_reverification(self):
        left = _run("baseline", _case("a", 1, -1))
        right = _run("candidate", _case("a", 1))
        report = compare_miniwob_runs(*left, *right, confidence=0.8)
        receipt = verify_miniwob_comparison(*left, *right, report)
        self.assertEqual(receipt["candidate_run_id"], right[1]["run_id"])
        edited = copy.deepcopy(report)
        edited["overall"]["matched"]["mean_raw_reward_delta"] = 50
        edited.pop("comparison_id")
        edited["comparison_id"] = fingerprint(edited)
        with self.assertRaisesRegex(ValueError, "differs from recomputed evidence"):
            verify_miniwob_comparison(*left, *right, edited)
        invalid = copy.deepcopy(right[1]["episodes"])
        invalid[0]["steps"][0]["action"]["label"] = "B"
        resealed = _report(right[0], RUNTIME, invalid)
        with self.assertRaisesRegex(ValueError, "action differs from the policy"):
            compare_miniwob_runs(*left, right[0], resealed)

    def test_cli_recomputes_a_saved_comparison_from_its_four_sources(self):
        left = _run("baseline", _case("a", 1, -1))
        right = _run("candidate", _case("renamed", 1))
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            arguments = []
            for arm, (suite, trace) in (("left", left), ("right", right)):
                suite_path, trace_path = (
                    directory / f"{arm}-suite.json",
                    directory / f"{arm}-trace.json",
                )
                suite_path.write_text(json_text(suite.to_dict()), encoding="utf-8")
                trace_path.write_text(json_text(trace), encoding="utf-8")
                arguments.extend(map(str, (suite_path, trace_path)))
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["benchmark", "miniwob-compare", *arguments, "--details"]), 0)
            report = json.loads(output.getvalue())
            path = directory / "comparison.json"
            path.write_text(output.getvalue(), encoding="utf-8")
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(["benchmark", "miniwob-compare-verify", *arguments, str(path)]), 0
                )
            self.assertEqual(
                json.loads(output.getvalue())["comparison_id"], report["comparison_id"]
            )

    def test_cli_saves_and_verifies_the_partial_comparison_mode(self):
        selected, pending = _case("first", 1), _case("pending", 2)
        planned, _ = _run("shared", selected, pending)
        _, trace = _run("shared", selected)
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            suite_path, trace_path = root / "suite.json", root / "trace.json"
            suite_path.write_text(json_text(planned.to_dict()), encoding="ascii")
            trace_path.write_text(json_text(trace), encoding="ascii")
            args = [str(suite_path), str(trace_path)] * 2
            with redirect_stdout(StringIO()) as compared:
                main(["benchmark", "miniwob-compare", *args, "--allow-partial", "--details"])
            report = json.loads(compared.getvalue())
            self.assertTrue(report["allow_partial"])
            self.assertEqual(
                report["overall"]["coverage"]["exclusion_reasons"], {"both_pending": 1}
            )
            path = root / "report.json"
            path.write_text(compared.getvalue(), encoding="ascii")
            with redirect_stdout(StringIO()) as verified:
                main(["benchmark", "miniwob-compare-verify", *args, str(path)])
            self.assertEqual(
                json.loads(verified.getvalue())["comparison_id"], report["comparison_id"]
            )
