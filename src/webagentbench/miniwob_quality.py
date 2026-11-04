"""Explicit paired-outcome requirements for official MiniWoB evaluations."""

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from ._miniwob_tasks import TASKS
from .browser_quality import (
    _check_requirements,
    _quality_document,
    _quality_requirements,
    _read_quality_criteria,
)
from .miniwob import _MAX_CASES, MiniWoBSuite
from .miniwob_comparison import compare_miniwob_runs
from .model import fingerprint, json_text

_ASSESSMENT_FORMAT = "webagentbench.miniwob-quality-assessment.v1"
_LIMITS = {
    "min_matched_cases": (1, _MAX_CASES),
    "min_matched_seeds": (1, _MAX_CASES),
    "min_candidate_successes": (0, _MAX_CASES),
    "max_excluded_rows": (0, 2 * _MAX_CASES),
    "max_success_regressions": (0, _MAX_CASES),
    "max_reward_regressions": (0, _MAX_CASES),
}


@dataclass(frozen=True)
class MiniWoBQualityCriteria:
    """A content-addressed set of overall and per-task comparison requirements."""

    overall: tuple[tuple[str, int], ...]
    tasks: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]

    @classmethod
    def load(cls, path: Path):
        """Read and validate a bounded JSON quality document."""
        return cls.from_dict(_read_quality_criteria(path))

    @classmethod
    def from_dict(cls, document):
        """Validate overall limits and limits for known official task families."""
        return cls(*_quality_requirements(document, _LIMITS, "MiniWoB", known_tasks=TASKS.keys()))

    @cached_property
    def id(self) -> str:
        """Return the canonical identity of these requirements."""
        return fingerprint(self.to_dict())

    def to_dict(self) -> dict:
        """Return the criteria in their portable JSON format."""
        return _quality_document(self.overall, self.tasks)


def _observed(metrics):
    if metrics is None:
        return dict.fromkeys(_LIMITS, 0)
    matched = metrics["matched"]
    transitions = matched["success_transitions"]
    return {
        "min_matched_cases": matched["cases"],
        "min_matched_seeds": metrics["measured_seed_clusters"],
        "min_candidate_successes": transitions["both_passed"] + transitions["improved"],
        "max_excluded_rows": metrics["coverage"]["excluded_rows"],
        "max_success_regressions": transitions["regressed"],
        "max_reward_regressions": matched["raw_reward_directions"]["decreased"],
    }


def _assess_scope(metrics, requirements):
    return _check_requirements(
        _observed(metrics), requirements, metrics["coverage"] if metrics is not None else None
    )


def _diagnostics(rows):
    diagnostics = []
    for row in rows:
        if row["exclusion"] is not None:
            diagnostics.append({**row, "diagnostic": "excluded"})
            continue
        baseline, candidate = row["baseline"], row["candidate"]
        if baseline["status"] == "terminal_positive" and candidate["status"] != "terminal_positive":
            diagnostics.append({**row, "diagnostic": "success_regression"})
        elif baseline["raw_reward"] > candidate["raw_reward"]:
            diagnostics.append({**row, "diagnostic": "raw_reward_regression"})
    return diagnostics


def assess_miniwob_quality(
    criteria: MiniWoBQualityCriteria,
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    *,
    allow_partial=False,
    details=False,
) -> dict:
    """Evaluate explicit quality requirements on verified matched MiniWoB outcomes.

    Args:
        criteria: Coverage and outcome requirements selected for the comparison.
        baseline_suite: Original suite defining the baseline workload.
        baseline_trace: Reference run with its observations and rewards.
        candidate_suite: Original suite defining the candidate workload.
        candidate_trace: Candidate run with its observations and rewards.
        allow_partial: Assess matched available traces with pending cases counted as exclusions.
        details: Include the recorded outcomes behind exclusions and regressions.

    Returns:
        A reproducible assessment bound to the criteria and both source runs.

    Raises:
        ValueError: A requirement or source is invalid.
    """
    if not isinstance(criteria, MiniWoBQualityCriteria):
        raise ValueError("MiniWoB quality assessment requires validated criteria")
    criteria = MiniWoBQualityCriteria.from_dict(criteria.to_dict())
    comparison = compare_miniwob_runs(
        baseline_suite,
        baseline_trace,
        candidate_suite,
        candidate_trace,
        allow_partial=allow_partial,
        details=details,
    )
    overall = _assess_scope(comparison["overall"], criteria.overall)
    tasks = {
        task: _assess_scope(comparison["tasks"].get(task), requirements)
        for task, requirements in criteria.tasks
    }
    report = {
        "format": _ASSESSMENT_FORMAT,
        "criteria_id": criteria.id,
        "comparison_id": comparison["comparison_id"],
        "sources": comparison["sources"],
        "allow_partial": allow_partial,
        "passed": overall["passed"] and all(task["passed"] for task in tasks.values()),
        "overall": overall,
        "tasks": tasks,
    }
    if details:
        report["case_diagnostics"] = _diagnostics(comparison["cases"])
    return {**report, "assessment_id": fingerprint(report)}


def verify_miniwob_quality(
    criteria: MiniWoBQualityCriteria,
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    report: dict,
) -> dict:
    """Recompute a saved MiniWoB assessment from its requirements and source runs.

    Args:
        criteria: Original comparison requirements.
        baseline_suite: Original suite defining the baseline workload.
        baseline_trace: Reference run with its observations and rewards.
        candidate_suite: Original suite defining the candidate workload.
        candidate_trace: Candidate run with its observations and rewards.
        report: Saved MiniWoB quality assessment to verify.

    Returns:
        Verified identities and the measured result of the assessment.

    Raises:
        ValueError: A report differs from the recomputed evidence.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _ASSESSMENT_FORMAT
        or type(report.get("allow_partial")) is not bool
    ):
        raise ValueError("Expected a MiniWoB quality assessment with its original options")
    actual = assess_miniwob_quality(
        criteria,
        baseline_suite,
        baseline_trace,
        candidate_suite,
        candidate_trace,
        allow_partial=report["allow_partial"],
        details="case_diagnostics" in report,
    )
    if json_text(report) != json_text(actual):
        raise ValueError("MiniWoB quality assessment differs from its criteria and verified runs")
    return {
        field: actual[field]
        for field in ("assessment_id", "criteria_id", "comparison_id", "passed")
    }
