"""Resumable queues and immutable archives for sealed BrowserGym Core suites."""

from dataclasses import dataclass, replace

from .benchmark import BenchmarkDataset
from .browser import _MAX_FILE_BYTES, _MAX_FILES, _MAX_TOTAL_BYTES, BrowserPlan
from .browser_report import _validated_plan
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    _MAX_IMAGE_BYTES,
    _MAX_IMAGE_TOTAL,
    BrowserGymTrace,
    _case_evidence,
    _identity,
    _Images,
    _verify_packages,
    _verify_trace,
)
from .browsergym_runtime import _check_dependencies, _open_browsergym
from .browsergym_suite import BrowserGymSuite
from .model import _fields, _label, fingerprint, json_text, load_json
from .store import _LEASE_SCHEMA, _LeasedStore, _now_ms

_APPLICATION_ID = 0x414C4731  # ALG1
_SCHEMA_VERSION = 1
DEFAULT_BROWSERGYM_LEASE_SECONDS = 90
_SCHEMA = (
    """CREATE TABLE workload (
           id INTEGER PRIMARY KEY CHECK (id = 1),
           definition TEXT NOT NULL,
           workload_id TEXT NOT NULL,
           chromium TEXT,
           runtime_id TEXT,
           CHECK ((chromium IS NULL) = (runtime_id IS NULL))
       )""",
    """CREATE TABLE fixtures (
           path TEXT PRIMARY KEY,
           content BLOB NOT NULL CHECK (typeof(content) = 'blob')
       ) WITHOUT ROWID""",
    """CREATE TABLE cases (
           position INTEGER PRIMARY KEY CHECK (position >= 0),
           case_id TEXT NOT NULL UNIQUE,
           evidence TEXT,
           evidence_id TEXT,
           CHECK ((evidence IS NULL) = (evidence_id IS NULL))
       )""",
    """CREATE TABLE images (
           digest TEXT PRIMARY KEY,
           content BLOB NOT NULL CHECK (typeof(content) = 'blob')
       ) WITHOUT ROWID""",
    _LEASE_SCHEMA,
)
_READY = (
    "FROM cases LEFT JOIN worker_leases USING (position) WHERE evidence IS NULL "
    "AND (expires_at_ms IS NULL OR expires_at_ms <= ?) "
)


def _definition(dataset, plan, suite, packages):
    return {
        "dataset": dataset.to_dict(),
        "plan": plan.to_dict(),
        "suite": suite.to_dict(),
        "packages": packages,
    }


def _runtime_id(workload_id, chromium):
    return fingerprint({"workload_id": workload_id, "chromium": chromium})


def _evidence_id(runtime_id, position, evidence):
    return fingerprint({"runtime_id": runtime_id, "position": position, "evidence": evidence})


@dataclass(frozen=True)
class _Snapshot:
    dataset: BenchmarkDataset
    plan: BrowserPlan
    suite: BrowserGymSuite
    packages: dict[str, str]
    workload_id: str
    chromium: str | None
    runtime_id: str | None

    @property
    def runtime(self):
        return {"packages": self.packages, "chromium": self.chromium}


@dataclass(frozen=True)
class _Claim:
    position: int
    case_id: str
    token: str


