"""Find the first behavioral difference between verified MiniWoB episodes."""

from collections import Counter
from copy import deepcopy
from itertools import zip_longest

from ._miniwob_tasks import TASKS
from .miniwob import MiniWoBSuite
from .miniwob_comparison import compare_miniwob_runs
from .model import _label, fingerprint, json_text

_FORMAT = "webagentbench.miniwob-diagnostics.v1"
_OUTCOME = ("reward", "raw_reward", "terminated")
_END = ("reason", *_OUTCOME, "truncated")
_RESET_EXCLUSIONS = {
    "reset_mismatch",
    "baseline_reset_unobserved",
    "candidate_reset_unobserved",
    "both_resets_unobserved",
}


def _fields_changed(before, after):
    return [
        field
        for field in sorted(before.keys() | after.keys())
        if field not in before
        or field not in after
        or json_text(before[field]) != json_text(after[field])
    ]


def _transition(step, previous, frames):
    if step is None:
        return None
    observed = step["after"]
    result = {
        "action": deepcopy(step["action"]),
        "previous_observation_id": fingerprint(previous),
        "observation_id": fingerprint(observed),
        **{field: observed[field] for field in _OUTCOME},
    }
    if frames:
        result.update(previous_observation=deepcopy(previous), observation=deepcopy(observed))
    return result


def _step_changes(left, right):
    if left is None or right is None:
        return ["transition"], "transition_presence_changed"
    fields = []
    if json_text(left["action"]) != json_text(right["action"]):
        fields.append("action")
    observed = _fields_changed(left["after"], right["after"])
    fields.extend(f"after.{field}" for field in observed)
    if "action" in fields:
        return fields, "action_changed"
    if any(field in _OUTCOME for field in observed):
        return fields, "outcome_changed"
    return fields, "observation_changed"


def _first_difference(baseline, candidate, frames):
    before, after = baseline["initial"], candidate["initial"]
    for position, (left, right) in enumerate(zip_longest(baseline["steps"], candidate["steps"])):
        fields, reason = _step_changes(left, right)
        if fields:
            return position, {
                "action_index": position,
                "reason": reason,
                "changed_fields": fields,
                "baseline": _transition(left, before, frames),
                "candidate": _transition(right, after, frames),
            }
        before, after = left["after"], right["after"]
    count = len(baseline["steps"])
    left = {field: baseline[field] for field in _END}
    right = {field: candidate[field] for field in _END}
    fields = _fields_changed(left, right)
    if fields:
        if frames:
            left["observation"], right["observation"] = deepcopy(before), deepcopy(after)
        return count, {
            "action_index": count,
            "reason": "end_changed",
            "changed_fields": fields,
            "baseline": left,
            "candidate": right,
        }
    return count, None


def _reset_summary(episode, frames):
    initial = episode["initial"]
    result = {
        "goal": episode["goal"],
        "observation_id": fingerprint(initial) if initial is not None else None,
    }
    if frames:
        result["observation"] = deepcopy(initial)
    return result


def _reset_difference(before, after, frames):
    fields = ["goal"] if before["goal"] != after["goal"] else []
    left, right = before["initial"], after["initial"]
    if left is not None and right is not None:
        fields.extend(f"initial.{field}" for field in _fields_changed(left, right))
    elif (left is None) != (right is None):
        fields.append("initial")
    if fields:
        return {
            "action_index": None,
            "reason": "reset_changed",
            "changed_fields": fields,
            "baseline": _reset_summary(before, frames),
            "candidate": _reset_summary(after, frames),
        }
    return None


def _diagnose(row, before, after, frames):
    left = before.get(row["baseline"]["case_id"]) if row["baseline"] is not None else None
    right = after.get(row["candidate"]["case_id"]) if row["candidate"] is not None else None
    prefix = difference = None
    if row["exclusion"] is None:
        prefix, difference = _first_difference(left, right, frames)
    elif row["exclusion"] in _RESET_EXCLUSIONS and left is not None and right is not None:
        difference = _reset_difference(left, right, frames)
    return {**row, "common_prefix_steps": prefix, "first_difference": difference}


def _selects_case(row, case_id):
    if case_id is None or case_id in row.get("planned_case_ids", {}).values():
        return True
    return any(
        arm is not None and arm["case_id"] == case_id for arm in (row["baseline"], row["candidate"])
    )


