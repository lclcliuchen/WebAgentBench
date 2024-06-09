"""Compile matched parameter combinations into a verified browser study."""

from copy import deepcopy
from dataclasses import dataclass
from itertools import product
from math import prod
from pathlib import Path

from .benchmark import BenchmarkDataset
from .browser import DEFAULT_TIMEOUT_MS, BrowserPlan, _validate_timeout
from .browser_study import (
    _MAX_ASSET_BYTES,
    _MAX_CASE_SLOTS,
    _MAX_RUNS,
    BrowserStudy,
    BrowserStudyRun,
    _input_path,
    _read_json,
)
from .browser_study_graph import _seed, _variant
from .model import _fields, _label, _number, fingerprint

_SCHEMA_VERSION = 1
_REQUIRED = {"schema_version", "name", "dataset", "plan", "seeds", "axes"}
_OPTIONAL = {"baseline", "fixture_root", "timeout_ms"}
_VALUE_SECTIONS = {"actions", "success", "failure", "policy"}


@dataclass(frozen=True)
class _Binding:
    case_id: str
    path: tuple[str | int, ...]

    @classmethod
    def from_dict(cls, item):
        _fields(item, {"case", "path"}, "Browser study matrix binding")
        case_id = _label(item["case"], "Matrix case ID")
        path = item["path"]
        if (
            not isinstance(path, list)
            or not path
            or any(
                not (type(part) is str and part or type(part) is int and part >= 0) for part in path
            )
        ):
            raise ValueError("Matrix binding path must contain field names or nonnegative indices")
        if path != ["max_steps"] and not (
            len(path) >= 3 and path[0] in _VALUE_SECTIONS and path[-1] == "value"
        ):
            raise ValueError("Matrix bindings can change only step budgets and existing values")
        return cls(case_id, tuple(path))

    def find(self, tasks):
        try:
            parent = tasks[self.case_id]
            for part in self.path[:-1]:
                parent = parent[part]
            key = self.path[-1]
            value = parent[key]
        except (IndexError, KeyError, TypeError) as error:
            raise ValueError(
                f"Matrix binding {self.case_id!r} has no value at {self.path!r}"
            ) from error
        return parent, key, value


@dataclass(frozen=True)
class _Axis:
    name: str
    bindings: tuple[_Binding, ...]
    levels: tuple[tuple[str, str | int | float], ...]

    @classmethod
    def from_dict(cls, axis):
        _fields(axis, {"name", "bindings", "levels"}, "Browser study matrix axis")
        name = _variant(axis["name"])
        bindings = axis["bindings"]
        if not isinstance(bindings, list) or not bindings:
            raise ValueError(f"Matrix axis {name!r} requires at least one binding")
        levels = axis["levels"]
        if not isinstance(levels, dict) or not 2 <= len(levels) <= _MAX_RUNS:
            raise ValueError(f"Matrix axis {name!r} requires between 2 and {_MAX_RUNS} levels")
        for level, value in levels.items():
            _variant(level)
            if not isinstance(value, str):
                _number(value, f"Matrix level {name}.{level}")
        return cls(
            name,
            tuple(_Binding.from_dict(item) for item in bindings),
            tuple(sorted(levels.items())),
        )

    def require_compatible_values(self, tasks):
        for binding in self.bindings:
            _, _, initial = binding.find(tasks)
            for level, candidate in self.levels:
                compatible = (
                    type(candidate) is int
                    if binding.path == ("max_steps",)
                    else isinstance(candidate, str) == isinstance(initial, str)
                )
                if not compatible:
                    raise ValueError(
                        f"Matrix level {self.name}.{level} changes the type of {binding.path!r}"
                    )


def _axes(entries):
    maximum = _MAX_RUNS.bit_length() - 1
    if not isinstance(entries, list) or not 1 <= len(entries) <= maximum:
        raise ValueError(f"Matrix requires between 1 and {maximum} parameter axes")
    axes = tuple(sorted((_Axis.from_dict(entry) for entry in entries), key=lambda axis: axis.name))
    if len({axis.name for axis in axes}) != len(axes):
        raise ValueError("Matrix axis names must be unique")
    bindings = [binding for axis in axes for binding in axis.bindings]
    if len(set(bindings)) != len(bindings):
        raise ValueError("Matrix axes cannot assign the same binding more than once")
    return axes


def _seeds(values):
    if not isinstance(values, list) or not 1 <= len(values) <= _MAX_RUNS:
        raise ValueError(f"Matrix requires between 1 and {_MAX_RUNS} seed labels")
    seeds = tuple(sorted(_seed(value) for value in values))
    if len(set(seeds)) != len(seeds):
        raise ValueError("Matrix seed labels must be unique")
    return seeds


def _variant_name(settings):
    return _variant("__".join(f"{axis}-{level}" for axis, level in settings))


