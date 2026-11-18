"""Immutable local datasets and evaluation of recorded predictions."""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from functools import cached_property, lru_cache
from pathlib import Path

from .model import _fields, _label, fingerprint, load_json

BENCHMARK_VERSION = 1
Answer = int | float | str


@lru_cache(maxsize=4096)
def _fraction(value):
    return Fraction(str(value))


def _check_version(data, fields, name):
    _fields(data, {"schema_version", *fields}, name)
    version = data["schema_version"]
    if type(version) is not int or version != BENCHMARK_VERSION:
        raise ValueError(f"{name} schema_version must be {BENCHMARK_VERSION}")


def _answer(value, context):
    if isinstance(value, str) or type(value) is int:
        return value
    if type(value) is float and math.isfinite(value):
        return int(Fraction(str(value))) if value.is_integer() else value
    raise ValueError(f"{context} must be a string or finite number")


@dataclass(frozen=True)
class _Case:
    id: str
    group: str
    expected: Answer
    tolerance: int | float = 0
    casefold: bool = False

    @classmethod
    def from_dict(cls, data):
        fields = {"id", "expected"}
        if not isinstance(data, dict) or not fields <= data.keys():
            raise ValueError("Each benchmark case requires id and expected")
        case_id = _label(data["id"], "Case ID")
        group = _label(data.get("group", "default"), f"Group of case {case_id!r}")
        expected = _answer(data["expected"], f"Expected answer of case {case_id!r}")
        optional = {"group", "casefold"} if isinstance(expected, str) else {"group", "tolerance"}
        if data.keys() - fields - optional:
            raise ValueError(f"Unsupported matching option in case {case_id!r}")
        if isinstance(expected, str):
            casefold = data.get("casefold", False)
            if type(casefold) is not bool:
                raise ValueError(f"Casefold of case {case_id!r} must be a boolean")
            return cls(case_id, group, expected, casefold=casefold)

        tolerance = _answer(data.get("tolerance", 0), f"Tolerance of case {case_id!r}")
        if isinstance(tolerance, str) or tolerance < 0:
            raise ValueError(f"Tolerance of case {case_id!r} must be a nonnegative finite number")
        return cls(case_id, group, expected, tolerance=tolerance)

    def to_dict(self):
        result = {"id": self.id, "group": self.group, "expected": self.expected}
        if isinstance(self.expected, str):
            result["casefold"] = self.casefold
        else:
            result["tolerance"] = self.tolerance
        return result

    @cached_property
    def _expected_fraction(self):
        return _fraction(self.expected)

    @cached_property
    def _tolerance_fraction(self):
        return _fraction(self.tolerance)

    def score(self, observed: Answer):
        if isinstance(observed, str) != isinstance(self.expected, str):
            return "invalid"
        if isinstance(self.expected, str):
            if self.casefold:
                matches = observed.casefold() == self.expected.casefold()
            else:
                matches = observed == self.expected
        elif type(observed) is int and type(self.expected) is int:
            matches = abs(observed - self.expected) <= self.tolerance
        else:
            difference = abs(_fraction(observed) - self._expected_fraction)
            matches = difference <= self._tolerance_fraction
        return "passed" if matches else "incorrect"


