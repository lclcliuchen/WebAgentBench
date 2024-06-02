"""Local browser study catalogs and separately resumable member runs."""

import os
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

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
    _validated_plan,
    compare_browser_runs,
)
from .browser_store import DEFAULT_LEASE_SECONDS, BrowserRunStore
from .model import _fields, _label, fingerprint, json_text, load_json
from .store import _LeasedStore

_SCHEMA_VERSION = 1
_APPLICATION_ID = 0x414C5331  # ALS1
_MAX_RUNS = 64
_MAX_CASE_SLOTS = 4096
_MAX_ASSET_BYTES = 64 << 20
_MAX_DEFINITION_BYTES = 16 << 20
_VARIANT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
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
_WORK_COUNTS = ("claimed", "completed", "failed", "discarded")


def _variant(name):
    if not isinstance(name, str) or not _VARIANT.fullmatch(name):
        raise ValueError("Variant names must be letter-led identifiers up to 64 characters")
    return name


def _seed(value):
    if type(value) is not int or not 0 <= value < 2**32:
        raise ValueError("Study seeds must be integers between 0 and 4294967295")
    return value


def _limit(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("Study limit must be a nonnegative integer")
    return value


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

    @property
    def key(self):
        return self.variant, self.seed

    @property
    def id(self):
        return fingerprint(
            {
                "variant": self.variant,
                "seed": self.seed,
                "dataset_id": self.dataset.id,
                "plan_id": self.plan.id,
                "timeout_ms": self.timeout_ms,
            }
        )

    def to_dict(self):
        return {
            "variant": self.variant,
            "seed": self.seed,
            "timeout_ms": self.timeout_ms,
            "dataset": self.dataset.to_dict(),
            "plan": self.plan.to_dict(),
        }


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
        optional = {"fixture_root", "timeout_ms"}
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
            dataset = BenchmarkDataset.from_dict(item.dataset.to_dict())
            plan = _validated_plan(dataset, item.plan)
            total_slots += len(dataset.cases)
            expanded_bytes += sum(len(fixture.body) for fixture in plan.fixtures)
            if total_slots > _MAX_CASE_SLOTS or expanded_bytes > _MAX_ASSET_BYTES:
                raise ValueError("Study exceeds the expanded case or fixture byte limit")
            by_key[(variant, seed)] = replace(item, dataset=dataset, plan=plan)
        if baseline is not None and baseline not in {variant for variant, _ in by_key}:
            raise ValueError(f"Study baseline variant is not defined: {baseline!r}")
        study = cls(
            name,
            tuple(sorted(by_key.values(), key=lambda item: (item.seed, item.variant))),
            baseline,
        )
        if len(json_text(study.to_dict()).encode("ascii")) > _MAX_DEFINITION_BYTES:
            raise ValueError("Study definition exceeds the byte limit")
        return study

    def to_dict(self):
        return {
            "schema_version": _SCHEMA_VERSION,
            "name": self.name,
            "baseline": self.baseline,
            "runs": [item.to_dict() for item in self.runs],
        }

    @property
    def id(self):
        return fingerprint(self.to_dict())


def _asset_map(study):
    return {fixture.digest: fixture.body for entry in study.runs for fixture in entry.plan.fixtures}


def _restore_catalog(data, assets):
    _fields_for_manifest(data)
    runs = []
    for entry in _run_list(data["runs"]):
        _fields(entry, {"variant", "seed", "dataset", "plan", "timeout_ms"}, "Stored study run")
        dataset = BenchmarkDataset.from_dict(entry["dataset"])
        manifest = entry["plan"]
        if not isinstance(manifest, dict) or not isinstance(manifest.get("fixtures"), list):
            raise ValueError("Stored study plan has no fixture inventory")
        digests = {}
        for fixture in manifest["fixtures"]:
            _fields(fixture, {"path", "sha256"}, "Stored study fixture")
            name = _label(fixture["path"], "Fixture path")
            digest = _label(fixture["sha256"], "Fixture checksum")
            if digest not in assets:
                raise ValueError(f"Study catalog is missing fixture {name!r}")
            digests[name] = digest
        plan = BrowserPlan._from_manifest(manifest, lambda name: assets[digests[name]])
        runs.append(
            BrowserStudyRun(entry["variant"], entry["seed"], dataset, plan, entry["timeout_ms"])
        )
    study = BrowserStudy.from_runs(data["name"], runs, baseline=data.get("baseline"))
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


def _shared_browser(versions):
    versions = {version for version in versions if version is not None}
    if len(versions) > 1:
        raise ValueError("Study member runs use different Chromium versions")
    return next(iter(versions), None)


def _member_report(member, trace, prepared, details):
    outcomes = {} if trace is None else {item.case_id: item for item in trace.outcomes}
    tasks = {task.case_id: task for task in member.plan.tasks}
    rows = []
    groups = defaultdict(list)
    for case in member.dataset.cases:
        result = _case_result(case, tasks.get(case.id), outcomes.get(case.id))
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
        "run_id": None if trace is None else trace.to_dict()["run_id"],
        "prepared": prepared,
        **_arm_stats(rows),
        "task_groups": {name: _arm_stats(results) for name, results in sorted(groups.items())},
    }
    if details:
        metadata["cases"] = rows
    return metadata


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


