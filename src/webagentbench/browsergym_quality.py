"""Explicit outcome and action requirements for verified BrowserGym Core traces."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .browser_quality import (
    _check_requirements,
    _quality_document,
    _quality_requirements,
    _read_quality_criteria,
)
from .browsergym import BrowserGymTrace
from .browsergym_comparison import _case_contract, _passed, compare_browsergym_traces
from .browsergym_suite import _MAX_CASES, _MAX_STEPS, BrowserGymSuite
from .model import fingerprint, json_text

_LIMITS = {
    "min_matched_cases": (1, _MAX_CASES),
    "min_matched_seeds": (1, _MAX_CASES),
    "min_candidate_successes": (0, _MAX_CASES),
    "min_candidate_dataset_successes": (0, _MAX_CASES),
    "max_excluded_rows": (0, 2 * _MAX_CASES),
    "max_success_regressions": (0, _MAX_CASES),
    "max_dataset_regressions": (0, _MAX_CASES),
    "max_added_actions": (0, _MAX_CASES * _MAX_STEPS),
}
_FORMAT = "webagentbench.browsergym-quality-assessment.v1"


@dataclass(frozen=True)
class BrowserGymQualityCriteria:
    """A portable set of requirements for overall performance and individual tasks."""

    overall: tuple[tuple[str, int], ...]
    tasks: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]

    @classmethod
    def load(cls, path: Path):
        """Read and validate a bounded JSON quality document."""
        return cls.from_dict(_read_quality_criteria(path))

    @classmethod
    def from_dict(cls, document):
        """Validate outcome, dataset grade, and action requirements."""
        return cls(*_quality_requirements(document, _LIMITS, "BrowserGym"))

    @cached_property
    def id(self) -> str:
        """Return the canonical identity of these requirements."""
        return fingerprint(self.to_dict())

    def to_dict(self) -> dict:
        """Return the criteria in their portable JSON format."""
        return _quality_document(self.overall, self.tasks)


def _added_actions(row):
    baseline, candidate = row["baseline"], row["candidate"]
    if _passed(baseline) and _passed(candidate):
        return max(candidate["actions"] - baseline["actions"], 0)
    return 0


def _assess_scope(rows, stats, requirements):
    paired = [row for row in rows if row["exclusion"] is None]
    exclusions = Counter(row["exclusion"] for row in rows if row["exclusion"] is not None)
    completion = stats.get("transitions", {})
    grades = stats.get("dataset_transitions", {})
    quantities = {
        "min_matched_cases": len(paired),
        "min_matched_seeds": stats.get("seeds", 0),
        "min_candidate_successes": completion.get("both_passed", 0) + completion.get("improved", 0),
        "min_candidate_dataset_successes": grades.get("both_passed", 0) + grades.get("improved", 0),
        "max_excluded_rows": len(rows) - len(paired),
        "max_success_regressions": completion.get("regressed", 0),
        "max_dataset_regressions": grades.get("regressed", 0),
        "max_added_actions": sum(_added_actions(row) for row in paired),
    }
    coverage = {
        "baseline_cases": sum(row["baseline"] is not None for row in rows),
        "candidate_cases": sum(row["candidate"] is not None for row in rows),
        "matched_cases": len(paired),
        "excluded_rows": len(rows) - len(paired),
        "exclusion_reasons": dict(sorted(exclusions.items())),
    }
    return _check_requirements(quantities, requirements, coverage if rows else None)


def _diagnostics(rows):
    for row in rows:
        if row["exclusion"] is not None:
            yield {**row, "diagnostics": ["excluded"]}
            continue
        before, after = row["baseline"], row["candidate"]
        reasons = []
        if _passed(before) and not _passed(after):
            reasons.append("success_regression")
        if before["dataset_grade"] == "passed" and after["dataset_grade"] != "passed":
            reasons.append("dataset_regression")
        if _added_actions(row):
            reasons.append("added_actions")
        if reasons:
            yield {**row, "diagnostics": reasons}


def _planned_rows(suite, baseline, candidate, records):
    if not isinstance(suite, BrowserGymSuite):
        raise ValueError("BrowserGym quality assessment requires a valid planned suite")
    suite = BrowserGymSuite.from_dict(suite.to_dict())
    suite.require_plan(baseline.plan)
    planned = {case.case_id: _case_contract(case) for case in suite.cases}
    for trace in (baseline, candidate):
        for case in trace.suite.cases:
            if planned.get(case.case_id) != _case_contract(case):
                raise ValueError(
                    f"BrowserGym quality case {case.case_id!r} differs from its planned contract"
                )
    recorded = {row["case_id"]: row for row in records}
    rows = []
    for case in suite.cases:
        row = recorded.get(case.case_id)
        if row is None:
            rows.append(
                {
                    "case_id": case.case_id,
                    "task_id": case.task_id,
                    "seed": case.seed,
                    "baseline": None,
                    "candidate": None,
                    "exclusion": "both_pending",
                }
            )
        elif row["baseline"] is None:
            rows.append({**row, "exclusion": "baseline_pending"})
        elif row["candidate"] is None:
            rows.append({**row, "exclusion": "candidate_pending"})
        else:
            rows.append(row)
    return suite, rows


def assess_browsergym_quality(
    criteria: BrowserGymQualityCriteria,
    baseline: BrowserGymTrace,
    candidate: BrowserGymTrace,
    *,
    details=False,
    planned_suite: BrowserGymSuite | None = None,
) -> dict:
    """Evaluate declared limits on verified, matching BrowserGym Core episodes.

    Args:
        criteria: Required coverage, outcomes, dataset grades, and action limits.
        baseline: Verified reference archive on the shared benchmark.
        candidate: Candidate archive with the same benchmark and runtime.
        details: Include the exact outcomes behind exclusions and regressions.
        planned_suite: Original suite for recognizing pending cases in either archive.

    Returns:
        The measured requirements and a reproducible identity for the assessment.

    Raises:
        ValueError: The criteria, evidence, or selection is invalid.
    """
    if not isinstance(criteria, BrowserGymQualityCriteria):
        raise ValueError("BrowserGym quality assessment requires validated criteria")
    if type(details) is not bool:
        raise ValueError("BrowserGym quality assessment details must be boolean")
    criteria = BrowserGymQualityCriteria.from_dict(criteria.to_dict())
    comparison = compare_browsergym_traces(baseline, candidate, details=True)
    rows = comparison["cases"]
    if planned_suite is not None:
        planned_suite, rows = _planned_rows(planned_suite, baseline, candidate, rows)
    tasks = defaultdict(list)
    for row in rows:
        tasks[row["task_id"]].append(row)
    by_task = {
        task: _assess_scope(tasks.get(task, ()), comparison["tasks"].get(task, {}), requirements)
        for task, requirements in criteria.tasks
    }
    overall = _assess_scope(rows, comparison["matched"], criteria.overall)
    report = {
        "format": _FORMAT,
        "criteria_id": criteria.id,
        "comparison_id": comparison["comparison_id"],
        "baseline_trace_id": comparison["baseline_trace_id"],
        "candidate_trace_id": comparison["candidate_trace_id"],
        "passed": overall["passed"] and all(result["passed"] for result in by_task.values()),
        "overall": overall,
        "tasks": by_task,
    }
    if details:
        report["case_diagnostics"] = list(_diagnostics(rows))
    if planned_suite is not None:
        report["planned_suite_id"] = planned_suite.id
    return {**report, "assessment_id": fingerprint(report)}


def verify_browsergym_quality(
    criteria: BrowserGymQualityCriteria,
    baseline: BrowserGymTrace,
    candidate: BrowserGymTrace,
    report: dict,
    *,
    planned_suite: BrowserGymSuite | None = None,
) -> dict:
    """Recompute a saved BrowserGym assessment from its original inputs.

    Args:
        criteria: Original coverage and outcome requirements.
        baseline: Verified reference archive.
        candidate: Verified candidate archive.
        report: Recorded quality assessment to verify.
        planned_suite: Original planned suite if recorded in the assessment.

    Returns:
        The verified requirements, comparison, and assessment identities.

    Raises:
        ValueError: The assessment differs from its requirements or verified input archives.
    """
    if not isinstance(report, dict) or report.get("format") != _FORMAT:
        raise ValueError("Expected a BrowserGym quality assessment")
    recomputed = assess_browsergym_quality(
        criteria,
        baseline,
        candidate,
        details="case_diagnostics" in report,
        planned_suite=planned_suite,
    )
    if json_text(report) != json_text(recomputed):
        raise ValueError(
            "BrowserGym quality assessment differs from its criteria and verified traces"
        )
    return {
        field: recomputed[field]
        for field in ("assessment_id", "criteria_id", "comparison_id", "passed")
    }
