"""Audit repeatability across verified runs of the same official MiniWoB suite."""

from collections import Counter, defaultdict
from collections.abc import Iterable

from ._miniwob_tasks import MINIWOB_REVISION
from .browser_repeats import _MAX_ARCHIVES, _case_summary, _coverage
from .miniwob import MiniWoBSuite, _episode_outcome, replay_miniwob
from .model import fingerprint, json_text

_FORMAT = "webagentbench.miniwob-repeat-audit.v1"
_OUTCOME_FIELDS = ("status", "raw_reward", "reason")


def _receipts(suite, traces, allow_partial):
    archives, observations = Counter(), defaultdict(list)
    episode_counts = {}
    runtime = None
    for index, trace in enumerate(traces):
        if index == _MAX_ARCHIVES:
            raise ValueError(f"MiniWoB repeat audit accepts at most {_MAX_ARCHIVES} input archives")
        receipt = replay_miniwob(suite, trace, allow_partial=allow_partial)
        if runtime is not None and runtime != trace["runtime"]:
            raise ValueError("MiniWoB repeat audit requires the same recorded runtime")
        runtime = dict(trace["runtime"])
        run_id = receipt["run_id"]
        archives[run_id] += 1
        episode_counts[run_id] = receipt["episodes"]
        for episode in trace["episodes"]:
            outcome = _episode_outcome(episode)
            observations[episode["id"]].append(
                (
                    outcome["reset_id"],
                    fingerprint(episode),
                    tuple(outcome[field] for field in _OUTCOME_FIELDS),
                )
            )
    if sum(archives.values()) < 2:
        raise ValueError("MiniWoB repeat audit requires at least two input archives")
    sources = [
        {"run_id": run_id, "occurrences": archives[run_id], "episodes": episode_counts[run_id]}
        for run_id in sorted(archives)
    ]
    return runtime, sources, observations


def audit_miniwob_repeats(
    suite: MiniWoBSuite, traces: Iterable[dict], *, allow_partial=False, details=False
) -> dict:
    """Measure reset, trajectory, and outcome stability across recorded runs.

    Args:
        suite: Original case manifest shared by all runs.
        traces: Recorded runs from the same official MiniWoB runtime.
        allow_partial: Include planned but unrecorded episodes in the audit.
        details: Include per-case reset, trajectory, and outcome counts.

    Returns:
        A reproducible audit of all input occurrences and measured variations.

    Raises:
        ValueError: The options, number of archives, evidence, or runtime is invalid.
    """
    if not isinstance(suite, MiniWoBSuite):
        raise ValueError("MiniWoB repeat audit requires a planned suite")
    if type(details) is not bool or type(allow_partial) is not bool:
        raise ValueError("MiniWoB repeat audit options must be boolean")
    suite = MiniWoBSuite.from_dict(suite.to_dict())
    runtime, sources, observations = _receipts(suite, traces, allow_partial)
    total = sum(source["occurrences"] for source in sources)
    rows = [
        _case_summary(
            {"case_id": case.identifier, "task": case.task, "seed": case.seed},
            observations[case.identifier],
            total,
            details,
            _OUTCOME_FIELDS,
        )
        for case in suite.cases
    ]
    tasks = defaultdict(list)
    for row in rows:
        tasks[row["task"]].append(row)
    report = {
        "format": _FORMAT,
        "miniwob_revision": MINIWOB_REVISION,
        "suite_id": suite.id,
        "runtime": runtime,
        "archives": sources,
        "archive_occurrences": total,
        "distinct_run_ids": len(sources),
        "allow_partial": allow_partial,
        "details": details,
        "overall": _coverage(rows),
        "tasks": {task: _coverage(selected) for task, selected in sorted(tasks.items())},
    }
    if details:
        report["cases"] = rows
    return {**report, "audit_id": fingerprint(report)}


def verify_miniwob_repeat_audit(suite: MiniWoBSuite, traces: Iterable[dict], report: dict) -> dict:
    """Recompute a saved repeat audit from every original archive.

    Args:
        suite: Original suite shared by all runs.
        traces: Original verified traces, including repeated occurrences.
        report: Saved repeatability audit with its original options.

    Returns:
        The verified audit identity and input and episode coverage.

    Raises:
        ValueError: The report or source evidence differs from the recomputed audit.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or type(report.get("allow_partial")) is not bool
        or type(report.get("details")) is not bool
    ):
        raise ValueError("Expected a MiniWoB repeat audit with the original options")
    expected = audit_miniwob_repeats(
        suite, traces, allow_partial=report["allow_partial"], details=report["details"]
    )
    if json_text(report) != json_text(expected):
        raise ValueError("MiniWoB repeat audit differs from its verified input archives")
    return {
        field: expected[field]
        for field in ("audit_id", "suite_id", "archive_occurrences", "distinct_run_ids", "overall")
    }
