"""Explicit paired-outcome requirements for official MiniWoB evaluations."""

from dataclasses import dataclass
from pathlib import Path

from ._miniwob_tasks import TASKS
from .browser import _bounded_read
from .miniwob import _MAX_CASES
from .model import _fields, fingerprint, load_json

_SCHEMA = 1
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
