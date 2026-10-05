"""Locate the first behavioral difference in paired native BrowserGym cases."""

from collections import Counter
from itertools import zip_longest

from .browsergym import BrowserGymTrace
from .browsergym_comparison import _paired_traces
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-diagnostics.v1"
_OUTCOME_FIELDS = ("reward", "terminated", "truncated")
_STATE_FIELDS = ("page", "status", "answer", "values", "accessibility", "image_id")


def _changes(before, after):
    if before is None or after is None:
        return "transition_presence_changed", ["transition"]

    left, right = before["observation"], after["observation"]
    action = ["action"] if before["action"] != after["action"] else []
    outcome = [field for field in _OUTCOME_FIELDS if before[field] != after[field]]
    state = []
    if json_text(left) != json_text(right):
        state = [
            field for field in _STATE_FIELDS if json_text(left[field]) != json_text(right[field])
        ]
    fields = [*action, *outcome, *(f"observation.{field}" for field in state)]
    if action:
        return "action_changed", fields
    if outcome:
        return "outcome_changed", fields
    if state:
        return ("screenshot_changed" if state == ["image_id"] else "observation_changed"), fields
    return None, fields


def _transition(step, previous):
    if step is None:
        return None
    observation = step["observation"]
    return {
        "action_id": step["action"],
        "before_observation_id": fingerprint(previous),
        "after_observation_id": fingerprint(observation),
        "before_image_id": previous["image_id"],
        "after_image_id": observation["image_id"],
        "decision": step.get("decision"),
        **{key: step[key] for key in _OUTCOME_FIELDS},
    }


def _first_difference(baseline, candidate):
    previous, current = baseline["reset"], candidate["reset"]
    for index, (left, right) in enumerate(zip_longest(baseline["steps"], candidate["steps"])):
        reason, fields = _changes(left, right)
        if reason is not None:
            return index, {
                "action_index": index,
                "reason": reason,
                "changed_fields": fields,
                "baseline": _transition(left, previous),
                "candidate": _transition(right, current),
            }
        previous, current = left["observation"], right["observation"]
    count = len(baseline["steps"])
    if baseline["end"] != candidate["end"]:
        return count, {
            "action_index": count,
            "reason": "end_changed",
            "changed_fields": ["end"],
            "baseline": None,
            "candidate": None,
        }
    return count, None


def diagnose_browsergym_traces(
    baseline: BrowserGymTrace, candidate: BrowserGymTrace, *, case_id: str | None = None
) -> dict:
    """Trace the shared behavioral prefix and first changed transition on each matched reset."""
    previous, current, before, after, rows = _paired_traces(baseline, candidate)
    diagnoses, reasons, exclusions = [], Counter(), Counter()
    for row in rows:
        key = row["case_id"]
        if case_id is not None and case_id != key:
            continue
        prefix = difference = None
        if row["exclusion"] is None:
            prefix, difference = _first_difference(before[key], after[key])
            if difference is not None:
                reasons[difference["reason"]] += 1
        else:
            exclusions[row["exclusion"]] += 1
        diagnoses.append({**row, "common_prefix_steps": prefix, "first_difference": difference})
    if not diagnoses:
        raise ValueError(f"BrowserGym diagnostics have no recorded case {case_id!r}")
    matched = len(diagnoses) - sum(exclusions.values())
    changed = sum(reasons.values())
    report = {
        "format": _FORMAT,
        "baseline_trace_id": previous["trace_id"],
        "candidate_trace_id": current["trace_id"],
        "selected_case_id": case_id,
        "coverage": {
            "selected_cases": len(diagnoses),
            "matched_cases": matched,
            "differing_cases": changed,
            "same_behavior_cases": matched - changed,
            "exclusion_reasons": dict(sorted(exclusions.items())),
            "first_difference_reasons": dict(sorted(reasons.items())),
        },
        "cases": diagnoses,
    }
    return {**report, "diagnostics_id": fingerprint(report)}


def verify_browsergym_diagnostics(
    baseline: BrowserGymTrace, candidate: BrowserGymTrace, report: dict
) -> dict:
    """Recompute a stored native diagnostic report using its original case scope."""
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or "selected_case_id" not in report
    ):
        raise ValueError("Expected BrowserGym diagnostics with the original case selection")
    actual = diagnose_browsergym_traces(baseline, candidate, case_id=report["selected_case_id"])
    if json_text(report) != json_text(actual):
        raise ValueError("BrowserGym diagnostics differ from recomputed evidence")
    return {
        key: actual[key]
        for key in ("diagnostics_id", "baseline_trace_id", "candidate_trace_id", "coverage")
    }
