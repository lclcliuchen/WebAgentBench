"""Compare measured attempts for identical official MiniWoB episodes."""

from collections import Counter, defaultdict

from .browsergym_execution import _elapsed_summary
from .miniwob_store import MiniWoBRunStore
from .model import _fields, fingerprint, json_text

_FORMAT = "webagentbench.miniwob-execution-comparison.v1"
_ARMS = ("baseline", "candidate")
_CASE_FIELDS = ("state", "outcome", "episode_fingerprint", "completion_timing", "worker_failures")


def _exclusion(before, after, same_runtime):
    incomplete = [arm for arm, row in zip(_ARMS, (before, after)) if row["outcome"] is None]
    if incomplete:
        return f"{incomplete[0]}_incomplete" if len(incomplete) == 1 else "both_incomplete"
    if not same_runtime:
        return "runtime_mismatch"
    if before["episode_fingerprint"] != after["episode_fingerprint"]:
        return "episode_mismatch"
    if before["outcome"]["reset_id"] is None:
        return "reset_unobserved"
    unmeasured = [
        arm for arm, row in zip(_ARMS, (before, after)) if row["completion_timing"] is None
    ]
    if unmeasured:
        return f"{unmeasured[0]}_unmeasured" if len(unmeasured) == 1 else "both_unmeasured"
    return None


def _case_pair(before, after, same_runtime):
    reason = _exclusion(before, after, same_runtime)
    return {
        "position": before["position"],
        "case_id": before["case_id"],
        "task": before["task"],
        "seed": before["seed"],
        "baseline": {name: before[name] for name in _CASE_FIELDS},
        "candidate": {name: after[name] for name in _CASE_FIELDS},
        "exclusion": reason,
        "elapsed_delta_us": (
            after["completion_timing"]["elapsed_us"] - before["completion_timing"]["elapsed_us"]
            if reason is None
            else None
        ),
    }


def _arm_counts(cases):
    states = Counter(case["state"] for case in cases)
    outcomes = Counter(case["outcome"]["status"] for case in cases if case["outcome"] is not None)
    failures = [case["worker_failures"] for case in cases]
    return {
        "case_states": dict(sorted(states.items())),
        "episode_outcomes": dict(sorted(outcomes.items())),
        "measured_episodes": sum(case["completion_timing"] is not None for case in cases),
        "worker_failures": {
            field: sum(summary[field] for summary in failures)
            for field in ("recorded", "measured", "without_timing", "total_us")
        },
    }


def _summarize(rows):
    comparable = [row for row in rows if row["exclusion"] is None]
    excluded = Counter(row["exclusion"] for row in rows if row["exclusion"] is not None)
    deltas = [row["elapsed_delta_us"] for row in comparable]
    measured = {
        arm: _elapsed_summary(
            len(comparable), [row[arm]["completion_timing"]["elapsed_us"] for row in comparable]
        )
        for arm in _ARMS
    }
    return {
        "planned_cases": len(rows),
        "comparable_cases": len(comparable),
        "exclusions": dict(sorted(excluded.items())),
        "arms": {arm: _arm_counts([row[arm] for row in rows]) for arm in _ARMS},
        "paired_elapsed_us": measured,
        "candidate_minus_baseline_us": _elapsed_summary(len(deltas), deltas),
        "directions": {
            "faster": sum(delta < 0 for delta in deltas),
            "slower": sum(delta > 0 for delta in deltas),
            "tied": sum(delta == 0 for delta in deltas),
        },
    }


def compare_miniwob_execution(
    baseline: MiniWoBRunStore, candidate: MiniWoBRunStore, *, shard=(0, 1), details=False
) -> dict:
    """Compare case durations from two verified snapshots of the same official workload.

    Args:
        baseline: Queue containing the reference execution.
        candidate: Queue containing the execution under review.
        shard: Zero-based shard index and count in the original case order.
        details: Include the timing, outcome, and eligibility of each case.

    Returns:
        A content-addressed comparison with time deltas and evidence coverage.

    Raises:
        ValueError: The queues represent different workloads or their evidence is invalid.
    """
    if type(details) is not bool:
        raise ValueError("MiniWoB execution comparison details selection must be boolean")
    before = baseline.execution_report(shard=shard, details=True, include_cases=True)
    after = candidate.execution_report(shard=shard, details=True, include_cases=True)
    if before["workload_id"] != after["workload_id"]:
        raise ValueError("MiniWoB execution comparison requires the same sealed workload")
    same_runtime = before["runtime"] == after["runtime"]
    rows = [
        _case_pair(old, new, same_runtime)
        for old, new in zip(before["cases"], after["cases"], strict=True)
    ]
    by_task = defaultdict(list)
    for row in rows:
        by_task[row["task"]].append(row)
    report = {
        "format": _FORMAT,
        "suite_id": before["suite_id"],
        "workload_id": before["workload_id"],
        "shard": before["shard"],
        "details": details,
        "evidence": {
            arm: {name: report[name] for name in ("runtime", "report_id")}
            for arm, report in zip(_ARMS, (before, after), strict=True)
        },
        "totals": _summarize(rows),
        "tasks": {task: _summarize(cases) for task, cases in sorted(by_task.items())},
    }
    if details:
        report["cases"] = rows
    return {**report, "comparison_id": fingerprint(report)}


def verify_miniwob_execution_comparison(
    baseline: MiniWoBRunStore, candidate: MiniWoBRunStore, report: dict
) -> dict:
    """Recompute a saved execution comparison from both original queues.

    Args:
        baseline: Queue containing the reference execution.
        candidate: Queue containing the execution under review.
        report: Previously saved report to verify with its recorded options.

    Returns:
        The verified comparison, workload, and per-queue report identities.

    Raises:
        ValueError: The comparison is invalid or differs from the verified queue records.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or type(report.get("details")) is not bool
    ):
        raise ValueError("Expected a MiniWoB execution comparison with its original options")
    shard = report.get("shard")
    _fields(shard, {"index", "count"}, "MiniWoB execution comparison shard")
    expected = compare_miniwob_execution(
        baseline, candidate, shard=(shard["index"], shard["count"]), details=report["details"]
    )
    if json_text(report) != json_text(expected):
        raise ValueError("MiniWoB execution comparison differs from the verified queue records")
    return {
        "comparison_id": expected["comparison_id"],
        "suite_id": expected["suite_id"],
        "workload_id": expected["workload_id"],
        "report_ids": {
            arm: evidence["report_id"] for arm, evidence in expected["evidence"].items()
        },
    }