def _baseline(data, axes):
    if data is None:
        return None
    _fields(data, {axis.name for axis in axes}, "Browser study matrix baseline")
    selection = []
    for axis in axes:
        level = _variant(data[axis.name])
        if level not in dict(axis.levels):
            raise ValueError(f"Matrix baseline references unknown level {axis.name}.{level}")
        selection.append((axis.name, level))
    return _variant_name(selection)


@dataclass(frozen=True)
class _Variant:
    name: str
    settings: tuple[tuple[str, str, str | int | float], ...]
    plan_id: str

    def to_dict(self):
        return {
            "variant": self.name,
            "plan_id": self.plan_id,
            "settings": {
                axis: {"level": level, "value": value} for axis, level, value in self.settings
            },
        }


def _combinations(axes, plan):
    base = plan.to_dict()
    tasks = {task["id"]: task for task in base["tasks"]}
    for axis in axes:
        axis.require_compatible_values(tasks)
    assets = {fixture.path: fixture.body for fixture in plan.fixtures}
    names, identities = set(), set()
    for levels in product(*(axis.levels for axis in axes)):
        data = deepcopy(base)
        tasks = {task["id"]: task for task in data["tasks"]}
        settings = tuple(
            (axis.name, level, value) for axis, (level, value) in zip(axes, levels, strict=True)
        )
        name = _variant_name((axis, level) for axis, level, _ in settings)
        if name in names:
            raise ValueError(f"Matrix generated an ambiguous variant name {name!r}")
        names.add(name)
        for axis, (_, _, value) in zip(axes, settings, strict=True):
            for binding in axis.bindings:
                parent, key, _ = binding.find(tasks)
                parent[key] = value
        try:
            compiled = BrowserPlan._from_manifest(data, assets.__getitem__)
        except ValueError as error:
            raise ValueError(f"Invalid browser matrix variant {name!r}: {error}") from error
        plan_id = compiled.id
        if plan_id in identities:
            raise ValueError(f"Matrix variant {name!r} duplicates an earlier browser plan")
        identities.add(plan_id)
        yield _Variant(name, settings, plan_id), compiled


@dataclass(frozen=True)
class BrowserStudyMatrix:
    """A study expanded from one browser plan and a Cartesian parameter grid."""

    study: BrowserStudy
    base_plan_id: str
    seeds: tuple[int, ...]
    _variants: tuple[_Variant, ...]

    @classmethod
    def load(cls, path: Path):
        """Load and validate all combinations before creating a study catalog."""
        path = Path(path).resolve(strict=True)
        data = _read_json(path)
        fields = _REQUIRED | (data.keys() & _OPTIONAL if isinstance(data, dict) else set())
        _fields(data, fields, "Browser study matrix")
        if type(data["schema_version"]) is not int or data["schema_version"] != _SCHEMA_VERSION:
            raise ValueError(f"Browser study matrix schema_version must be {_SCHEMA_VERSION}")
        seeds, axes = _seeds(data["seeds"]), _axes(data["axes"])
        count = len(seeds) * prod(len(axis.levels) for axis in axes)
        if count > _MAX_RUNS:
            raise ValueError(f"Browser study matrix expands to {count} runs, above {_MAX_RUNS}")
        baseline = _baseline(data.get("baseline"), axes)
        timeout = data.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        _validate_timeout(timeout)

        root = path.parent
        dataset = BenchmarkDataset.from_dict(_read_json(_input_path(root, data["dataset"])))
        fixture_root = _input_path(root, data["fixture_root"]) if "fixture_root" in data else None
        plan = BrowserPlan.load(_input_path(root, data["plan"]), fixture_root=fixture_root)
        plan.require_dataset(dataset)
        if (
            count * len(dataset.cases) > _MAX_CASE_SLOTS
            or count * sum(len(fixture.body) for fixture in plan.fixtures) > _MAX_ASSET_BYTES
        ):
            raise ValueError("Browser study matrix exceeds the expanded case or fixture byte limit")

        variants, runs = [], []
        for variant, compiled in _combinations(axes, plan):
            variants.append(variant)
            runs.extend(
                BrowserStudyRun(variant.name, seed, dataset, compiled, timeout) for seed in seeds
            )
        study = BrowserStudy.from_runs(data["name"], runs, baseline=baseline)
        return cls(study, plan.id, seeds, tuple(variants))

    def to_dict(self):
        """Return the stable mapping from experiment settings to run plans."""
        summary = {
            "schema_version": _SCHEMA_VERSION,
            "base_plan_id": self.base_plan_id,
            "study_id": self.study.id,
            "seeds": list(self.seeds),
            "baseline": self.study.baseline,
            "variants": [variant.to_dict() for variant in self._variants],
        }
        return {**summary, "matrix_id": fingerprint(summary)}
