"""Diagnose verified policy arms from one complete or partial BrowserGym study."""

from .browsergym import BrowserGymTrace
from .browsergym_diagnostics import diagnose_browsergym_traces
from .browsergym_study import (
    BrowserGymStudy,
    _arm_trace,
    _checked_study_source,
    _declared_arm,
    _paired_coverage,
    _scheduled_id,
)
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-study-diagnostics.v1"


def _recorded(study_id, arm, cases, records):
    return {key for key in cases if _scheduled_id(study_id, arm, key) in records}


def diagnose_browsergym_study(
    study: BrowserGymStudy,
    trace: BrowserGymTrace,
    candidate_arm: str,
    *,
    baseline_arm: str | None = None,
    case_id: str | None = None,
    allow_partial=False,
) -> dict:
    """Locate behavioral differences on jointly recorded cases from a sealed study."""
    if type(allow_partial) is not bool:
        raise ValueError("BrowserGym study diagnostic partial selection must be boolean")
    study, verified, records, runtime = _checked_study_source(
        study, trace, allow_partial=allow_partial
    )
    baseline_arm = study.baseline if baseline_arm is None else baseline_arm
    baseline = _declared_arm(study, baseline_arm)
    candidate = _declared_arm(study, candidate_arm)
    planned = {
        case.case_id for case in study.cohort.cases if case_id is None or case.case_id == case_id
    }
    if not planned:
        raise ValueError(f"BrowserGym study has no planned case {case_id!r}")
    identity = study.id
    before = _recorded(identity, baseline_arm, planned, records)
    after = _recorded(identity, candidate_arm, planned, records)
    progress = _paired_coverage(planned, before, after)
    joint = before & after
    report = None
    if joint:
        left = _arm_trace(identity, baseline_arm, baseline, verified, records, runtime, joint)
        right = _arm_trace(identity, candidate_arm, candidate, verified, records, runtime, joint)
        report = diagnose_browsergym_traces(left, right, case_id=case_id)
    result = {
        "format": _FORMAT,
        "study_id": identity,
        "schedule_trace_id": verified.id,
        "baseline_arm": baseline_arm,
        "candidate_arm": candidate_arm,
        "selected_case_id": case_id,
        "allow_partial": allow_partial,
        "progress": progress,
        "paired_diagnostics": report,
    }
    return {**result, "diagnostics_id": fingerprint(result)}


def verify_browsergym_study_diagnostics(
    study: BrowserGymStudy, trace: BrowserGymTrace, report: dict
) -> dict:
    """Recompute a saved arm diagnosis from the original schedule and workload evidence."""
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or not {"candidate_arm", "baseline_arm", "selected_case_id", "allow_partial"}
        <= report.keys()
    ):
        raise ValueError(
            "Expected BrowserGym study diagnostics with their original arm and case selection"
        )
    actual = diagnose_browsergym_study(
        study,
        trace,
        report["candidate_arm"],
        baseline_arm=report["baseline_arm"],
        case_id=report["selected_case_id"],
        allow_partial=report["allow_partial"],
    )
    if json_text(report) != json_text(actual):
        raise ValueError("BrowserGym study diagnostics differ from recomputed evidence")
    return {
        key: actual[key] for key in ("diagnostics_id", "study_id", "schedule_trace_id", "progress")
    }
