"""Paired statistics from verified local browser benchmark traces."""

from collections import Counter, defaultdict
from math import comb

from .benchmark import BenchmarkDataset
from .browser import (
    BrowserOutcome,
    BrowserPlan,
    BrowserRun,
    _validate_timeout,
    _verify_outcome,
)
from .browser_episode import EpisodeTask
from .model import _fields, _label, fingerprint, json_text

_TRACE_FIELDS = {
    "schema_version",
    "plan_id",
    "browser",
    "timeout_ms",
    "prediction_id",
    "predictions",
    "outcomes",
    "run_id",
}
_UNATTEMPTED = frozenset({"not_planned", "missing"})
_RECORDED = frozenset({"passed", "incorrect", "invalid"})


def _validated_plan(dataset, plan):
    if (
        type(plan) is BrowserPlan
        and plan.__dict__.get("_manifest_validated") is True
    ):
        plan.require_dataset(dataset)
        return plan
    bodies = {fixture.path: fixture.body for fixture in plan.fixtures}
    verified = BrowserPlan._from_manifest(plan.to_dict(), bodies.__getitem__)
    verified.require_dataset(dataset)
    return verified


def _read_run(plan, trace, *, role, allow_partial):
    if type(trace) is BrowserRun and trace._validated_plan_id == plan.id and (
        allow_partial or len(trace.outcomes) == len(plan.tasks)
    ):
        return trace, trace._run_id_value(), trace._outcome_map()
    if isinstance(trace, BrowserRun):
        trace = trace.to_dict()
    _fields(trace, _TRACE_FIELDS, f"{role} browser run trace")
    if (
        type(trace["schema_version"]) is not int
        or trace["schema_version"] != plan.schema_version
        or trace["plan_id"] != plan.id
    ):
        raise ValueError(f"{role} browser trace does not match its plan version or checksum")
    _validate_timeout(trace["timeout_ms"])
    _fields(trace["browser"], {"engine", "version"}, f"{role} trace browser")
    if trace["browser"]["engine"] != "chromium":
        raise ValueError(f"{role} browser trace uses an unknown engine")
    version = _label(trace["browser"]["version"], f"{role} Chromium version")
    raw_outcomes = trace["outcomes"]
    if not isinstance(raw_outcomes, list) or len(raw_outcomes) > len(plan.tasks):
        raise ValueError(f"{role} browser trace has an invalid outcome count")
    if not allow_partial and len(raw_outcomes) != len(plan.tasks):
        raise ValueError(f"{role} browser trace has missing planned outcomes")

    tasks = {task.case_id: task for task in plan.tasks}
    documents = {fixture.path for fixture in plan.fixtures if fixture.resource[1] == "document"}
    outcomes = {}
    previous = None
    for raw in raw_outcomes:
        outcome = BrowserOutcome._from_dict(raw)
        task = tasks.get(outcome.case_id)
        if task is None:
            raise ValueError(f"{role} trace contains unplanned case {outcome.case_id!r}")
        if previous is not None and outcome.case_id <= previous:
            raise ValueError(f"{role} trace outcomes must be unique and in plan order")
        _verify_outcome(task, outcome, documents)
        outcomes[outcome.case_id] = outcome
        previous = outcome.case_id

    run = BrowserRun(
        plan.dataset_id,
        plan.id,
        version,
        trace["timeout_ms"],
        tuple(outcomes.values()),
        plan.schema_version,
    )
    if json_text(run.to_dict()) != json_text(trace):
        raise ValueError(f"{role} trace predictions or checksums differ from its outcomes")
    run._mark_validated(plan.id)
    return run, trace["run_id"], outcomes


def _result_observation(task):
    if not isinstance(task, EpisodeTask):
        return task.observation
    return next(item.observation for item in task.observations if item.name == task.result)


def _episode_grading(task):
    names = {item.name: item for item in task.observations}

    def conditions(items):
        return frozenset(
            (
                names[item.observation].observation,
                names[item.observation].optional,
                item.op,
                item.value,
            )
            for item in items
        )

    return (
        task.max_steps,
        names[task.result].optional,
        conditions(task.success),
        conditions(task.failure),
    )