class BrowserGymRunStore(_LeasedStore):
    """A durable local queue for a bound BrowserGym Core suite."""

    def initialize(
        self, dataset: BenchmarkDataset, plan: BrowserPlan, suite: BrowserGymSuite
    ) -> bool:
        """Seal the benchmark inputs, fixture bytes, and package versions in one transaction."""
        dataset = BenchmarkDataset.from_dict(dataset.to_dict())
        plan = _validated_plan(dataset, plan)
        suite = BrowserGymSuite.from_dict(suite.to_dict())
        suite.require_plan(plan)
        definition = _definition(dataset, plan, suite, _check_dependencies())
        workload_id = fingerprint(definition)
        payload = json_text(definition)
        if len(payload.encode("utf-8")) > _MAX_ARCHIVE_BYTES:
            raise ValueError("BrowserGym store workload exceeds its byte budget")
        with self._transaction(write=True):
            identity = self._format()
            if identity == (_APPLICATION_ID, _SCHEMA_VERSION):
                if self._load_snapshot().workload_id != workload_id:
                    raise ValueError("BrowserGym store already contains a different workload")
                return False
            if (
                identity != (0, 0)
                or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                is not None
            ):
                raise ValueError("The file is not an empty or supported AgentLab BrowserGym store")
            for statement in _SCHEMA:
                self.connection.execute(statement)
            self.connection.execute(
                "INSERT INTO workload (id, definition, workload_id) VALUES (1, ?, ?)",
                (payload, workload_id),
            )
            self.connection.executemany(
                "INSERT INTO fixtures VALUES (?, ?)",
                ((fixture.path, fixture.body) for fixture in plan.fixtures),
            )
            self.connection.executemany(
                "INSERT INTO cases (position, case_id) VALUES (?, ?)",
                ((position, case.case_id) for position, case in enumerate(suite.cases)),
            )
            self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        return True

    def _load_plan(self, manifest):
        count, size, largest = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(content)), 0), COALESCE(MAX(LENGTH(content)), 0) FROM fixtures"
        ).fetchone()
        if not 1 <= count <= _MAX_FILES or size > _MAX_TOTAL_BYTES or largest > _MAX_FILE_BYTES:
            raise ValueError("BrowserGym store fixtures exceed the sealed bounds")
        files = dict(self.connection.execute("SELECT path, content FROM fixtures"))

        def read(path):
            if path not in files:
                raise ValueError(f"BrowserGym store is missing fixture {path!r}")
            return files[path]

        plan = BrowserPlan._from_manifest(manifest, read)
        if {fixture.path for fixture in plan.fixtures} != files.keys():
            raise ValueError("BrowserGym store fixture inventory differs from the sealed plan")
        return plan

    def _load_snapshot(self):
        if self._format() != (_APPLICATION_ID, _SCHEMA_VERSION):
            raise ValueError("File is not an AgentLab BrowserGym store")
        row = self.connection.execute(
            "SELECT CASE WHEN LENGTH(CAST(definition AS BLOB)) <= ? THEN definition END AS definition, "
            "workload_id, chromium, runtime_id FROM workload WHERE id = 1",
            (_MAX_ARCHIVE_BYTES,),
        ).fetchone()
        if row is None or row["definition"] is None:
            raise ValueError("BrowserGym store has no bounded workload definition")
        definition = load_json(row["definition"])
        _fields(definition, {"dataset", "plan", "suite", "packages"}, "BrowserGym store workload")
        dataset = BenchmarkDataset.from_dict(definition["dataset"])
        plan = self._load_plan(definition["plan"])
        plan.require_dataset(dataset)
        suite = BrowserGymSuite.from_dict(definition["suite"])
        suite.require_plan(plan)
        packages = definition["packages"]
        _verify_packages(packages)
        workload_id = fingerprint(_definition(dataset, plan, suite, packages))
        if fingerprint(definition) != workload_id or row["workload_id"] != workload_id:
            raise ValueError("BrowserGym store workload checksum failed")
        chromium, runtime_id = row["chromium"], row["runtime_id"]
        if chromium is not None:
            _label(chromium, "BrowserGym Chromium version")
            if len(chromium) > 128 or not chromium.isprintable():
                raise ValueError("BrowserGym store Chromium version has an invalid label")
        if runtime_id != (_runtime_id(workload_id, chromium) if chromium is not None else None):
            raise ValueError("BrowserGym store runtime checksum failed")
        return _Snapshot(dataset, plan, suite, packages, workload_id, chromium, runtime_id)

    def _check_queue(self, suite):
        items = [
            tuple(row)
            for row in self.connection.execute(
                "SELECT position, case_id FROM cases ORDER BY position"
            )
        ]
        if items != [(index, case.case_id) for index, case in enumerate(suite.cases)]:
            raise ValueError("BrowserGym store case order or IDs differ from the bound suite")
        if (
            self.connection.execute(
                "SELECT 1 FROM worker_leases LEFT JOIN cases USING (position) "
                "WHERE cases.position IS NULL OR evidence IS NOT NULL LIMIT 1"
            ).fetchone()
            is not None
        ):
            raise ValueError("BrowserGym store has a lease outside the pending cases")

    def _image_count(self):
        count, size, largest = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(content)), 0), COALESCE(MAX(LENGTH(content)), 0) FROM images"
        ).fetchone()
        if count > 192 or size > _MAX_IMAGE_TOTAL or largest > _MAX_IMAGE_BYTES:
            raise ValueError("BrowserGym store images exceed the portable trace budget")
        return count

    def _bind_chromium(self, workload_id, chromium):
        runtime_id = _runtime_id(workload_id, chromium)
        with self._transaction(write=True):
            row = self.connection.execute(
                "SELECT workload_id, chromium, runtime_id FROM workload WHERE id = 1"
            ).fetchone()
            if row is None or row["workload_id"] != workload_id:
                raise ValueError("BrowserGym store workload changed")
            if row["chromium"] is None and row["runtime_id"] is None:
                self.connection.execute(
                    "UPDATE workload SET chromium = ?, runtime_id = ? WHERE id = 1",
                    (chromium, runtime_id),
                )
            elif (row["chromium"], row["runtime_id"]) != (chromium, runtime_id):
                raise ValueError(
                    f"BrowserGym store requires Chromium {row['chromium']} but worker uses {chromium}"
                )
        return runtime_id

    def _claim_next(self, suite, lease_seconds):
        with self._transaction(write=True):
            now = _now_ms()
            row = self.connection.execute(
                "SELECT cases.position, case_id " + _READY + "ORDER BY position LIMIT 1", (now,)
            ).fetchone()
            if row is None:
                return None
            position, case_id = row
            if not 0 <= position < len(suite.cases) or suite.cases[position].case_id != case_id:
                raise ValueError("BrowserGym store claim differs from the bound case")
            token = self._lease_position(position, now + lease_seconds * 1000)
        return _Claim(position, case_id, token)

    def _commit(self, claim, runtime_id, evidence, images):
        with self._transaction(write=True):
            if not self._delete_claim(claim.position, claim.token):
                return False
            changed = self.connection.execute(
                "UPDATE cases SET evidence = ?, evidence_id = ? "
                "WHERE position = ? AND case_id = ? AND evidence IS NULL "
                "AND ? = (SELECT runtime_id FROM workload WHERE id = 1)",
                (
                    json_text(evidence),
                    _evidence_id(runtime_id, claim.position, evidence),
                    claim.position,
                    claim.case_id,
                    runtime_id,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("BrowserGym store case or runtime changed during the claim")
            for digest, data in images.pngs.items():
                prior = self.connection.execute(
                    "SELECT content FROM images WHERE digest = ?", (digest,)
                ).fetchone()
                if prior is None:
                    self.connection.execute("INSERT INTO images VALUES (?, ?)", (digest, data))
                elif prior["content"] != data:
                    raise ValueError("BrowserGym store image differs from its recorded checksum")
            self._image_count()
        return True

    def run(self, *, limit=None, lease_seconds=DEFAULT_BROWSERGYM_LEASE_SECONDS):
        """Run available cases in one local browser and atomically retain their complete evidence."""
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("BrowserGym worker limit must be a nonnegative integer")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("BrowserGym lease duration must be an integer from 1 to 86400 seconds")
        counts = {"claimed": 0, "completed": 0, "discarded": 0}
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            if (
                limit == 0
                or self.connection.execute(
                    "SELECT 1 " + _READY + "LIMIT 1", (_now_ms(),)
                ).fetchone()
                is None
            ):
                return counts
        packages = _check_dependencies()
        if packages != snapshot.packages:
            raise ValueError("BrowserGym worker package versions differ from the sealed workload")
        with _open_browsergym(snapshot.plan) as (version, execute):
            runtime_id = self._bind_chromium(snapshot.workload_id, version)
            runtime = {"packages": packages, "chromium": version}
            while limit is None or counts["claimed"] < limit:
                claim = self._claim_next(snapshot.suite, lease_seconds)
                if claim is None:
                    break
                counts["claimed"] += 1
                case = snapshot.suite.cases[claim.position]
                try:
                    images = _Images()
                    evidence = _case_evidence(case, execute(case, images.add))
                    one = replace(snapshot.suite, cases=(case,))
                    report = _identity(snapshot.dataset, snapshot.plan, one, runtime, [evidence])
                    _verify_trace(snapshot.dataset, snapshot.plan, one, report, images)
                    committed = self._commit(claim, runtime_id, evidence, images)
                except BaseException:
                    self._release_claim(claim.position, claim.token)
                    raise
                counts["completed" if committed else "discarded"] += 1
        return counts

    def status(self):
        """Read queue and lease state without requiring the BrowserGym runtime."""
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            now = _now_ms()
            counts = dict(
                self.connection.execute(
                    "SELECT COUNT(*) AS total, COUNT(evidence) AS completed, "
                    "COUNT(CASE WHEN evidence IS NULL AND expires_at_ms IS NULL THEN 1 END) AS queued, "
                    "COUNT(CASE WHEN evidence IS NULL AND expires_at_ms > ? THEN 1 END) AS leased, "
                    "COUNT(CASE WHEN evidence IS NULL AND expires_at_ms <= ? THEN 1 END) AS expired "
                    "FROM cases LEFT JOIN worker_leases USING (position)",
                    (now, now),
                ).fetchone()
            )
            image_count = self._image_count()
        return {
            "suite_id": snapshot.suite.id,
            "workload_id": snapshot.workload_id,
            "runtime": snapshot.runtime,
            "images": image_count,
            "pending": counts["queued"] + counts["leased"] + counts["expired"],
            **counts,
        }

    def _verified_trace(self, snapshot):
        self._check_queue(snapshot.suite)
        self._image_count()
        images = _Images()
        for digest, body in self.connection.execute("SELECT digest, content FROM images"):
            images.add(digest, body)
        size = self.connection.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(evidence AS BLOB))), 0) FROM cases"
        ).fetchone()[0]
        if size > _MAX_ARCHIVE_BYTES:
            raise ValueError("BrowserGym store case evidence exceeds its byte budget")
        cases, records = [], []
        for position, data, saved in self.connection.execute(
            "SELECT position, evidence, evidence_id FROM cases ORDER BY position"
        ):
            if data is None and saved is None:
                continue
            if data is None or snapshot.runtime_id is None:
                raise ValueError("BrowserGym store contains evidence without a bound runtime")
            evidence = load_json(data)
            if saved != _evidence_id(snapshot.runtime_id, position, evidence):
                raise ValueError(
                    f"BrowserGym store case evidence checksum failed at position {position}"
                )
            cases.append(snapshot.suite.cases[position])
            records.append(evidence)
        if not cases:
            if images.pngs:
                raise ValueError("BrowserGym store has images without completed cases")
            return None
        completed = replace(snapshot.suite, cases=tuple(cases))
        report = _identity(snapshot.dataset, snapshot.plan, completed, snapshot.runtime, records)
        return _verify_trace(snapshot.dataset, snapshot.plan, completed, report, images)

    def verify(self):
        """Validate the stored workload, PNG inventory, and recorded outcomes."""
        with self._transaction():
            if [row[0] for row in self.connection.execute("PRAGMA quick_check")] != ["ok"]:
                raise ValueError("BrowserGym store SQLite integrity check failed")
            snapshot = self._load_snapshot()
            trace = self._verified_trace(snapshot)
        return {
            "suite_id": snapshot.suite.id,
            "workload_id": snapshot.workload_id,
            "cases": len(snapshot.suite.cases),
            "completed": len(trace.suite.cases) if trace is not None else 0,
            "images": len(trace._images) if trace is not None else 0,
        }

    def export(self) -> BrowserGymTrace:
        """Reconstruct the canonical portable trace once every case is recorded."""
        with self._transaction():
            snapshot = self._load_snapshot()
            trace = self._verified_trace(snapshot)
            if trace is None or trace.suite.id != snapshot.suite.id:
                raise ValueError("BrowserGym store still has pending cases")
        return trace
