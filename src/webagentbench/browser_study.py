"""Local browser study catalogs and separately resumable member runs."""

import copy
import stat
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from threading import Event, Lock

from .benchmark import BenchmarkDataset
from .browser import (
    _MAX_FILE_BYTES,
    _MAX_FILES,
    DEFAULT_TIMEOUT_MS,
    BrowserPlan,
    _bounded_read,
    _validate_timeout,
)
from .browser_report import (
    _arm_stats,
    _case_result,
    _check_comparable,
    _compare_browser_runs,
    _validated_plan,
)
from .browser_store import DEFAULT_LEASE_SECONDS, BrowserRunStore, _validate_shard
from .browser_study_graph import (
    BrowserStudyDependency,
    _canonical_dependencies,
    _execution_order,
    _graph_schedules,
    _MemberResult,
    _parse_dependencies,
    _partition_members,
    _readiness,
    _seed,
    _variant,
)
from .browser_worker import _validate_worker_timeout
from .model import _fields, _label, fingerprint, json_text, load_json
from .store import _LeasedStore, _publish_store

_SCHEMA_VERSION = 1
_CAPTURE_UNSTABLE = object()
_APPLICATION_ID = 0x414C5331  # ALS1
_MAX_RUNS = 64
_MAX_CASE_SLOTS = 4096
_MAX_ASSET_BYTES = 64 << 20
_MAX_DEFINITION_BYTES = 16 << 20
_CATALOG = """
CREATE TABLE study (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    study_id TEXT NOT NULL,
    definition TEXT NOT NULL
)
"""
_ASSETS = """
CREATE TABLE assets (
    digest TEXT PRIMARY KEY NOT NULL,
    contents BLOB NOT NULL CHECK (typeof(contents) = 'blob')
) WITHOUT ROWID
"""
_DEPENDENCY_GATES = """
CREATE TABLE dependency_gates (
    member_id TEXT PRIMARY KEY NOT NULL,
    evidence TEXT NOT NULL
) WITHOUT ROWID
"""
_WORK_COUNTS = ("claimed", "completed", "failed", "discarded")
_SCHEDULE_STATES = ("unprepared", "waiting", "blocked", "ready", "completed")
MAX_STUDY_WORKERS = 8
_CATALOG_CACHE = {}
_CATALOG_CACHE_LOCK = Lock()
_CATALOG_CACHE_LIMIT = 4
_CATALOG_CACHE_BYTES = 8 << 20
_REPORT_CACHE = {}
_REPORT_CACHE_LOCK = Lock()
_REPORT_CACHE_LIMIT = 8
_CAPTURE_CACHE = {}
_CAPTURE_CACHE_LOCK = Lock()
_CAPTURE_CACHE_LIMIT = 64


