"""Audit repeated BrowserGym Core screenshots, action chains, and outcomes."""

from collections import Counter, defaultdict
from collections.abc import Iterable

from .browser_repeats import _MAX_ARCHIVES, _case_summary, _coverage
from .browsergym import BrowserGymTrace, _validated_evidence
from .browsergym_comparison import _ENVIRONMENT_FIELDS, _outcome
from .browsergym_merge import _require_suite_subset
from .browsergym_suite import BrowserGymSuite
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-repeat-audit.v1"
_OUTCOME_FIELDS = ("status", "reward", "terminated", "truncated", "dataset_grade", "end")


def _trace_receipts(traces, planned):
    counts, observed = Counter(), defaultdict(list)
    episode_counts = {}
    expected, environment = planned, None
    for index, trace in enumerate(traces):
        if index == _MAX_ARCHIVES:
            raise ValueError(
                f"BrowserGym repeat audit accepts at most {_MAX_ARCHIVES} input archives"
            )
        if not isinstance(trace, BrowserGymTrace):
            raise ValueError("BrowserGym repeat audit requires portable trace archives")
        verified = _validated_evidence(trace)
        archive = verified.to_dict()
        current = {field: archive[field] for field in _ENVIRONMENT_FIELDS}
        if environment is not None and environment != current:
            raise ValueError(
                "BrowserGym repeat audit requires matching dataset, plan, viewport, and runtime"
            )
        environment = current
        if expected is None:
            expected = verified.suite
        if planned is None and verified.suite.id != expected.id:
            raise ValueError(
                "BrowserGym repeat audit requires the same suite or an explicit planned suite"
            )
        _require_suite_subset(expected, verified)
        dataset = {case.id: case for case in verified.dataset.cases}
        counts[verified.id] += 1
        episode_counts[verified.id] = len(verified.suite.cases)
        for case, episode in zip(verified.suite.cases, archive["cases"], strict=True):
            outcome = _outcome(episode, dataset[case.task_id])
            observed[case.case_id].append(
                (
                    fingerprint(episode["reset"]),
                    fingerprint(episode),
                    tuple(outcome[field] for field in _OUTCOME_FIELDS),
                )
            )
    if sum(counts.values()) < 2:
        raise ValueError("BrowserGym repeat audit requires at least two input archives")
    archives = [
        {
            "trace_id": trace_id,
            "occurrences": counts[trace_id],
            "episodes": episode_counts[trace_id],
        }
        for trace_id in sorted(counts)
    ]
    return expected, environment, archives, observed


def audit_browsergym_repeats(
    traces: Iterable[BrowserGymTrace],
    *,
    planned_suite: BrowserGymSuite | None = None,
    details=False,
) -> dict:
    """Measure reset and outcome stability across verified BrowserGym Core runs.

    Args:
        traces: Verified archives from the same plan, viewport, and runtime.
        planned_suite: Original suite for including cases omitted from partial archives.
        details: Include distinct resets, trajectories, and outcomes for each case.

    Returns:
        A reproducible audit of supplied trace occurrences and measured variations.

    Raises:
        ValueError: An input, option, trace count, or shared environment is invalid.
    """
    if type(details) is not bool:
        raise ValueError("BrowserGym repeat audit details must be boolean")
    if planned_suite is not None:
        if not isinstance(planned_suite, BrowserGymSuite):
            raise ValueError("BrowserGym repeat audit requires a valid planned suite")
        planned_suite = BrowserGymSuite.from_dict(planned_suite.to_dict())
    expected, environment, archives, observed = _trace_receipts(traces, planned_suite)
    total = sum(archive["occurrences"] for archive in archives)
    rows = [
        _case_summary(
            {"case_id": case.case_id, "task_id": case.task_id, "seed": case.seed},
            observed[case.case_id],
            total,
            details,
            _OUTCOME_FIELDS,
        )
        for case in expected.cases
    ]
    tasks = defaultdict(list)
    for row in rows:
        tasks[row["task_id"]].append(row)
    report = {
        "format": _FORMAT,
        "suite_id": expected.id,
        "planned_suite_id": planned_suite.id if planned_suite is not None else None,
        "environment": environment,
        "archives": archives,
        "archive_occurrences": total,
        "distinct_trace_ids": len(archives),
        "details": details,
        "overall": _coverage(rows),
        "tasks": {task: _coverage(selected) for task, selected in sorted(tasks.items())},
    }
    if details:
        report["cases"] = rows
    return {**report, "audit_id": fingerprint(report)}


def verify_browsergym_repeat_audit(
    traces: Iterable[BrowserGymTrace],
    report: dict,
    *,
    planned_suite: BrowserGymSuite | None = None,
) -> dict:
    """Recompute a saved BrowserGym repeat audit against its source archives.

    Args:
        traces: All original archives including repeated input occurrences.
        report: Recorded repeatability audit and original selection.
        planned_suite: Original case plan if used to include pending cases.

    Returns:
        The verified audit, suite, and episode coverage.

    Raises:
        ValueError: The report differs from the original planned suite and verified archives.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or type(report.get("details")) is not bool
    ):
        raise ValueError("Expected a BrowserGym repeat audit with its original options")
    actual = audit_browsergym_repeats(
        traces, planned_suite=planned_suite, details=report["details"]
    )
    if json_text(report) != json_text(actual):
        raise ValueError("BrowserGym repeat audit differs from its verified input archives")
    return {
        field: actual[field]
        for field in (
            "audit_id",
            "suite_id",
            "archive_occurrences",
            "distinct_trace_ids",
            "overall",
        )
    }