def _check_comparable(baseline, baseline_run, candidate, candidate_run):
    before_fixtures = [fixture.to_dict() for fixture in baseline.fixtures]
    after_fixtures = [fixture.to_dict() for fixture in candidate.fixtures]
    if before_fixtures != after_fixtures:
        raise ValueError("Browser runs must use the same fixture paths and checksums")
    if baseline_run.browser_version != candidate_run.browser_version:
        raise ValueError("Browser runs must use the same Chromium version")
    if baseline_run.timeout_ms != candidate_run.timeout_ms:
        raise ValueError("Browser runs must use the same per-case timeout")
    before = {task.case_id: task for task in baseline.tasks}
    after = {task.case_id: task for task in candidate.tasks}
    for case_id in sorted(before.keys() & after.keys()):
        left, right = before[case_id], after[case_id]
        if left.page != right.page or _result_observation(left) != _result_observation(right):
            raise ValueError(f"Browser case {case_id!r} has different pages or result observations")
        if isinstance(left, EpisodeTask) and isinstance(right, EpisodeTask):
            if _episode_grading(left) != _episode_grading(right):
                raise ValueError(f"Browser case {case_id!r} has different grading or step budgets")
    return fingerprint(before_fixtures), before, after


def _case_result(case, task, outcome):
    if task is None:
        return {"status": "not_planned"}
    if outcome is None:
        return {"status": "missing"}
    if outcome.error is None:
        return {"status": case.score(outcome.value), "value": outcome.value}
    status = outcome.error if outcome.error in ("terminal_failure", "timeout") else "failed"
    result = {"status": status, "error": outcome.error, "stage": outcome.stage}
    if status == "terminal_failure":
        value = dict(outcome.episode.steps[-1].observations)[task.result]
        if value is not None:
            result.update(value=value, score=case.score(value))
    return result


def _score(row):
    return row.get("score", row["status"])


def _binary_pair(before, after):
    if before == "passed":
        return "both_passed" if after == "passed" else "regressed"
    return "improved" if after == "passed" else "both_unsuccessful"


def _paired_stats(counts):
    pairs = sum(counts.values())
    improved, regressed = counts["improved"], counts["regressed"]
    discordant = improved + regressed
    minimum = min(improved, regressed)
    numerator = min(2**discordant, 2 * sum(comb(discordant, k) for k in range(minimum + 1)))
    return {
        "pairs": pairs,
        "both_passed": counts["both_passed"],
        "both_unsuccessful": counts["both_unsuccessful"],
        "improved": improved,
        "regressed": regressed,
        "baseline_pass_rate": (counts["both_passed"] + regressed) / pairs if pairs else None,
        "candidate_pass_rate": (counts["both_passed"] + improved) / pairs if pairs else None,
        "pass_rate_delta": (improved - regressed) / pairs if pairs else None,
        "exact_mcnemar_p": numerator / 2**discordant if pairs else None,
    }


def _arm_stats(rows):
    statuses = Counter(row["status"] for row in rows)
    scores = Counter(_score(row) for row in rows)
    planned = len(rows) - statuses["not_planned"]
    attempted = planned - statuses["missing"]
    recorded = sum(statuses[state] for state in _RECORDED)
    scored = sum(scores[state] for state in _RECORDED)
    errors = Counter(row["error"] for row in rows if "error" in row)
    return {
        "planned": planned,
        "not_planned": statuses["not_planned"],
        "attempted": attempted,
        "recorded": recorded,
        "scored": scored,
        "passed": scores["passed"],
        "incorrect": scores["incorrect"],
        "invalid": scores["invalid"],
        "terminal_failure": statuses["terminal_failure"],
        "timeout": statuses["timeout"],
        "failed": statuses["failed"],
        "missing": statuses["missing"],
        "errors": dict(sorted(errors.items())),
        "attempt_coverage": attempted / planned if planned else None,
        "score_coverage": scored / planned if planned else None,
        "pass_rate": scores["passed"] / attempted if attempted else None,
    }


def _cohort_stats(rows):
    attempted, scored, overlap = Counter(), Counter(), Counter()
    for row in rows:
        before, after = row["baseline"], row["candidate"]
        observed_before, observed_after = (
            before["status"] not in _UNATTEMPTED,
            after["status"] not in _UNATTEMPTED,
        )
        before_score, after_score = _score(before), _score(after)
        overlap[(observed_before, observed_after)] += 1
        if observed_before and observed_after:
            attempted[_binary_pair(before_score, after_score)] += 1
        if before_score in _RECORDED and after_score in _RECORDED:
            scored[_binary_pair(before_score, after_score)] += 1
    return {
        "dataset_cases": len(rows),
        "baseline": _arm_stats([row["baseline"] for row in rows]),
        "candidate": _arm_stats([row["candidate"] for row in rows]),
        "overlap": {
            "planned_both": sum(
                row["baseline"]["status"] != "not_planned"
                and row["candidate"]["status"] != "not_planned"
                for row in rows
            ),
            "attempted_both": overlap[(True, True)],
            "attempted_baseline_only": overlap[(True, False)],
            "attempted_candidate_only": overlap[(False, True)],
            "attempted_neither": overlap[(False, False)],
        },
        "paired": _paired_stats(attempted),
        "scored_paired": _paired_stats(scored),
    }


