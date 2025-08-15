"""Explicit paired-outcome requirements for official MiniWoB evaluations."""

from dataclasses import dataclass
from pathlib import Path

from ._miniwob_tasks import TASKS
from .browser import _bounded_read
from .miniwob import _MAX_CASES, MiniWoBSuite
from .miniwob_comparison import compare_miniwob_runs
from .model import _fields, fingerprint, json_text, load_json

_SCHEMA = 1
_ASSESSMENT_FORMAT = "agentlab.miniwob-quality-assessment.v1"
_CRITERIA_BYTES = 64 << 10
_LIMITS = {
    "min_matched_cases": (1, _MAX_CASES),
    "min_matched_seeds": (1, _MAX_CASES),
    "min_candidate_successes": (0, _MAX_CASES),
    "max_excluded_rows": (0, 2 * _MAX_CASES),
    "max_success_regressions": (0, _MAX_CASES),
    "max_reward_regressions": (0, _MAX_CASES),
}


def _rules(raw, scope):
    if not isinstance(raw, dict) or "min_matched_cases" not in raw:
        raise ValueError(f"MiniWoB quality requirements for {scope} need min_matched_cases")
    for criterion, value in raw.items():
        if criterion not in _LIMITS:
            raise ValueError(f"Unknown MiniWoB quality criterion {criterion!r}")
        lower, upper = _LIMITS[criterion]
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(
                f"MiniWoB quality criterion {criterion!r} must be from {lower} to {upper}"
            )
    return tuple(sorted(raw.items()))


@dataclass(frozen=True)
class MiniWoBQualityCriteria:
    """A content-addressed set of overall and per-task comparison requirements."""

    overall: tuple[tuple[str, int], ...]
    tasks: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]

    @classmethod
    def load(cls, path: Path):
        """Read and validate a bounded JSON quality document."""
        return cls.from_dict(load_json(_bounded_read(Path(path), _CRITERIA_BYTES).decode("utf-8")))

    @classmethod
    def from_dict(cls, document):
        """Validate overall limits and limits for known official task families."""
        _fields(document, {"schema_version", "overall", "tasks"}, "MiniWoB quality criteria")
        if type(document["schema_version"]) is not int or document["schema_version"] != _SCHEMA:
            raise ValueError("Unsupported MiniWoB quality criteria schema")
        tasks = document["tasks"]
        if not isinstance(tasks, dict) or tasks.keys() - TASKS.keys():
            raise ValueError("MiniWoB quality criteria require recognized official tasks")
        return cls(
            _rules(document["overall"], "the overall run"),
            tuple((task, _rules(tasks[task], task)) for task in sorted(tasks)),
        )

    @property
    def id(self) -> str:
        """Return the canonical identity of these requirements."""
        return fingerprint(self.to_dict())

    def to_dict(self) -> dict:
        """Return the criteria in their portable JSON format."""
        return {
            "schema_version": _SCHEMA,
            "overall": dict(self.overall),
            "tasks": {task: dict(criteria) for task, criteria in self.tasks},
        }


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
    observed = _observed(metrics)
    checks = {}
    for field, limit in requirements:
        measured = observed[field]
        passed = measured >= limit if field.startswith("min_") else measured <= limit
        checks[field] = {"threshold": limit, "observed": measured, "passed": passed}
    return {
        "passed": all(check["passed"] for check in checks.values()),
        "coverage": metrics["coverage"] if metrics is not None else None,
        "checks": checks,
    }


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