def _limit(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("Study limit must be a nonnegative integer")
    return value


def _claim_quotas(pending, available):
    if available is None:
        return pending
    quotas = []
    for index, count in enumerate(pending):
        remaining = len(pending) - index
        quota = min(count, (available + remaining - 1) // remaining)
        quotas.append(quota)
        available -= quota
    for index, count in enumerate(pending):
        extra = min(available, count - quotas[index])
        quotas[index] += extra
        available -= extra
    return quotas


def _run_list(value):
    if not isinstance(value, (tuple, list)) or not 1 <= len(value) <= _MAX_RUNS:
        raise ValueError(f"Study requires between 1 and {_MAX_RUNS} runs")
    return value


def _read_json(path):
    return load_json(_bounded_read(path, _MAX_DEFINITION_BYTES).decode("utf-8"))


def _input_path(root, filename):
    relative = Path(_label(filename, "Study input path"))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"Study input must be relative to the manifest: {filename!r}")
    located = (root / relative).resolve(strict=True)
    if not located.is_relative_to(root):
        raise ValueError(f"Study input is outside the manifest directory: {filename!r}")
    return located


def _fields_for_manifest(data):
    optional = {"baseline"}
    _fields(
        data,
        {"schema_version", "name", "runs"}
        | (data.keys() & optional if isinstance(data, dict) else set()),
        "Browser study",
    )
    if type(data["schema_version"]) is not int or data["schema_version"] != _SCHEMA_VERSION:
        raise ValueError(f"Browser study schema_version must be {_SCHEMA_VERSION}")


@dataclass(frozen=True)
class BrowserStudyRun:
    """One variant and seed with already materialized browser inputs."""

    variant: str
    seed: int
    dataset: BenchmarkDataset
    plan: BrowserPlan
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    depends_on: tuple[BrowserStudyDependency, ...] = ()

    @property
    def key(self):
        return self.variant, self.seed

    @cached_property
    def id(self):
        identity = {
            "variant": self.variant,
            "seed": self.seed,
            "dataset_id": self.dataset.id,
            "plan_id": self.plan.id,
            "timeout_ms": self.timeout_ms,
        }
        if self.depends_on:
            identity["depends_on"] = [edge.to_dict() for edge in self.depends_on]
        return fingerprint(identity)

    def to_dict(self):
        result = {
            "variant": self.variant,
            "seed": self.seed,
            "timeout_ms": self.timeout_ms,
            "dataset": self.dataset.to_dict(),
            "plan": self.plan.to_dict(),
        }
        if self.depends_on:
            result["depends_on"] = [edge.to_dict() for edge in self.depends_on]
        return result


@dataclass(frozen=True)
class BrowserStudy:
    """An immutable set of seeded, named local browser plans."""

    name: str
    runs: tuple[BrowserStudyRun, ...]
    baseline: str | None = None

    @classmethod
    def load(cls, path: Path):
        """Load a study manifest and resolve its inputs inside its directory."""
        path = Path(path).resolve(strict=True)
        data = _read_json(path)
        _fields_for_manifest(data)
        root = path.parent
        expected = {"variant", "seed", "dataset", "plan"}
        optional = {"fixture_root", "timeout_ms", "depends_on"}
        runs = []
        expanded_bytes = case_slots = definition_bytes = 0
        for entry in _run_list(data["runs"]):
            extras = entry.keys() & optional if isinstance(entry, dict) else set()
            _fields(entry, expected | extras, "Study run entry")
            dataset = BenchmarkDataset.from_dict(_read_json(_input_path(root, entry["dataset"])))
            plan_path = _input_path(root, entry["plan"])
            fixture_root = (
                _input_path(root, entry["fixture_root"]) if "fixture_root" in entry else None
            )
            plan = BrowserPlan.load(plan_path, fixture_root=fixture_root)
            run = BrowserStudyRun(
                entry["variant"],
                entry["seed"],
                dataset,
                plan,
                entry.get("timeout_ms", DEFAULT_TIMEOUT_MS),
                _parse_dependencies(entry.get("depends_on", []), maximum=_MAX_RUNS - 1),
            )
            expanded_bytes += sum(len(fixture.body) for fixture in plan.fixtures)
            case_slots += len(dataset.cases)
            definition_bytes += len(json_text(run.to_dict()))
            if (
                expanded_bytes > _MAX_ASSET_BYTES
                or case_slots > _MAX_CASE_SLOTS
                or definition_bytes > _MAX_DEFINITION_BYTES
            ):
                raise ValueError("Study exceeds the expanded case or byte limit")
            runs.append(run)
        return cls.from_runs(data["name"], runs, baseline=data.get("baseline"))

    @classmethod
    def from_runs(cls, name, runs, *, baseline=None):
        """Validate and canonically order a set of materialized study runs."""
        return cls._compile(name, runs, baseline=baseline, copy_definitions=True)

    @classmethod
    def _compile(cls, name, runs, *, baseline=None, copy_definitions):
        name = _label(name, "Study name")
        baseline = _variant(baseline) if baseline is not None else None
        by_key = {}
        total_slots = expanded_bytes = 0
        for item in _run_list(runs):
            if not isinstance(item, BrowserStudyRun):
                raise ValueError("Each study run must be a BrowserStudyRun")
            if not isinstance(item.dataset, BenchmarkDataset) or not isinstance(
                item.plan, BrowserPlan
            ):
                raise ValueError("Each study run must have a benchmark dataset and browser plan")
            variant, seed = _variant(item.variant), _seed(item.seed)
            if (variant, seed) in by_key:
                raise ValueError(f"Duplicate study run for variant {variant!r} and seed {seed}")
            _validate_timeout(item.timeout_ms)
            if copy_definitions:
                dataset = BenchmarkDataset.from_dict(item.dataset.to_dict())
                plan = _validated_plan(dataset, item.plan)
            else:
                dataset = item.dataset
                plan = item.plan
                plan.require_dataset(dataset)
            total_slots += len(dataset.cases)
            expanded_bytes += sum(len(fixture.body) for fixture in plan.fixtures)
            if total_slots > _MAX_CASE_SLOTS or expanded_bytes > _MAX_ASSET_BYTES:
                raise ValueError("Study exceeds the expanded case or fixture byte limit")
            dependencies = _canonical_dependencies(item.depends_on, _MAX_RUNS - 1)
            by_key[(variant, seed)] = replace(
                item,
                dataset=dataset,
                plan=plan,
                depends_on=dependencies,
            )
        if baseline is not None and baseline not in {variant for variant, _ in by_key}:
            raise ValueError(f"Study baseline variant is not defined: {baseline!r}")
        study = cls(
            name,
            tuple(sorted(by_key.values(), key=lambda item: (item.seed, item.variant))),
            baseline,
        )
        if study.has_dependencies:
            _execution_order(study.runs)
        definition_text = json_text(study.to_dict())
        if len(definition_text.encode("ascii")) > _MAX_DEFINITION_BYTES:
            raise ValueError("Study definition exceeds the byte limit")
        study.__dict__["_canonical_study"] = True
        study.__dict__["_definition_text"] = definition_text
        return study

    def to_dict(self):
        return {
            "schema_version": _SCHEMA_VERSION,
            "name": self.name,
            "baseline": self.baseline,
            "runs": [item.to_dict() for item in self.runs],
        }

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    @property
    def has_dependencies(self):
        return any(item.depends_on for item in self.runs)

    def execution_order(self):
        """List members in dependency order with seed and variant tie-breaks."""
        return _execution_order(self.runs) if self.has_dependencies else self.runs

    def partitions(self, count):
        """Assign each member to one deterministic, dependency-closed worker partition."""
        _validate_shard((0, count))
        return _partition_members(self.runs, count)


def _selected_members(study, shard):
    index, count = shard
    return {member.id for member in study.partitions(count)[index]}


def _asset_map(study):
    return {fixture.digest: fixture.body for entry in study.runs for fixture in entry.plan.fixtures}


def _study_definition_text(study):
    cached = study.__dict__.get("_definition_text")
    return json_text(study.to_dict()) if cached is None else cached


def _restore_catalog(data, assets):
    _fields_for_manifest(data)
    runs = []
    dataset_cache = {}
    plan_cache = {}
    previous_dataset = previous_dataset_value = None
    previous_manifest = previous_plan = None
    for entry in _run_list(data["runs"]):
        optional = {"depends_on"} & entry.keys() if isinstance(entry, dict) else set()
        _fields(
            entry,
            {"variant", "seed", "dataset", "plan", "timeout_ms"} | optional,
            "Stored study run",
        )
        raw_dataset = entry["dataset"]
        if previous_dataset is not None and raw_dataset == previous_dataset:
            dataset = previous_dataset_value
        else:
            dataset_text = json_text(raw_dataset)
            dataset = dataset_cache.get(dataset_text)
            if dataset is None:
                dataset = BenchmarkDataset.from_dict(raw_dataset)
                dataset_cache[dataset_text] = dataset
            previous_dataset = raw_dataset
            previous_dataset_value = dataset
        manifest = entry["plan"]
        if not isinstance(manifest, dict) or not isinstance(manifest.get("fixtures"), list):
            raise ValueError("Stored study plan has no fixture inventory")
        if previous_manifest is not None and manifest == previous_manifest:
            plan = previous_plan
        else:
            plan_text = json_text(manifest)
            plan = plan_cache.get(plan_text)
            if plan is None:
                digests = {}
                for fixture in manifest["fixtures"]:
                    _fields(fixture, {"path", "sha256"}, "Stored study fixture")
                    name = _label(fixture["path"], "Fixture path")
                    digest = _label(fixture["sha256"], "Fixture checksum")
                    if digest not in assets:
                        raise ValueError(f"Study catalog is missing fixture {name!r}")
                    digests[name] = digest
                plan = BrowserPlan._from_manifest(manifest, lambda name: assets[digests[name]])
                plan_cache[plan_text] = plan
            previous_manifest = manifest
            previous_plan = plan
        runs.append(
            BrowserStudyRun(
                entry["variant"],
                entry["seed"],
                dataset,
                plan,
                entry["timeout_ms"],
                _parse_dependencies(entry.get("depends_on", []), maximum=_MAX_RUNS - 1),
            )
        )
    study = BrowserStudy._compile(
        data["name"],
        runs,
        baseline=data.get("baseline"),
        copy_definitions=False,
    )
    if set(_asset_map(study)) != set(assets):
        raise ValueError("Study catalog has fixture content outside its definition")
    return study


def _member_snapshot(store, member):
    snapshot = store._load_snapshot()
    if (
        snapshot.dataset.id != member.dataset.id
        or snapshot.plan.id != member.plan.id
        or snapshot.timeout_ms != member.timeout_ms
    ):
        raise ValueError(f"Saved run {member.variant!r}/{member.seed} differs from the study")
    return snapshot


def _member_revision(metadata):
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _shared_browser(versions):
    versions = {version for version in versions if version is not None}
    if len(versions) > 1:
        raise ValueError("Study member runs use different Chromium versions")
    return next(iter(versions), None)


def _member_report(member, trace, prepared, details):
    outcomes = {} if trace is None else trace._outcome_map()
    tasks = {task.case_id: task for task in member.plan.tasks}
    rows = []
    results = {}
    groups = defaultdict(list)
    for case in member.dataset.cases:
        result = _case_result(case, tasks.get(case.id), outcomes.get(case.id))
        results[case.id] = result
        rows.append({"id": case.id, "group": case.group, **result})
        groups[case.group].append(result)
    metadata = {
        "member_id": member.id,
        "variant": member.variant,
        "seed": member.seed,
        "dataset_id": member.dataset.id,
        "dataset_name": member.dataset.name,
        "plan_id": member.plan.id,
        "timeout_ms": member.timeout_ms,
        "run_id": None if trace is None else trace._run_id_value(),
        "prepared": prepared,
        **_arm_stats(rows),
        "task_groups": {name: _arm_stats(results) for name, results in sorted(groups.items())},
    }
    if details:
        metadata["cases"] = rows
    return metadata, results


def _totals(rows):
    numbers = {
        key: sum(row[key] for row in rows)
        for key in (
            "planned",
            "not_planned",
            "attempted",
            "recorded",
            "scored",
            "passed",
            "incorrect",
            "invalid",
            "terminal_failure",
            "timeout",
            "failed",
            "missing",
        )
    }
    planned, attempted = numbers["planned"], numbers["attempted"]
    return {
        "runs": len(rows),
        "prepared_runs": sum(row["prepared"] for row in rows),
        "complete_runs": sum(row["missing"] == 0 for row in rows),
        **numbers,
        "attempt_coverage": attempted / planned if planned else None,
        "score_coverage": numbers["scored"] / planned if planned else None,
        "pass_rate": numbers["passed"] / attempted if attempted else None,
    }


def _paired_reports(study, traces, member_results=None):
    if study.baseline is None:
        return []
    reference = {entry.seed: entry for entry in study.runs if entry.variant == study.baseline}
    comparisons = []
    for candidate in study.runs:
        if candidate.variant == study.baseline:
            continue
        baseline = reference.get(candidate.seed)
        row = {
            "seed": candidate.seed,
            "baseline_variant": study.baseline,
            "candidate_variant": candidate.variant,
            "baseline_member_id": baseline.id if baseline is not None else None,
            "candidate_member_id": candidate.id,
        }
        if baseline is None:
            row.update(status="unavailable", reason="baseline_seed_not_planned")
        elif baseline.dataset.id != candidate.dataset.id:
            row.update(status="incomparable", reason="different_datasets")
        else:
            before, after = traces[baseline.id], traces[candidate.id]
            if before is None or after is None:
                row.update(status="unavailable", reason="run_has_no_bound_browser")
            else:
                try:
                    checked = _check_comparable(
                        baseline.plan, before, candidate.plan, after
                    )
                except ValueError as error:
                    row.update(status="incomparable", reason=str(error))
                else:
                    paired = _compare_browser_runs(
                        baseline.dataset,
                        baseline.plan,
                        before,
                        candidate.plan,
                        after,
                        allow_partial=True,
                        checked=checked,
                        case_results=(
                            None
                            if member_results is None
                            else (
                                member_results[baseline.id],
                                member_results[candidate.id],
                            )
                        ),
                    )
                    row.update(
                        status="compared",
                        comparison_id=paired["comparison_id"],
                        baseline_run_id=paired["runs"]["baseline"]["run_id"],
                        candidate_run_id=paired["runs"]["candidate"]["run_id"],
                        overlap=paired["overlap"],
                        paired=paired["paired"],
                        scored_paired=paired["scored_paired"],
                    )
        comparisons.append(row)
    return comparisons


def _graph_report(study, captures, gates):
    order = study.execution_order()
    if gates.keys() - {member.id for member in order if member.depends_on}:
        raise ValueError("Study contains a dependency gate for an unrelated member")
    members = {member.id: member for member in order}
    facts = {
        member_id: _MemberResult.for_trace(member, *captures[member_id])
        for member_id, member in members.items()
    }
    schedules = _graph_schedules(study.id, members, facts, gates)
    rows = {member_id: schedule for member_id, (schedule, _) in schedules.items()}
    counts = Counter(schedule["state"] for schedule in rows.values())
    return rows, {
        "order": [{"variant": member.variant, "seed": member.seed} for member in order],
        "counts": {state: counts[state] for state in _SCHEDULE_STATES},
    }


def _study_report(study, captures, gates, *, details=False):
    if study.has_dependencies:
        schedules, graph = _graph_report(study, captures, gates)
    else:
        if gates:
            raise ValueError("Study without dependencies has a dependency gate")
        schedules, graph = {}, None
    rows, traces = [], {}
    member_results = {}
    by_variant, by_dataset = defaultdict(list), defaultdict(list)
    for member in study.runs:
        prepared, trace = captures[member.id]
        traces[member.id] = trace
        row, results = _member_report(member, trace, prepared, details)
        member_results[member.id] = results
        if graph is not None:
            row["schedule"] = schedules[member.id]
        rows.append(row)
        by_variant[member.variant].append(row)
        by_dataset[member.dataset.id].append(row)
    version = _shared_browser(
        trace.browser_version for trace in traces.values() if trace is not None
    )
    result = {
        "schema_version": _SCHEMA_VERSION,
        "study_id": study.id,
        "name": study.name,
        "baseline_variant": study.baseline,
        "chromium_version": version,
        "totals": _totals(rows),
        "runs": rows,
        "variants": {name: _totals(group) for name, group in sorted(by_variant.items())},
        "datasets": {name: _totals(group) for name, group in sorted(by_dataset.items())},
        "paired": _paired_reports(study, traces, member_results),
    }
    if graph is not None:
        result["graph"] = graph
    return {**result, "report_id": fingerprint(result)}


class BrowserStudyStore(_LeasedStore):
    """A snapshot catalog and a directory of verified browser member stores."""

    def __init__(self, directory: Path, *, readonly=False, create=False):
        if readonly and create:
            raise ValueError("Cannot create a read-only study store")
        self.directory = Path(directory).resolve()
        self._readonly = readonly
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._runs = self.directory / "runs"
        catalog = self.directory / "study.sqlite"
        if catalog.is_symlink() or (catalog.exists() and not catalog.is_file()):
            raise ValueError("Study catalog must be a regular local file")
        super().__init__(catalog, readonly=readonly, create=create)

    def _require_writable(self):
        if self._readonly:
            raise ValueError("Cannot modify a read-only study store")

    def _load(self):
        token = self._snapshot_token()
        cached = self.__dict__.get("_study_cache")
        if token is not None and cached is not None and cached[0] == token:
            return cached[1]
        if self._format() != (_APPLICATION_ID, _SCHEMA_VERSION):
            raise ValueError("File is not a WebAgentBench browser study catalog")
        row = self.connection.execute(
            "SELECT study_id, CASE WHEN LENGTH(CAST(definition AS BLOB)) <= ? "
            "THEN definition END AS definition FROM study WHERE id = 1",
            (_MAX_DEFINITION_BYTES,),
        ).fetchone()
        if row is None or row["definition"] is None:
            raise ValueError("Study catalog has no supported definition")
        sizes = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(contents)), 0), COALESCE(MAX(LENGTH(contents)), 0) "
            "FROM assets"
        ).fetchone()
        if (
            not 1 <= sizes[0] <= _MAX_RUNS * _MAX_FILES
            or sizes[1] > _MAX_ASSET_BYTES
            or sizes[2] > _MAX_FILE_BYTES
        ):
            raise ValueError("Study catalog fixture content exceeds the supported limits")
        assets = dict(self.connection.execute("SELECT digest, contents FROM assets").fetchall())
        definition_text = row["definition"]
        study_id = row["study_id"]
        with _CATALOG_CACHE_LOCK:
            cached = _CATALOG_CACHE.get(study_id)
        if (
            cached is not None
            and cached[0] == definition_text
            and cached[1] == assets
        ):
            study = cached[2]
        else:
            definition = load_json(definition_text)
            study = _restore_catalog(definition, assets)
            if study.id != study_id or _study_definition_text(study) != json_text(definition):
                raise ValueError("Study catalog checksum differs from its definition")
            size = len(definition_text) + sum(
                len(key) + len(value) for key, value in assets.items()
            )
            if size <= _CATALOG_CACHE_BYTES:
                with _CATALOG_CACHE_LOCK:
                    if len(_CATALOG_CACHE) >= _CATALOG_CACHE_LIMIT:
                        _CATALOG_CACHE.pop(next(iter(_CATALOG_CACHE)), None)
                    _CATALOG_CACHE[study_id] = (definition_text, assets, study)
        if token is not None:
            self.__dict__["_study_cache"] = (token, study)
        return study

    def _run_entry(self, member):
        try:
            directory = self._runs.lstat()
        except FileNotFoundError:
            directory = None
        if directory is not None and not stat.S_ISDIR(directory.st_mode):
            raise ValueError("Study runs must be stored in a local directory")
        path = self._runs / f"{member.id}.sqlite"
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return path, None
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Study run must be a regular local file")
        return path, metadata

    def _run_path(self, member):
        return self._run_entry(member)[0]

    def _capture_member(self, member):
        path, metadata = self._run_entry(member)
        revisions = self.__dict__.setdefault("_capture_revisions", {})
        if metadata is None:
            revisions[member.id] = None
            self.__dict__.get("_capture_cache", {}).pop(member.id, None)
            return path, None, None
        revision = _member_revision(metadata)
        cache = self.__dict__.setdefault("_capture_cache", {})
        cached = cache.get(member.id)
        if cached is not None and cached[0] == revision:
            revisions[member.id] = revision
            return path, cached[1], cached[2]
        cache_key = (str(path), member.id, revision)
        with _CAPTURE_CACHE_LOCK:
            cached = _CAPTURE_CACHE.get(cache_key)
        if cached is not None:
            cache[member.id] = cached
            revisions[member.id] = revision
            return path, cached[1], cached[2]
        with BrowserRunStore(path, readonly=True) as store, store._transaction():
            snapshot = _member_snapshot(store, member)
            if snapshot.browser_version is None:
                store._validated_outcomes(snapshot)
                trace = None
            else:
                trace = store._export(snapshot, allow_partial=True)
        try:
            current = path.lstat()
        except OSError:
            unchanged = False
        else:
            unchanged = (
                stat.S_ISREG(current.st_mode)
                and _member_revision(current) == revision
            )
        if unchanged:
            entry = (revision, snapshot, trace)
            cache[member.id] = entry
            revisions[member.id] = revision
            with _CAPTURE_CACHE_LOCK:
                if len(_CAPTURE_CACHE) >= _CAPTURE_CACHE_LIMIT:
                    _CAPTURE_CACHE.pop(next(iter(_CAPTURE_CACHE)), None)
                _CAPTURE_CACHE[cache_key] = entry
        else:
            cache.pop(member.id, None)
            revisions[member.id] = _CAPTURE_UNSTABLE
        return path, snapshot, trace

    def _capture_token(self, study):
        revisions = self.__dict__.get("_capture_revisions", {})
        token = tuple(
            revisions.get(member.id, _CAPTURE_UNSTABLE)
            for member in study.runs
        )
        return (self._snapshot_token(), token), _CAPTURE_UNSTABLE not in token

    def _run_revision_token(self, study):
        token = []
        for member in study.runs:
            _, metadata = self._run_entry(member)
            token.append(None if metadata is None else _member_revision(metadata))
        return tuple(token)

    def _dependency_gates(self, study):
        if not study.has_dependencies:
            return {}
        if (
            self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'dependency_gates'"
            ).fetchone()
            is None
        ):
            raise ValueError("Study catalog is missing its dependency gates")
        valid = {member.id for member in study.runs if member.depends_on}
        gates = {}
        for item in self.connection.execute(
            "SELECT member_id, CASE WHEN LENGTH(evidence) <= ? THEN evidence END AS evidence "
            "FROM dependency_gates LIMIT ?",
            (_MAX_FILE_BYTES, _MAX_RUNS + 1),
        ):
            if item["member_id"] not in valid or item["evidence"] is None:
                raise ValueError("Study catalog contains an invalid dependency gate")
            value = load_json(item["evidence"])
            _fields(value, {"gate_id", "predecessors"}, "Study dependency gate")
            gates[item["member_id"]] = value
        return gates

    def _graph_status(self, study, captured, gates):
        captures = {
            key: (snapshot is not None, trace) for key, (_, snapshot, trace) in captured.items()
        }
        return _graph_report(study, captures, gates)

    def initialize(self, study: BrowserStudy) -> bool:
        """Atomically save all study inputs and verify repeated initialization."""
        self._require_writable()
        if not isinstance(study, BrowserStudy):
            raise ValueError("Study initialization requires a BrowserStudy")
        study = BrowserStudy.from_runs(study.name, study.runs, baseline=study.baseline)
        with self._transaction(write=True):
            identity = self._format()
            if identity == (_APPLICATION_ID, _SCHEMA_VERSION):
                if self._load().id != study.id:
                    raise ValueError("Study catalog already contains a different definition")
                return False
            if (
                identity != (0, 0)
                or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                is not None
            ):
                raise ValueError("The file is not an empty or supported study catalog")
            self.connection.execute(_CATALOG)
            self.connection.execute(_ASSETS)
            if study.has_dependencies:
                self.connection.execute(_DEPENDENCY_GATES)
            self.connection.execute(
                "INSERT INTO study VALUES (1, ?, ?)",
                (study.id, json_text(study.to_dict())),
            )
            self.connection.executemany(
                "INSERT INTO assets VALUES (?, ?)", sorted(_asset_map(study).items())
            )
            self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        return True

    def _prepare_run(self, member, path):
        def initialize(staged):
            with BrowserRunStore(staged, create=True) as store:
                store.initialize(member.dataset, member.plan, timeout_ms=member.timeout_ms)

        return _publish_store(path, initialize)

    def partition_report(self, count):
        """List planned cases and members for each independently runnable partition."""
        with self._transaction():
            study = self._load()
        return {
            "study_id": study.id,
            "partitions": [
                {
                    "index": index,
                    "planned_cases": sum(len(member.plan.tasks) for member in members),
                    "members": [
                        {"id": member.id, "variant": member.variant, "seed": member.seed}
                        for member in members
                    ],
                }
                for index, members in enumerate(study.partitions(count))
            ],
        }

    def prepare(self, *, limit=None, shard=(0, 1)):
        """Prepare at most the requested number of unprepared member stores."""
        self._require_writable()
        limit = _limit(limit)
        shard = _validate_shard(shard)
        with self._transaction():
            study = self._load()
            self._dependency_gates(study)
        selected = _selected_members(study, shard)
        prepared = created = processed = 0
        for member in study.runs:
            path = self._run_path(member)
            if member.id in selected and not path.exists() and (limit is None or processed < limit):
                created += self._prepare_run(member, path)
                processed += 1
            if path.exists():
                with BrowserRunStore(path, readonly=True) as store, store._transaction():
                    _member_snapshot(store, member)
                prepared += 1
        return {
            "study_id": study.id,
            "runs": len(study.runs),
            "prepared": prepared,
            "created": created,
            "unprepared": len(study.runs) - prepared,
        }

    def run(
        self,
        *,
        limit=None,
        lease_seconds=DEFAULT_LEASE_SECONDS,
        workers=1,
        shard=(0, 1),
        worker_timeout=None,
    ):
        """Execute at most the requested number of browser case claims."""
        self._require_writable()
        limit = _limit(limit)
        shard = _validate_shard(shard)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("Lease duration must be an integer from 1 to 86400 seconds")
        if type(workers) is not int or not 1 <= workers <= MAX_STUDY_WORKERS:
            raise ValueError(f"Study workers must be an integer from 1 to {MAX_STUDY_WORKERS}")
        _validate_worker_timeout(worker_timeout)
        worker_options = {"lease_seconds": lease_seconds, "worker_timeout": worker_timeout}
        with self._transaction(write=True):
            study = self._load()
            selected = _selected_members(study, shard)
            if not study.has_dependencies:
                if workers == 1:
                    return self._run_linear(study, limit, worker_options, selected)
                captured = {member.id: self._capture_member(member) for member in study.runs}
                return self._run_concurrent(
                    study, captured, {}, limit, worker_options, workers, selected
                )
        return self._run_graph(study, limit, worker_options, workers, selected)

    def _run_member(self, member, path, snapshot, version, remaining, options, stop=None):
        if stop is not None and stop.is_set():
            return dict.fromkeys(_WORK_COUNTS, 0), version
        with BrowserRunStore(path) as store:
            if version is not None and (snapshot.browser_version is None or stop is not None):
                store._bind_browser(snapshot.configuration_id, version)
            result = store.run(limit=remaining, _stop=stop, **options)
            if version is None:
                with store._transaction():
                    version = _member_snapshot(store, member).browser_version
        return result, version

    def _run_linear(self, study, limit, options, selected):
        counts = dict.fromkeys(_WORK_COUNTS, 0)
        prepared = []
        for member in study.runs:
            path = self._run_path(member)
            if path.exists():
                with BrowserRunStore(path, readonly=True) as store, store._transaction():
                    prepared.append((member, path, _member_snapshot(store, member)))
        version = _shared_browser(snapshot.browser_version for _, _, snapshot in prepared)
        for member, path, previous in prepared:
            if member.id not in selected:
                continue
            remaining = None if limit is None else limit - counts["claimed"]
            if remaining == 0:
                break
            result, version = self._run_member(member, path, previous, version, remaining, options)
            for name in _WORK_COUNTS:
                counts[name] += result[name]
        return {"study_id": study.id, **counts}

    def _save_gates(self, gates, pending):
        fresh = {
            member_id: gate
            for member_id, gate in pending
            if gate is not None and member_id not in gates
        }
        if fresh:
            with self._transaction(write=True):
                self.connection.executemany(
                    "INSERT INTO dependency_gates VALUES (?, ?)",
                    ((member_id, json_text(gate)) for member_id, gate in fresh.items()),
                )
            gates.update(fresh)

    def _run_graph(self, study, limit, options, workers, selected):
        counts = dict.fromkeys(_WORK_COUNTS, 0)
        study_id = study.id
        if limit == 0:
            return {"study_id": study_id, **counts}
        lock_path = self.directory / "study-worker.sqlite"
        if lock_path.is_symlink() or (lock_path.exists() and not lock_path.is_file()):
            raise ValueError("Study worker lock must be a local file")
        # Independent of the catalog so committed gates survive an interrupted browser worker.
        with _LeasedStore(lock_path, create=True) as worker, worker._transaction(write=True):
            with self._transaction():
                gates = self._dependency_gates(study)
                captured = {member.id: self._capture_member(member) for member in study.runs}
            if workers > 1:
                return self._run_concurrent(
                    study, captured, gates, limit, options, workers, selected
                )
            self._graph_status(study, captured, gates)
            version = _shared_browser(
                snapshot.browser_version
                for _, snapshot, _ in captured.values()
                if snapshot is not None
            )
            settled = {}
            for member in study.execution_order():
                path, snapshot, trace = captured[member.id]
                facts = _MemberResult.for_trace(member, snapshot is not None, trace)
                schedule, gate = _readiness(study_id, member, facts, settled, gates.get(member.id))
                remaining = None if limit is None else limit - counts["claimed"]
                if member.id in selected and schedule["state"] == "ready" and remaining != 0:
                    self._save_gates(gates, [(member.id, gate)])
                    result, version = self._run_member(
                        member,
                        path,
                        snapshot,
                        version,
                        remaining,
                        options,
                    )
                    for name in _WORK_COUNTS:
                        counts[name] += result[name]
                    _, _, trace = self._capture_member(member)
                    facts = _MemberResult.for_trace(member, True, trace)
                    schedule, _ = _readiness(
                        study_id,
                        member,
                        facts,
                        settled,
                        gates.get(member.id),
                    )
                settled[member.key] = member, facts, schedule
        return {"study_id": study_id, **counts}

    def _run_concurrent(self, study, captured, gates, limit, options, workers, selected):
        study_id = study.id
        counts = dict.fromkeys(_WORK_COUNTS, 0)
        members = {member.id: member for member in study.execution_order()}
        order = {member_id: position for position, member_id in enumerate(members)}
        facts = {
            key: _MemberResult.for_trace(member, captured[key][1] is not None, captured[key][2])
            for key, member in members.items()
        }
        version = _shared_browser(
            snapshot.browser_version for _, snapshot, _ in captured.values() if snapshot is not None
        )
        stop = Event()
        stalled, in_flight = set(), {}

        def execute(member, path, snapshot, expected_version, quota):
            try:
                return self._run_member(
                    member,
                    path,
                    snapshot,
                    expected_version,
                    quota,
                    options,
                    stop,
                )
            except BaseException:
                stop.set()
                raise

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="browser-study") as pool:
            try:
                while True:
                    schedules = _graph_schedules(study_id, members, facts, gates)
                    reserved = sum(quota for _, quota in in_flight.values())
                    available = None if limit is None else limit - counts["claimed"] - reserved
                    # Discover the platform with one real case before opening other browsers.
                    capacity = (1 if version is None else workers) - len(in_flight)
                    if available is not None:
                        capacity = min(capacity, available)
                    if capacity > 0 and not stop.is_set():
                        running = {member_id for member_id, _ in in_flight.values()}
                        ready = [
                            member_id
                            for member_id, (schedule, _) in schedules.items()
                            if member_id in selected
                            and schedule["state"] == "ready"
                            and member_id not in running
                            and member_id not in stalled
                        ][:capacity]
                        needed = [
                            len(members[key].plan.tasks) - facts[key].attempted for key in ready
                        ]
                        quotas = (
                            [1] if version is None and ready else _claim_quotas(needed, available)
                        )
                        self._save_gates(gates, ((key, schedules[key][1]) for key in ready))
                        for key, quota in zip(ready, quotas, strict=True):
                            path, snapshot, _ = captured[key]
                            future = pool.submit(
                                execute, members[key], path, snapshot, version, quota
                            )
                            in_flight[future] = key, quota
                    if not in_flight:
                        break

                    finished, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                    for future in sorted(finished, key=lambda item: order[in_flight[item][0]]):
                        key, quota = in_flight.pop(future)
                        result, actual_version = future.result()
                        version = _shared_browser((version, actual_version))
                        for name in _WORK_COUNTS:
                            counts[name] += result[name]
                        if result["claimed"] < quota or result["claimed"] == result["discarded"]:
                            stalled.add(key)
                        captured[key] = self._capture_member(members[key])
                        facts[key] = _MemberResult.for_trace(members[key], True, captured[key][2])
            except BaseException:
                stop.set()
                for future in in_flight:
                    future.cancel()
                raise
        return {"study_id": study_id, **counts}

    def export(self, variant: str, seed: int, *, allow_partial=False):
        """Export a verified browser run for one planned variant and seed."""
        key = _variant(variant), _seed(seed)
        with self._transaction():
            study = self._load()
            member = next((item for item in study.runs if item.key == key), None)
            if member is None:
                raise ValueError(f"Study has no run for variant {variant!r} and seed {seed}")
            if study.has_dependencies:
                gates = self._dependency_gates(study)
                captured = {item.id: self._capture_member(item) for item in study.runs}
                self._graph_status(study, captured, gates)
                _, snapshot, trace = captured[member.id]
                if snapshot is None:
                    raise ValueError(f"Study run {variant!r}/{seed} has not been prepared")
                if trace is None:
                    raise ValueError("Browser store has no recorded Chromium version")
                pending = len(member.plan.tasks) - len(trace.outcomes)
                if pending and not allow_partial:
                    raise ValueError(f"Browser store has {pending} pending tasks")
                return trace
        path = self._run_path(member)
        if not path.exists():
            raise ValueError(f"Study run {variant!r}/{seed} has not been prepared")
        with BrowserRunStore(path, readonly=True) as store, store._transaction():
            return store._export(_member_snapshot(store, member), allow_partial)

    def report(self, *, details=False):
        """Summarize verified run coverage and compatible seeded comparisons."""
        with self._transaction():
            study = self._load()
            gates = self._dependency_gates(study)
            gates_key = tuple(
                sorted((name, json_text(value)) for name, value in gates.items())
            )
            revision_token = self._run_revision_token(study)
            global_key = (study.id, revision_token, gates_key, details)
            with _REPORT_CACHE_LOCK:
                cached_report = _REPORT_CACHE.get(global_key)
            if cached_report is not None:
                return copy.deepcopy(cached_report)
            captured = {member.id: self._capture_member(member) for member in study.runs}
            cache_key, stable = self._capture_token(study)
        captures = {
            key: (snapshot is not None, trace) for key, (_, snapshot, trace) in captured.items()
        }
        cached = self.__dict__.get("_report_cache")
        if (
            stable
            and cached is not None
            and cached[0] == cache_key
            and cached[1] == details
        ):
            return copy.deepcopy(cached[2])
        report = _study_report(study, captures, gates, details=details)
        if stable:
            cached_report = copy.deepcopy(report)
            self.__dict__["_report_cache"] = (
                cache_key,
                details,
                cached_report,
            )
            global_key = (study.id, cache_key[1], gates_key, details)
            with _REPORT_CACHE_LOCK:
                if len(_REPORT_CACHE) >= _REPORT_CACHE_LIMIT:
                    _REPORT_CACHE.pop(next(iter(_REPORT_CACHE)), None)
                _REPORT_CACHE[global_key] = cached_report
        return report
