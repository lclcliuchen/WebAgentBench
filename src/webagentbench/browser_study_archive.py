"""Portable browser study definitions, fixtures, and verified trace snapshots."""

import copy
import os
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path
from re import fullmatch
from tempfile import NamedTemporaryFile
from threading import Lock
from types import MappingProxyType
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from .browser import _MAX_FILE_BYTES, _MAX_FILES, _MAX_TRACE_BYTES
from .browser_report import _read_run
from .browser_study import (
    _MAX_ASSET_BYTES,
    _MAX_DEFINITION_BYTES,
    _MAX_RUNS,
    BrowserStudy,
    BrowserStudyStore,
    _asset_map,
    _restore_catalog,
    _study_definition_text,
    _study_report,
)
from .browser_study_graph import _seed, _variant
from .model import _fields, fingerprint, json_text, load_json

_FORMAT = "webagentbench.browser-study-archive.v1"
_INDEX = "study.json"
_MAX_INDEX_BYTES = _MAX_DEFINITION_BYTES + _MAX_RUNS * _MAX_FILE_BYTES
_MAX_ENTRIES = 1 + _MAX_RUNS * (_MAX_FILES + 1)
_INDEX_FIELDS = {"format", "definition", "study_id", "members", "gates", "archive_id"}
_MEMBER_FIELDS = {"id", "prepared", "run_id"}
_ARCHIVE_CACHE = {}
_ARCHIVE_CACHE_LOCK = Lock()
_ARCHIVE_CACHE_LIMIT = 4


def _file_revision(path):
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _fixture_path(digest):
    return f"fixtures/{digest}"


def _trace_path(member_id):
    return f"runs/{member_id}.json"


def _data(value):
    return json_text(value).encode("ascii")


def _record(archive, name, contents):
    entry = ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = 0o100600 << 16
    archive.writestr(entry, contents, compress_type=ZIP_STORED)


def _entries(archive):
    listing = archive.infolist()
    if not 1 <= len(listing) <= _MAX_ENTRIES:
        raise ValueError("Browser study archive has an invalid number of records")
    result = {}
    for item in listing:
        if (
            item.filename in result
            or item.is_dir()
            or item.compress_type != ZIP_STORED
            or item.file_size != item.compress_size
            or item.flag_bits & 1
        ):
            raise ValueError("Browser study archive requires distinct uncompressed records")
        result[item.filename] = item
    return result


def _read_record(archive, entries, name, limit):
    item = entries.get(name)
    if item is None or not 0 <= item.file_size <= limit:
        raise ValueError(f"Browser study archive record {name!r} is missing or exceeds its limit")
    return archive.read(item)


