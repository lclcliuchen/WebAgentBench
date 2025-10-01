"""Audit repeatability across verified runs of the same official MiniWoB suite."""

from collections import Counter, defaultdict
from collections.abc import Iterable

from ._miniwob_tasks import MINIWOB_REVISION
from .miniwob import MiniWoBSuite, _episode_outcome, replay_miniwob
from .model import fingerprint, json_text

_FORMAT = "agentlab.miniwob-repeat-audit.v1"
_MAX_ARCHIVES = 32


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
                    outcome["status"],
                    outcome["raw_reward"],
                    outcome["reason"],
                )
            )
    if sum(archives.values()) < 2:
        raise ValueError("MiniWoB repeat audit requires at least two input archives")
    sources = [
        {"run_id": run_id, "occurrences": archives[run_id], "episodes": episode_counts[run_id]}
        for run_id in sorted(archives)
    ]
    return runtime, sources, observations


def _reset_groups(observations):
    groups = defaultdict(list)
    for reset_id, identity, state, reward, reason in observations:
        groups[reset_id].append((identity, state, reward, reason))
    result = []
    for reset, entries in sorted(groups.items(), key=lambda item: item[0] or ""):
        trajectories = Counter(identity for identity, *_ in entries)
        outcomes = Counter((state, reward, reason) for _, state, reward, reason in entries)
        result.append(
            {
                "reset_id": reset,
                "episodes": len(entries),
                "trajectories": [
                    {"episode_id": identity, "occurrences": count}
                    for identity, count in sorted(trajectories.items())
                ],
                "outcomes": [
                    {"status": state, "raw_reward": reward, "reason": reason, "occurrences": count}
                    for (state, reward, reason), count in sorted(
                        outcomes.items(), key=lambda item: json_text(item[0])
                    )
                ],
            }
        )
    return result


def _case_summary(case, observations, total, details):
    recorded = len(observations)
    groups = _reset_groups(observations)
    observed = [group for group in groups if group["reset_id"] is not None]
    repeated = any(group["episodes"] > 1 for group in observed)
    result = {
        "case_id": case.identifier,
        "task": case.task,
        "seed": case.seed,
        "recorded_episodes": recorded,
        "missing_episodes": total - recorded,
        "unobserved_resets": sum(
            group["episodes"] for group in groups if group["reset_id"] is None
        ),
        "observed_reset_variants": len(observed),
        "repeated_observed_reset": repeated,
        "trajectory_variation_at_same_reset": any(
            len(group["trajectories"]) > 1 for group in observed
        ),
        "outcome_variation_at_same_reset": any(len(group["outcomes"]) > 1 for group in observed),
        "identical_recorded_episodes": (
            recorded == total
            and repeated
            and len(groups) == 1
            and len(groups[0]["trajectories"]) == 1
        ),
    }
    if details:
        result["resets"] = groups
    return result


def _coverage(rows):
    return {
        "planned_cases": len(rows),
        "recorded_episodes": sum(row["recorded_episodes"] for row in rows),
        "missing_episodes": sum(row["missing_episodes"] for row in rows),
        "cases_with_unobserved_resets": sum(row["unobserved_resets"] > 0 for row in rows),
        "cases_with_repeated_resets": sum(row["repeated_observed_reset"] for row in rows),
        "cases_with_reset_variation": sum(row["observed_reset_variants"] > 1 for row in rows),
        "cases_with_trajectory_variation_at_same_reset": sum(
            row["trajectory_variation_at_same_reset"] for row in rows
        ),
        "cases_with_outcome_variation_at_same_reset": sum(
            row["outcome_variation_at_same_reset"] for row in rows
        ),
        "cases_with_identical_episodes": sum(row["identical_recorded_episodes"] for row in rows),
    }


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
        _case_summary(case, observations[case.identifier], total, details) for case in suite.cases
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