@dataclass(frozen=True)
class BenchmarkDataset:
    """A dataset with a canonical identity independent of case order."""

    name: str
    cases: tuple[_Case, ...]

    @classmethod
    def load(cls, path: Path):
        return cls.from_dict(load_json(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, data):
        _check_version(data, {"name", "cases"}, "Benchmark dataset")
        name = _label(data["name"], "Benchmark name")
        if not isinstance(data["cases"], list) or not data["cases"]:
            raise ValueError("Benchmark cases must be a nonempty list")
        cases = {}
        for item in data["cases"]:
            case = _Case.from_dict(item)
            if case.id in cases:
                raise ValueError(f"Duplicate benchmark case ID {case.id!r}")
            cases[case.id] = case
        return cls(name, tuple(cases[case_id] for case_id in sorted(cases)))

    def to_dict(self):
        return {
            "schema_version": BENCHMARK_VERSION,
            "name": self.name,
            "cases": [case.to_dict() for case in self.cases],
        }

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    @cached_property
    def _case_ids(self):
        return frozenset(case.id for case in self.cases)

    def describe(self):
        return {
            "dataset_id": self.id,
            "name": self.name,
            "cases": len(self.cases),
            "groups": dict(Counter(case.group for case in self.cases)),
        }


@dataclass(frozen=True)
class RecordedPredictions:
    """A versioned prediction artifact with dataset identity and declared source."""

    dataset_id: str
    source_name: str
    source_version: str
    records: tuple[tuple[str, Answer | None], ...]

    @classmethod
    def load(cls, path: Path):
        return cls.from_dict(load_json(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, data):
        _check_version(data, {"dataset_id", "source", "predictions"}, "Prediction artifact")
        dataset_id = data["dataset_id"]
        if not isinstance(dataset_id, str) or re.fullmatch(r"[0-9a-f]{64}", dataset_id) is None:
            raise ValueError("Prediction artifact dataset_id must be a lowercase SHA-256 digest")
        source = data["source"]
        _fields(source, {"name", "version"}, "Prediction source")
        source_name = _label(source["name"], "Prediction source name")
        source_version = _label(source["version"], "Prediction source version")
        if not isinstance(data["predictions"], list):
            raise ValueError("Predictions must be a list")
        records = {}
        for item in data["predictions"]:
            _fields(item, {"id", "value"}, "Prediction")
            case_id = _label(item["id"], "Prediction case ID")
            if case_id in records:
                raise ValueError(f"Duplicate prediction case ID {case_id!r}")
            value = item["value"]
            records[case_id] = (
                None if value is None else _answer(value, f"Prediction for case {case_id!r}")
            )
        return cls(dataset_id, source_name, source_version, tuple(sorted(records.items())))

    @property
    def source(self):
        return {"name": self.source_name, "version": self.source_version}

    def to_dict(self):
        return {
            "schema_version": BENCHMARK_VERSION,
            "dataset_id": self.dataset_id,
            "source": self.source,
            "predictions": [{"id": case_id, "value": value} for case_id, value in self.records],
        }

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())


def _metrics(counts):
    total = sum(counts.values())
    recorded = total - counts["missing"]
    answered = recorded - counts["abstained"]
    return {
        "total": total,
        "recorded": recorded,
        "answered": answered,
        "passed": counts["passed"],
        "incorrect": counts["incorrect"],
        "invalid": counts["invalid"],
        "abstained": counts["abstained"],
        "missing": counts["missing"],
        "coverage": answered / total,
        "accuracy": counts["passed"] / total,
        "answered_accuracy": counts["passed"] / answered if answered else None,
    }


def evaluate_predictions(
    dataset: BenchmarkDataset,
    predictions: RecordedPredictions,
    *,
    details=False,
    require_complete=False,
):
    """Score a local artifact against the exact dataset identified in it."""
    dataset_id = dataset.id
    if predictions.dataset_id != dataset_id:
        raise ValueError(f"Prediction dataset_id does not match benchmark dataset {dataset_id}")
    values = dict(predictions.records)
    unknown = values.keys() - dataset._case_ids
    if unknown:
        raise ValueError(f"Prediction for unknown case {min(unknown)!r} ({len(unknown)} unknown)")

    counts = Counter()
    groups = defaultdict(Counter)
    rows = []
    missing = object()
    for case in dataset.cases:
        observed = values.get(case.id, missing)
        if observed is missing:
            status = "missing"
        elif observed is None:
            status = "abstained"
        else:
            status = case.score(observed)
        counts[status] += 1
        groups[case.group][status] += 1
        if details:
            row = {"id": case.id, "group": case.group, "status": status, "expected": case.expected}
            if status != "missing":
                row["observed"] = observed
            rows.append(row)

    if require_complete and (counts["missing"] or counts["abstained"]):
        raise ValueError(
            f"Complete coverage required: {counts['missing']} missing, {counts['abstained']} abstained"
        )
    report = {
        "schema_version": BENCHMARK_VERSION,
        "dataset_id": dataset_id,
        "dataset_name": dataset.name,
        "prediction_id": predictions.id,
        "source": predictions.source,
        "metrics": _metrics(counts),
        "groups": {group: _metrics(group_counts) for group, group_counts in sorted(groups.items())},
    }
    if details:
        report["cases"] = rows
    return report