def compare_browser_runs(
    dataset: BenchmarkDataset,
    baseline_plan: BrowserPlan,
    baseline_trace: BrowserRun | dict,
    candidate_plan: BrowserPlan,
    candidate_trace: BrowserRun | dict,
    *,
    allow_partial=False,
    details=False,
) -> dict:
    """Compare case instances and task groups with exact paired McNemar tests.

    A case ID can identify an individual seed. The comparison verifies both
    complete run hashes and each outcome against its own plan. Shared fixtures,
    scoring signals and budgets remain comparable across different policies.
    An attempted pair includes timed-out or failed executions. The scored-only
    view counts recorded answers and verified result signals from terminal
    failures. Runtime status remains visible even when its result matches the
    dataset. Missing outcomes are excluded from both tests. Exact p-values
    assume independent pairs.

    Args:
        dataset: Shared benchmark with case expectations and task groups.
        baseline_plan: Plan used by the baseline runtime.
        baseline_trace: Baseline BrowserRun or the exported trace dictionary.
        candidate_plan: Plan used by the candidate runtime.
        candidate_trace: Candidate BrowserRun or the exported trace dictionary.
        allow_partial: Accept trace exports that omit pending planned outcomes.
        details: Include the status and result of each case in both runs.

    Returns:
        Identified runs, coverage measures, and overall and per-group paired statistics.

    Raises:
        ValueError: An input is malformed or the run environments are incomparable.
    """
    if not isinstance(dataset, BenchmarkDataset):
        raise ValueError("Browser comparison requires a benchmark dataset")
    if not isinstance(baseline_plan, BrowserPlan) or not isinstance(candidate_plan, BrowserPlan):
        raise ValueError("Browser comparison requires a plan for each run")
    dataset = BenchmarkDataset.from_dict(dataset.to_dict())
    baseline_plan = _validated_plan(dataset, baseline_plan)
    candidate_plan = _validated_plan(dataset, candidate_plan)
    return _compare_browser_runs(
        dataset,
        baseline_plan,
        baseline_trace,
        candidate_plan,
        candidate_trace,
        allow_partial=allow_partial,
        details=details,
    )


def _compare_browser_runs(
    dataset,
    baseline_plan,
    baseline_trace,
    candidate_plan,
    candidate_trace,
    *,
    allow_partial=False,
    details=False,
    checked=None,
    case_results=None,
):
    baseline, baseline_id, before = _read_run(
        baseline_plan,
        baseline_trace,
        role="Baseline",
        allow_partial=allow_partial,
    )
    candidate, candidate_id, after = _read_run(
        candidate_plan,
        candidate_trace,
        role="Candidate",
        allow_partial=allow_partial,
    )
    if checked is None:
        fixture_id, baseline_cases, candidate_cases = _check_comparable(
            baseline_plan,
            baseline,
            candidate_plan,
            candidate,
        )
    else:
        fixture_id, baseline_cases, candidate_cases = checked
    rows = []
    groups = defaultdict(list)
    if case_results is None:
        baseline_results = candidate_results = None
    else:
        baseline_results, candidate_results = case_results
    for case in dataset.cases:
        row = {
            "id": case.id,
            "group": case.group,
            "baseline": (
                _case_result(case, baseline_cases.get(case.id), before.get(case.id))
                if baseline_results is None
                else baseline_results[case.id]
            ),
            "candidate": (
                _case_result(case, candidate_cases.get(case.id), after.get(case.id))
                if candidate_results is None
                else candidate_results[case.id]
            ),
        }
        rows.append(row)
        groups[case.group].append(row)

    report = {
        "schema_version": 1,
        "dataset_id": dataset.id,
        "dataset_name": dataset.name,
        "fixture_id": fixture_id,
        "browser": {"engine": "chromium", "version": baseline.browser_version},
        "timeout_ms": baseline.timeout_ms,
        "runs": {
            "baseline": {
                "run_id": baseline_id,
                "plan_id": baseline.plan_id,
                "prediction_id": baseline._prediction_id_value(),
                "schema_version": baseline.schema_version,
            },
            "candidate": {
                "run_id": candidate_id,
                "plan_id": candidate.plan_id,
                "prediction_id": candidate._prediction_id_value(),
                "schema_version": candidate.schema_version,
            },
        },
        **_cohort_stats(rows),
        "groups": {name: _cohort_stats(group) for name, group in sorted(groups.items())},
    }
    report["comparison_id"] = fingerprint(report)
    if details:
        report["cases"] = rows
    return report