def _paired_reports(study, traces):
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
                    _check_comparable(baseline.plan, before, candidate.plan, after)
                except ValueError as error:
                    row.update(status="incomparable", reason=str(error))
                else:
                    paired = compare_browser_runs(
                        baseline.dataset,
                        baseline.plan,
                        before,
                        candidate.plan,
                        after,
                        allow_partial=True,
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
        if self._format() != (_APPLICATION_ID, _SCHEMA_VERSION):
            raise ValueError("File is not an AgentLab browser study catalog")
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
        definition = load_json(row["definition"])
        study = _restore_catalog(definition, assets)
        if study.id != row["study_id"] or json_text(study.to_dict()) != json_text(definition):
            raise ValueError("Study catalog checksum differs from its definition")
        return study

    def _run_path(self, member):
        if self._runs.is_symlink() or (self._runs.exists() and not self._runs.is_dir()):
            raise ValueError("Study runs must be stored in a local directory")
        path = self._runs / f"{member.id}.sqlite"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Study run must be a regular local file")
        return path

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
        self._runs.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=self._runs) as temporary:
            staged = Path(temporary) / "run.sqlite"
            with BrowserRunStore(staged, create=True) as store:
                store.initialize(member.dataset, member.plan, timeout_ms=member.timeout_ms)
            try:
                os.link(staged, path)
            except FileExistsError:
                return False
        return True

    def prepare(self, *, limit=None):
        """Prepare at most the requested number of unprepared member stores."""
        self._require_writable()
        limit = _limit(limit)
        with self._transaction():
            study = self._load()
        prepared = created = processed = 0
        for member in study.runs:
            path = self._run_path(member)
            if not path.exists() and (limit is None or processed < limit):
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

    def run(self, *, limit=None, lease_seconds=DEFAULT_LEASE_SECONDS):
        """Execute at most the requested number of browser case claims."""
        self._require_writable()
        limit = _limit(limit)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("Lease duration must be an integer from 1 to 86400 seconds")
        counts = dict.fromkeys(_WORK_COUNTS, 0)
        # Serialize study-level workers so subsequent members can inherit the first platform.
        with self._transaction(write=True):
            study = self._load()
            prepared = []
            for member in study.runs:
                path = self._run_path(member)
                if path.exists():
                    with BrowserRunStore(path, readonly=True) as store, store._transaction():
                        prepared.append((member, path, _member_snapshot(store, member)))
            version = _shared_browser(snapshot.browser_version for _, _, snapshot in prepared)
            for member, path, previous in prepared:
                remaining = None if limit is None else limit - counts["claimed"]
                if remaining == 0:
                    break
                with BrowserRunStore(path) as store:
                    if version is not None and previous.browser_version is None:
                        store._bind_browser(previous.configuration_id, version)
                    result = store.run(limit=remaining, lease_seconds=lease_seconds)
                    if version is None:
                        with store._transaction():
                            version = _member_snapshot(store, member).browser_version
                    for name in _WORK_COUNTS:
                        counts[name] += result[name]
        return {"study_id": study.id, **counts}

    def export(self, variant: str, seed: int, *, allow_partial=False):
        """Export a verified browser run for one planned variant and seed."""
        key = _variant(variant), _seed(seed)
        with self._transaction():
            study = self._load()
        member = next((item for item in study.runs if item.key == key), None)
        if member is None:
            raise ValueError(f"Study has no run for variant {variant!r} and seed {seed}")
        path = self._run_path(member)
        if not path.exists():
            raise ValueError(f"Study run {variant!r}/{seed} has not been prepared")
        with BrowserRunStore(path, readonly=True) as store, store._transaction():
            return store._export(_member_snapshot(store, member), allow_partial)

    def report(self, *, details=False):
        """Summarize verified run coverage and compatible seeded comparisons."""
        with self._transaction():
            study = self._load()
        rows = []
        traces = {}
        by_variant = defaultdict(list)
        by_dataset = defaultdict(list)
        for member in study.runs:
            path = self._run_path(member)
            prepared = path.exists()
            trace = None
            if prepared:
                with BrowserRunStore(path, readonly=True) as store, store._transaction():
                    snapshot = _member_snapshot(store, member)
                    if snapshot.browser_version is None:
                        store._validated_outcomes(snapshot)
                    else:
                        trace = store._export(snapshot, allow_partial=True)
            traces[member.id] = trace
            row = _member_report(member, trace, prepared, details)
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
            "paired": _paired_reports(study, traces),
        }
        return {**result, "report_id": fingerprint(result)}
