"""Explicit outcome and action requirements for verified BrowserGym Core traces."""

from dataclasses import dataclass
from pathlib import Path

from .browser_quality import (
    _quality_document,
    _quality_requirements,
    _read_quality_criteria,
)
from .browsergym_suite import _MAX_CASES, _MAX_STEPS
from .model import fingerprint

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

    @property
    def id(self) -> str:
        """Return the canonical identity of these requirements."""
        return fingerprint(self.to_dict())

    def to_dict(self) -> dict:
        """Return the criteria in their portable JSON format."""
        return _quality_document(self.overall, self.tasks)
