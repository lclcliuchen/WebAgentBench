"""Portable, content-addressed BrowserGym work ready for offline dispatch."""

from dataclasses import dataclass, field
from pathlib import Path

from .benchmark import BenchmarkDataset
from .browser import BrowserPlan
from .browser_report import _validated_plan
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    _encoded,
    _restore_inputs,
    _verify_packages,
    _write_archive,
)
from .browsergym_suite import BrowserGymSuite, _read_json
from .model import _fields, fingerprint

_FORMAT = "agentlab.browsergym-workload.v1"


def _definition(dataset, plan, suite, packages):
    return {
        "dataset": dataset.to_dict(),
        "plan": plan.to_dict(),
        "suite": suite.to_dict(),
        "packages": packages,
    }


@dataclass(frozen=True)
class BrowserGymWorkload:
    """The dataset, fixture bytes, suite, and package versions sealed before a run."""

    dataset: BenchmarkDataset
    plan: BrowserPlan
    suite: BrowserGymSuite
    _package_versions: tuple[tuple[str, str], ...] = field(repr=False)

    @classmethod
    def from_inputs(cls, dataset, plan, suite, packages):
        """Seal the same verified inputs that identify a BrowserGym queue."""
        dataset = BenchmarkDataset.from_dict(dataset.to_dict())
        plan = _validated_plan(dataset, plan)
        suite = BrowserGymSuite.from_dict(suite.to_dict())
        suite.require_plan(plan)
        _verify_packages(packages)
        return cls(dataset, plan, suite, tuple(sorted(packages.items())))

    @property
    def packages(self):
        return dict(self._package_versions)

    @property
    def id(self):
        return fingerprint(_definition(self.dataset, self.plan, self.suite, self.packages))

    @classmethod
    def load(cls, path: Path):
        """Check a dispatch package and its fixture checksums with the base package."""
        raw = _read_json(path, _MAX_ARCHIVE_BYTES)
        _fields(
            raw,
            {"format", "workload_id", "dataset", "plan", "suite", "packages", "fixtures"},
            "BrowserGym workload package",
        )
        if raw["format"] != _FORMAT:
            raise ValueError("Unsupported BrowserGym workload package format")
        dataset, plan, suite = _restore_inputs(raw)
        _verify_packages(raw["packages"])
        result = cls(dataset, plan, suite, tuple(sorted(raw["packages"].items())))
        if result.id != raw["workload_id"]:
            raise ValueError("BrowserGym workload package identity differs from its contents")
        return result

    def save(self, path: Path):
        """Atomically write a canonical package for any shard of the workload."""
        sealed = self.from_inputs(self.dataset, self.plan, self.suite, self.packages)
        document = {
            "format": _FORMAT,
            "workload_id": sealed.id,
            **_definition(sealed.dataset, sealed.plan, sealed.suite, sealed.packages),
            "fixtures": _encoded(
                (fixture.digest, fixture.body) for fixture in sealed.plan.fixtures
            ),
        }
        _write_archive(Path(path), document, _MAX_ARCHIVE_BYTES, "BrowserGym workload package")