def diagnose_miniwob_runs(
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    *,
    case_id: str | None = None,
    task: str | None = None,
    allow_partial=False,
    include_frames=False,
) -> dict:
    """Locate the first changed action, observation, or outcome on each matched reset.

    Args:
        baseline_suite: Original baseline case manifest.
        baseline_trace: Recorded baseline observations and outcomes.
        candidate_suite: Original candidate case manifest.
        candidate_trace: Recorded candidate observations and outcomes.
        case_id: Optional planned or recorded case from either arm.
        task: Optional official task family to include.
        allow_partial: Use the supplied suite plans when recorded episodes are pending.
        include_frames: Include the full observations at a selected case's first difference.

    Returns:
        A reproducible diagnosis with exclusions and the shared sequence length per case.

    Raises:
        ValueError: A source, selection, or verified comparison is invalid.
    """
    if case_id is not None:
        _label(case_id, "MiniWoB diagnostic case ID")
    if task is not None and (not isinstance(task, str) or task not in TASKS):
        raise ValueError(f"Unknown MiniWoB diagnostic task {task!r}")
    if type(include_frames) is not bool or (include_frames and case_id is None):
        raise ValueError("MiniWoB diagnostic frames require an explicit case selection")
    comparison = compare_miniwob_runs(
        baseline_suite,
        baseline_trace,
        candidate_suite,
        candidate_trace,
        allow_partial=allow_partial,
        details=True,
    )
    before = {episode["id"]: episode for episode in baseline_trace["episodes"]}
    after = {episode["id"]: episode for episode in candidate_trace["episodes"]}
    cases = [
        _diagnose(row, before, after, include_frames)
        for row in comparison["cases"]
        if (task is None or row["task"] == task) and _selects_case(row, case_id)
    ]
    if not cases:
        if task is not None:
            raise ValueError(f"MiniWoB diagnostics have no selected cases for task {task!r}")
        raise ValueError(f"MiniWoB diagnostics have no planned or recorded case {case_id!r}")
    excluded = Counter(row["exclusion"] for row in cases if row["exclusion"] is not None)
    reasons = Counter(
        row["first_difference"]["reason"]
        for row in cases
        if row["exclusion"] is None and row["first_difference"] is not None
    )
    matched = len(cases) - sum(excluded.values())
    differing = sum(reasons.values())
    report = {
        "format": _FORMAT,
        "comparison_id": comparison["comparison_id"],
        "sources": comparison["sources"],
        "selected_case_id": case_id,
        "allow_partial": allow_partial,
        "coverage": {
            "selected_cases": len(cases),
            "matched_cases": matched,
            "same_behavior_cases": matched - differing,
            "differing_cases": differing,
            "exclusion_reasons": dict(sorted(excluded.items())),
            "first_difference_reasons": dict(sorted(reasons.items())),
        },
        "cases": cases,
    }
    if include_frames:
        report["include_frames"] = True
    if task is not None:
        report["selected_task"] = task
    return {**report, "diagnostics_id": fingerprint(report)}


def verify_miniwob_diagnostics(
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    report: dict,
) -> dict:
    """Recompute a saved MiniWoB diagnostic report from both original records.

    Args:
        baseline_suite: Original baseline case manifest.
        baseline_trace: Original baseline trace.
        candidate_suite: Original candidate case manifest.
        candidate_trace: Original candidate trace.
        report: Saved diagnostic analysis including any case or task selection.

    Returns:
        The verified analysis identity and selected case coverage.

    Raises:
        ValueError: The report or either source differs from verified evidence.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or "selected_case_id" not in report
        or type(report.get("allow_partial")) is not bool
    ):
        raise ValueError("Expected MiniWoB diagnostics with the original selection")
    actual = diagnose_miniwob_runs(
        baseline_suite,
        baseline_trace,
        candidate_suite,
        candidate_trace,
        case_id=report["selected_case_id"],
        task=report.get("selected_task"),
        allow_partial=report["allow_partial"],
        include_frames=report.get("include_frames", False),
    )
    if json_text(report) != json_text(actual):
        raise ValueError("MiniWoB diagnostics differ from the verified source trajectories")
    return {field: actual[field] for field in ("diagnostics_id", "comparison_id", "coverage")}
