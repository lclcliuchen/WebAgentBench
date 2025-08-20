"""Shared validation and scoring for browser comparison requirements."""

from pathlib import Path

from .browser import _bounded_read
from .model import _fields, load_json

_SCHEMA = 1
_CRITERIA_BYTES = 64 << 10


def _read_quality_criteria(path):
    try:
        return load_json(_bounded_read(Path(path), _CRITERIA_BYTES).decode("utf-8"))
    except (UnicodeError, RecursionError) as error:
        raise ValueError("Browser quality criteria must be valid JSON") from error


def _rules(raw, scope, limits, label):
    if not isinstance(raw, dict) or "min_matched_cases" not in raw:
        raise ValueError(f"{label} quality requirements for {scope} need min_matched_cases")
    for criterion, value in raw.items():
        if criterion not in limits:
            raise ValueError(f"Unknown {label} quality criterion {criterion!r}")
        lower, upper = limits[criterion]
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(
                f"{label} quality criterion {criterion!r} must be from {lower} to {upper}"
            )
    return tuple(sorted(raw.items()))


def _quality_requirements(document, limits, label, *, known_tasks=None):
    _fields(document, {"schema_version", "overall", "tasks"}, f"{label} quality criteria")
    if type(document["schema_version"]) is not int or document["schema_version"] != _SCHEMA:
        raise ValueError(f"Unsupported {label} quality criteria schema")
    tasks = document["tasks"]
    if not isinstance(tasks, dict) or any(
        not isinstance(task, str) or not task.strip() for task in tasks
    ):
        raise ValueError(f"{label} quality criteria require nonempty task identifiers")
    if known_tasks is not None and tasks.keys() - known_tasks:
        raise ValueError(f"{label} quality criteria require recognized official tasks")
    return _rules(document["overall"], "the overall run", limits, label), tuple(
        (task, _rules(tasks[task], task, limits, label)) for task in sorted(tasks)
    )


def _quality_document(overall, tasks):
    return {
        "schema_version": _SCHEMA,
        "overall": dict(overall),
        "tasks": {task: dict(requirements) for task, requirements in tasks},
    }


def _check_requirements(observed, requirements, coverage):
    checks = {}
    for field, limit in requirements:
        measured = observed[field]
        passed = measured >= limit if field.startswith("min_") else measured <= limit
        checks[field] = {"threshold": limit, "observed": measured, "passed": passed}
    return {
        "passed": all(check["passed"] for check in checks.values()),
        "coverage": coverage,
        "checks": checks,
    }
