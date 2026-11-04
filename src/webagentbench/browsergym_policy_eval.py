"""Matched, portable held-out evaluation of learned BrowserGym policies."""

from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

from .benchmark import BenchmarkDataset
from .browser import BrowserPlan
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    BrowserGymTrace,
    _archive_document,
    _reset_id,
    _restore_bundle,
    _validated_evidence,
    _write_archive,
    run_browsergym_suite,
)
from .browsergym_policy_fit import (
    BrowserGymPolicyFit,
    _action_contract,
    _task,
    _task_contract,
    _verified_fit,
)
from .browsergym_suite import BrowserGymSuite, _read_json
from .model import _fields, fingerprint, json_text, load_json

_EVAL_FORMAT = "webagentbench.browsergym-policy-evaluation.v1"
_MAX_EVAL_BYTES = 2 * _MAX_ARCHIVE_BYTES + (1 << 20)
_MAX_HELDOUT_CASES = 12


def _suites(fit, dataset, plan, suite):
    report = fit.to_dict()
    task = _task(plan, fit.spec.task_id)
    if dataset.id != report["dataset_id"] or json_text(_task_contract(task)) != json_text(
        report["task_contract"]
    ):
        raise ValueError(
            "BrowserGym held-out plan changes the fitted dataset or typed task contract"
        )
    plan.require_dataset(dataset)
    suite = BrowserGymSuite.from_dict(suite.to_dict())
    suite.require_plan(plan)
    seeds = {case.seed for case in suite.cases}
    if not 2 <= len(suite.cases) <= _MAX_HELDOUT_CASES or len(seeds) != len(suite.cases):
        raise ValueError("BrowserGym held-out evaluation needs 2 to 12 distinct seeds")
    if seeds.intersection(report["training_seeds"]):
        raise ValueError("BrowserGym held-out evaluation reuses a training seed")
    expected = json_text(fit.spec.base_policy.to_dict())
    for case in suite.cases:
        if case.task_id != task.case_id or json_text(_action_contract(case)) != json_text(
            report["actions"]
        ):
            raise ValueError(
                "BrowserGym held-out case changes the fitted task or declared action table"
            )
        if case.policy is None or json_text(case.policy.to_dict()) != expected:
            raise ValueError("BrowserGym held-out suite must declare the original baseline policy")
    learned = fit.policy
    candidate = BrowserGymSuite(
        suite.plan_id, tuple(replace(case, policy=learned) for case in suite.cases)
    )
    return suite, candidate


def _check_novel_resets(fit, rows):
    expected = set(fit.to_dict()["training_resets"])
    seen = set()
    for row in rows:
        key = _reset_id(row["reset"])
        if key in expected:
            raise ValueError("BrowserGym held-out reset repeats a training DOM/accessibility state")
        if key in seen:
            raise ValueError("BrowserGym held-out resets must be distinct observed states")
        seen.add(key)


def _outcome(row, expected, learned_rules):
    steps = row["steps"]
    final = steps[-1] if steps else None
    answer = None if final is None else final["observation"]["answer"]
    grade = "abstained" if answer is None else expected.score(answer)
    return {
        "end": row["end"],
        "steps": len(steps),
        "reward": None if final is None else final["reward"],
        "terminated": False if final is None else final["terminated"],
        "truncated": False if final is None else final["truncated"],
        "dataset_grade": grade,
        "passed": final is not None and final["reward"] == 1.0 and grade == "passed",
        "learned_rule_uses": sum(step["decision"]["rule"] < learned_rules for step in steps),
    }