def _read_json(archive, entries, name, limit):
    try:
        return load_json(_read_record(archive, entries, name, limit).decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError(f"Browser study archive record {name!r} is not valid JSON") from error


def _restore_study(archive, entries, definition):
    assets, total = {}, 0
    for name, item in entries.items():
        if not name.startswith("fixtures/"):
            continue
        digest = name.removeprefix("fixtures/")
        if not fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Browser study archive has an invalid fixture checksum")
        total += item.file_size
        if total > _MAX_ASSET_BYTES:
            raise ValueError("Browser study archive fixture bytes exceed the study limit")
        assets[digest] = _read_record(archive, entries, name, _MAX_FILE_BYTES)
    study = _restore_catalog(definition, assets)
    if _study_definition_text(study) != json_text(definition):
        raise ValueError("Browser study archive definition is not canonical")
    return study


def _restore_captures(archive, entries, study, members):
    if not isinstance(members, list) or len(members) != len(study.runs):
        raise ValueError("Browser study archive member inventory differs from its definition")
    captures, traces = {}, set()
    for member, record in zip(study.runs, members, strict=True):
        _fields(record, _MEMBER_FIELDS, "Browser study archive member")
        if record["id"] != member.id or type(record["prepared"]) is not bool:
            raise ValueError("Browser study archive members are invalid or out of order")
        prepared, run_id = record["prepared"], record["run_id"]
        trace = None
        if run_id is not None:
            if not prepared:
                raise ValueError("An unprepared browser study archive member cannot have a trace")
            name = _trace_path(member.id)
            raw = _read_json(archive, entries, name, _MAX_TRACE_BYTES)
            trace, actual_id, _ = _read_run(member.plan, raw, role="Archived", allow_partial=True)
            if actual_id != run_id or trace.timeout_ms != member.timeout_ms:
                raise ValueError("Archived trace does not match the study member")
            traces.add(name)
        captures[member.id] = (prepared, trace)
    return captures, traces


def _index(archive, entries):
    document = _read_json(archive, entries, _INDEX, _MAX_INDEX_BYTES)
    _fields(document, _INDEX_FIELDS, "Browser study archive index")
    if document["format"] != _FORMAT or not isinstance(document["gates"], dict):
        raise ValueError("Browser study archive format or gate inventory is invalid")
    for gate in document["gates"].values():
        _fields(gate, {"gate_id", "predecessors"}, "Browser study archive gate")
    identity = {name: value for name, value in document.items() if name != "archive_id"}
    if fingerprint(identity) != document["archive_id"]:
        raise ValueError("Browser study archive index checksum differs from its contents")
    return document


@dataclass(frozen=True)
class BrowserStudyArchive:
    """A portable snapshot that can be reverified without the original study files."""

    archive_id: str
    study: BrowserStudy
    _captures: MappingProxyType
    _gates: MappingProxyType

    @classmethod
    def load(cls, path: Path):
        """Load all records and verify fixture, trace, and dependency provenance."""
        path = Path(path)
        cache_key = None
        revision = _file_revision(path)
        if revision is not None:
            cache_key = (os.path.abspath(path), revision)
            with _ARCHIVE_CACHE_LOCK:
                cached = _ARCHIVE_CACHE.get(cache_key)
            if cached is not None:
                return cached
        try:
            with ZipFile(path, "r") as archive:
                entries = _entries(archive)
                document = _index(archive, entries)
                study = _restore_study(archive, entries, document["definition"])
                if study.id != document["study_id"]:
                    raise ValueError("Browser study archive identity differs from its definition")
                captures, traces = _restore_captures(archive, entries, study, document["members"])
                expected = {_INDEX, *traces, *map(_fixture_path, _asset_map(study))}
                if entries.keys() != expected:
                    raise ValueError("Browser study archive has records outside its inventory")
        except BadZipFile as error:
            raise ValueError("Invalid browser study archive container") from error
        report = _study_report(study, captures, document["gates"])
        archive = cls(
            document["archive_id"],
            study,
            MappingProxyType(captures),
            MappingProxyType(document["gates"]),
        )
        archive.__dict__["_study_report_id"] = report["report_id"]
        archive.__dict__["_report_cache"] = {False: report}
        if cache_key is not None and _file_revision(path) == revision:
            with _ARCHIVE_CACHE_LOCK:
                if len(_ARCHIVE_CACHE) >= _ARCHIVE_CACHE_LIMIT:
                    _ARCHIVE_CACHE.pop(next(iter(_ARCHIVE_CACHE)), None)
                _ARCHIVE_CACHE[cache_key] = archive
        return archive

    def _report_id(self):
        cached = self.__dict__.get("_study_report_id")
        if cached is None:
            cached = _study_report(
                self.study, self._captures, self._gates
            )["report_id"]
            self.__dict__["_study_report_id"] = cached
        return cached

    def report(self, *, details=False):
        """Return the verified report captured from the original study."""
        cache = self.__dict__.setdefault("_report_cache", {})
        cached = cache.get(details)
        if cached is None:
            report = _study_report(
                self.study, self._captures, self._gates, details=details
            )
            cache[details] = copy.deepcopy(report)
            return report
        return copy.deepcopy(cached)

    def trace(self, variant: str, seed: int):
        """Return the verified trace of a prepared member with a bound browser."""
        key = _variant(variant), _seed(seed)
        traces = self.__dict__.get("_trace_index")
        if traces is None:
            traces = {}
            for member in self.study.runs:
                _, trace = self._captures[member.id]
                traces[member.key] = trace
            self.__dict__["_trace_index"] = traces
        if key not in traces:
            raise ValueError(f"No archived member {variant!r}/{seed}")
        trace = traces[key]
        if trace is None:
            raise ValueError(f"Archived member {variant!r}/{seed} has no browser trace")
        return trace


def _snapshot(directory, allow_partial):
    with BrowserStudyStore(directory, readonly=True) as store, store._transaction():
        study = store._load()
        gates = store._dependency_gates(study)
        captures = {}
        for member in study.execution_order():
            _, snapshot, trace = store._capture_member(member)
            captures[member.id] = (snapshot is not None, trace)
    _check_coverage(study, captures, gates, allow_partial)
    return study, captures, gates


def _check_coverage(study, captures, gates, allow_partial):
    report = _study_report(study, captures, gates)
    if not allow_partial and report["totals"]["missing"]:
        raise ValueError("Browser study has missing outcomes; pass allow_partial to archive it")


def _write_snapshot(archive, study, captures, gates):
    assets = _asset_map(study)
    members = []
    for member in study.runs:
        prepared, trace = captures[member.id]
        document = None if trace is None else trace.to_dict()
        members.append(
            {
                "id": member.id,
                "prepared": prepared,
                "run_id": None if document is None else document["run_id"],
            }
        )
        if document is not None:
            encoded = _data(document)
            if len(encoded) > _MAX_TRACE_BYTES:
                raise ValueError("A browser study trace exceeds the portable archive limit")
            _record(archive, _trace_path(member.id), encoded)
    index = {
        "format": _FORMAT,
        "definition": study.to_dict(),
        "study_id": study.id,
        "members": members,
        "gates": gates,
    }
    archive_id = fingerprint(index)
    encoded = _data({**index, "archive_id": archive_id})
    if len(encoded) > _MAX_INDEX_BYTES:
        raise ValueError("Browser study archive index exceeds its limit")
    _record(archive, _INDEX, encoded)
    for digest, contents in sorted(assets.items()):
        _record(archive, _fixture_path(digest), contents)
    return archive_id


def write_browser_study_archive(directory: Path, destination: Path, *, allow_partial=False):
    """Write an atomically replaced archive of local browser study evidence.

    Args:
        directory: Browser study directory to read.
        destination: File to create or replace after verifying the evidence.
        allow_partial: Include any missing outcomes in the archive report.

    Returns:
        The content identity of the written archive.

    Raises:
        ValueError: Evidence is invalid, missing outcomes, or overlaps the destination.
    """
    source = Path(directory).resolve()
    target = Path(destination)
    resolved = target.resolve()
    if resolved.is_relative_to(source):
        relative = resolved.relative_to(source)
        if relative.parts and (
            relative.parts[0] == "runs"
            or fullmatch(r"study(?:-worker)?\.sqlite(?:-wal|-shm|-journal)?", relative.parts[0])
        ):
            raise ValueError("Browser study archive output overlaps the source stores")
    study, captures, gates = _snapshot(source, allow_partial)
    return _publish_archive(target, study, captures, gates)


def _publish_archive(target, study, captures, gates):
    staged = None
    try:
        with NamedTemporaryFile("w+b", dir=target.parent, delete=False) as stream:
            staged = Path(stream.name)
            with ZipFile(stream, "w") as archive:
                archive_id = _write_snapshot(archive, study, captures, gates)
            stream.flush()
            os.fsync(stream.fileno())
        staged.replace(target)
        return archive_id
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _merge_traces(member, before, after):
    if before is None or after is None:
        return after if before is None else before
    if before.browser_version != after.browser_version:
        raise ValueError("Browser study archive shards use different Chromium versions")
    outcomes = {item.case_id: item for item in before.outcomes}
    for item in after.outcomes:
        previous = outcomes.get(item.case_id)
        if previous is not None and _data(previous.to_dict()) != _data(item.to_dict()):
            raise ValueError(
                f"Conflicting archived browser outcomes for {member.variant!r}/{member.seed} "
                f"case {item.case_id!r}"
            )
        outcomes[item.case_id] = item
    return replace(before, outcomes=tuple(outcomes[key] for key in sorted(outcomes)))


def merge_browser_study_archives(sources, destination: Path, *, allow_partial=False):
    """Join verified outcomes from separate archives of the same browser study.

    Args:
        sources: Iterable of local browser study archive paths.
        destination: Separate file to replace after validating the merged evidence.
        allow_partial: Publish the merged report even if planned outcomes are missing.

    Returns:
        The content identity of the merged archive.

    Raises:
        ValueError: Sources overlap the output, differ in definition, or contain conflicting evidence.
    """
    if isinstance(sources, (str, Path)):
        raise ValueError("Supply a sequence of browser study archive paths")
    paths = tuple(islice(sources, _MAX_RUNS + 1))
    if not 2 <= len(paths) <= _MAX_RUNS:
        raise ValueError(f"Archive merge requires between 2 and {_MAX_RUNS} input files")
    target = Path(destination)
    resolved = target.resolve()
    study, captures, gates = None, {}, {}
    for path in paths:
        source = Path(path).resolve(strict=True)
        if resolved == source or (target.exists() and target.samefile(source)):
            raise ValueError("Merged browser study archive must use a separate destination")
        archive = BrowserStudyArchive.load(source)
        if study is None:
            study = archive.study
        elif archive.study.id != study.id:
            raise ValueError("Browser study archive shards have different study identities")
        for member in study.runs:
            prepared, trace = archive._captures[member.id]
            previous_prepared, previous_trace = captures.get(member.id, (False, None))
            captures[member.id] = (
                previous_prepared or prepared,
                _merge_traces(member, previous_trace, trace),
            )
        for member_id, gate in archive._gates.items():
            if member_id in gates and gates[member_id] != gate:
                raise ValueError(
                    "Browser study archive shards have conflicting predecessor evidence"
                )
            gates[member_id] = gate
    _check_coverage(study, captures, gates, allow_partial)
    return _publish_archive(target, study, captures, gates)
