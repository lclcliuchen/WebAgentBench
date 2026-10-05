"""Locate the first behavioral difference in verified BrowserGym model traces."""

from collections import Counter, defaultdict
from itertools import zip_longest

from .browsergym_comparison import compare_browsergym_traces
from .browsergym_model import BrowserGymModelRun
from .browsergym_model_call_table import _decision_rows
from .browsergym_model_comparison import _case_inventory, _paired_rows, _verified_arm
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-model-diagnostics.v1"


def _grouped_decisions(run, selected):
    cases = {case.case_id: case for case in run.source_suite.cases if case.case_id in selected}
    grouped = defaultdict(list)
    for row in _decision_rows(run, cases):
        grouped[row["case_id"]].append(row)
    return grouped


def _first_difference(baseline, candidate, stops):
    for position, (before, after) in enumerate(zip_longest(baseline, candidate)):
        if before is None or after is None:
            reason = "call_presence_changed"
        elif before["action_id"] != after["action_id"]:
            reason = "action_changed"
        elif before["transition"] != after["transition"]:
            reason = "transition_changed"
        else:
            continue
        return position, {
            "step": position,
            "reason": reason,
            "baseline": before,
            "candidate": after,
        }
    shared = len(baseline)
    difference = None
    if stops["baseline"] != stops["candidate"]:
        difference = {
            "step": shared,
            "reason": "stop_changed",
            "baseline": None,
            "candidate": None,
        }
    return shared, difference


def diagnose_browsergym_model_runs(
    baseline: BrowserGymModelRun, candidate: BrowserGymModelRun, *, case_id: str | None = None
) -> dict:
    """Find the shared behavioral prefix and first differing exchange for paired cases."""
    before, old_rates = _verified_arm(baseline, None)
    after, new_rates = _verified_arm(candidate, None)
    native = compare_browsergym_traces(before.trace, after.trace, details=True)
    old_cases, new_cases = _case_inventory(before, old_rates), _case_inventory(after, new_rates)
    selected = [
        row
        for row in _paired_rows(native, old_cases, new_cases)
        if case_id is None or row["case_id"] == case_id
    ]
    if not selected:
        raise ValueError(f"BrowserGym model diagnostics have no planned case {case_id!r}")
    included = {row["case_id"] for row in selected if row["exclusion"] is None}
    previous, current = _grouped_decisions(before, included), _grouped_decisions(after, included)
    diagnoses = []
    reasons = Counter()
    exclusions = Counter()
    for row in selected:
        key = row["case_id"]
        stops = {
            arm: None if row[arm] is None else row[arm]["model_stop"]
            for arm in ("baseline", "candidate")
        }
        counts = {
            arm: None if row[arm] is None else len(row[arm]["exchanges"])
            for arm in ("baseline", "candidate")
        }
        prefix = difference = None
        if row["exclusion"] is None:
            prefix, difference = _first_difference(previous[key], current[key], stops)
            if difference is not None:
                reasons[difference["reason"]] += 1
        else:
            exclusions[row["exclusion"]] += 1
        diagnoses.append(
            {
                "case_id": key,
                "task_id": row["task_id"],
                "seeds": {
                    arm: None if row[arm] is None else row[arm]["seed"]
                    for arm in ("baseline", "candidate")
                },
                "exclusion": row["exclusion"],
                "model_stops": stops,
                "exchange_counts": counts,
                "common_prefix_calls": prefix,
                "first_difference": difference,
            }
        )
    differing = sum(reasons.values())
    report = {
        "format": _FORMAT,
        "baseline_model_run_id": before.id,
        "candidate_model_run_id": after.id,
        "native_comparison_id": native["comparison_id"],
        "selected_case_id": case_id,
        "coverage": {
            "selected_cases": len(selected),
            "matched_cases": len(included),
            "differing_cases": differing,
            "same_behavior_cases": len(included) - differing,
            "exclusion_reasons": dict(sorted(exclusions.items())),
            "first_difference_reasons": dict(sorted(reasons.items())),
        },
        "cases": diagnoses,
    }
    return {**report, "diagnostics_id": fingerprint(report)}


def verify_browsergym_model_diagnostics(
    baseline: BrowserGymModelRun, candidate: BrowserGymModelRun, report: dict
) -> dict:
    """Recompute a saved first-difference report against both original archives."""
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or "selected_case_id" not in report
    ):
        raise ValueError("Expected BrowserGym model diagnostics with their original case selection")
    actual = diagnose_browsergym_model_runs(baseline, candidate, case_id=report["selected_case_id"])
    if json_text(actual) != json_text(report):
        raise ValueError("BrowserGym model diagnostics differ from recomputed evidence")
    return {
        "diagnostics_id": actual["diagnostics_id"],
        "baseline_model_run_id": actual["baseline_model_run_id"],
        "candidate_model_run_id": actual["candidate_model_run_id"],
        "coverage": actual["coverage"],
    }