def _evaluation_report(fit, baseline, candidate):
    baseline_suite, candidate_suite = _suites(fit, baseline.dataset, baseline.plan, baseline.suite)
    if (
        candidate.plan.id != baseline.plan.id
        or candidate.dataset.id != baseline.dataset.id
        or candidate.suite.id != candidate_suite.id
    ):
        raise ValueError("BrowserGym evaluation traces do not match the fitted held-out suites")
    first, second = baseline.to_dict(), candidate.to_dict()
    if first["runtime"] != second["runtime"]:
        raise ValueError("BrowserGym held-out evaluations require matching browser runtimes")
    _check_novel_resets(fit, first["cases"])
    task_id = fit.spec.task_id
    expected = next(case for case in baseline.dataset.cases if case.id == task_id)
    learned_rules = len(fit.to_dict()["learned_support"])
    rows = []
    for case, before, after in zip(
        baseline_suite.cases, first["cases"], second["cases"], strict=True
    ):
        if json_text(before["reset"]) != json_text(after["reset"]):
            raise ValueError("BrowserGym baseline and learned cases do not share exact resets")
        left, right = _outcome(before, expected, 0), _outcome(after, expected, learned_rules)
        rows.append(
            {
                "case_id": case.case_id,
                "seed": case.seed,
                "reset_id": fingerprint(before["reset"]),
                "baseline": left,
                "learned": right,
            }
        )

    report = {
        "format": _EVAL_FORMAT,
        "fit_id": fit.id,
        "dataset_id": baseline.dataset.id,
        "heldout_plan_id": baseline.plan.id,
        "baseline_suite_id": baseline_suite.id,
        "learned_suite_id": candidate_suite.id,
        "baseline_trace_id": baseline.id,
        "learned_trace_id": candidate.id,
        "cases": rows,
        "summary": {
            "paired": len(rows),
            "baseline_passed": sum(row["baseline"]["passed"] for row in rows),
            "learned_passed": sum(row["learned"]["passed"] for row in rows),
            "improved": sum(
                not row["baseline"]["passed"] and row["learned"]["passed"] for row in rows
            ),
            "regressed": sum(
                row["baseline"]["passed"] and not row["learned"]["passed"] for row in rows
            ),
            "learned_rule_uses": sum(row["learned"]["learned_rule_uses"] for row in rows),
        },
    }
    return {**report, "evaluation_id": fingerprint(report)}


@dataclass(frozen=True)
class BrowserGymPolicyEvaluation:
    """Paired verified BrowserGym traces and their independently computed held-out scores."""

    fit: BrowserGymPolicyFit
    baseline: BrowserGymTrace
    learned: BrowserGymTrace
    _report: str = field(repr=False)

    @cached_property
    def id(self):
        return self.to_dict()["evaluation_id"]

    def to_dict(self):
        """Return the verified paired outcomes, fit binding, and score totals."""
        return load_json(self._report)

    @classmethod
    def load(cls, path: Path, *, fit: BrowserGymPolicyFit):
        """Verify a held-out report against its fit and both portable traces."""
        fit = _verified_fit(fit)
        bundle = _read_json(Path(path), _MAX_EVAL_BYTES)
        _fields(bundle, {"baseline", "learned", "report"}, "BrowserGym policy evaluation")
        baseline = _restore_bundle(bundle["baseline"])
        learned = _restore_bundle(bundle["learned"])
        report = json_text(_evaluation_report(fit, baseline, learned))
        if report != json_text(bundle["report"]):
            raise ValueError("BrowserGym held-out scores differ from the verified traces")
        return cls(fit, baseline, learned, report)

    def save(self, path: Path):
        """Verify and atomically save a held-out comparison archive."""
        verified = _verified_evaluation(self)
        _write_archive(
            Path(path),
            {
                "baseline": _archive_document(verified.baseline),
                "learned": _archive_document(verified.learned),
                "report": verified.to_dict(),
            },
            _MAX_EVAL_BYTES,
            "BrowserGym policy evaluation archive",
        )


def _verified_evaluation(result):
    fit = _verified_fit(result.fit)
    baseline, learned = _validated_evidence(result.baseline), _validated_evidence(result.learned)
    report = json_text(_evaluation_report(fit, baseline, learned))
    if report != result._report:
        raise ValueError("BrowserGym held-out scores differ from the verified traces")
    return BrowserGymPolicyEvaluation(fit, baseline, learned, report)


def evaluate_browsergym_policy_fit(
    fit: BrowserGymPolicyFit, dataset: BenchmarkDataset, plan: BrowserPlan, suite: BrowserGymSuite
) -> BrowserGymPolicyEvaluation:
    """Measure baseline and learned policies at matching, previously unseen fixture resets."""
    fit = _verified_fit(fit)
    baseline_suite, candidate_suite = _suites(fit, dataset, plan, suite)
    baseline = run_browsergym_suite(dataset, plan, baseline_suite)
    _check_novel_resets(fit, baseline.to_dict()["cases"])
    learned = run_browsergym_suite(dataset, plan, candidate_suite)
    return BrowserGymPolicyEvaluation(
        fit, baseline, learned, json_text(_evaluation_report(fit, baseline, learned))
    )


def replay_browsergym_policy_evaluation(result: BrowserGymPolicyEvaluation, *, rerun=False):
    """Verify scores offline and optionally reproduce both held-out browser runs."""
    verified = _verified_evaluation(result)
    report = {**verified.to_dict(), "rerun": None}
    if rerun:
        base = verified.baseline
        actual = evaluate_browsergym_policy_fit(verified.fit, base.dataset, base.plan, base.suite)
        report["rerun"] = {"evaluation_id": actual.id, "equal": actual.id == verified.id}
    return report
