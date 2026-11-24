"""Resumable queues and immutable archives for sealed BrowserGym Core suites."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic_ns

from .benchmark import BenchmarkDataset
from .browser import _MAX_FILE_BYTES, _MAX_FILES, _MAX_TOTAL_BYTES, BrowserPlan
from .browser_report import _validated_plan
from .browser_store import _validate_shard
from .browser_worker import _monitor_leases, _validate_worker_timeout, _WorkerStopped
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    _MAX_IMAGE_BYTES,
    _MAX_IMAGE_TOTAL,
    BrowserGymTrace,
    _case_evidence,
    _identity,
    _Images,
    _select_evidence,
    _validated_evidence,
    _verify_packages,
    _verify_trace,
)
from .browsergym_coordinator import (
    DEFAULT_BROWSERGYM_PARALLEL_DEADLINE_SECONDS,
    MAX_BROWSERGYM_WORKERS,
    _LocalWorkers,
    _run_deadline,
)
from .browsergym_execution import (
    _TIMING_SCHEMA,
    _execution_report,
    _read_timings,
    _save_timing,
)
from .browsergym_merge import _require_suite_subset
from .browsergym_runtime import (
    BROWSERGYM_CASE_FAILURES,
    _BrowserGymCaseError,
    _check_dependencies,
    _open_browsergym,
)
from .browsergym_suite import BrowserGymSuite
from .browsergym_worker import (
    BROWSERGYM_STOP_ERRORS,
    BROWSERGYM_WORKER_FAILURES,
    _BrowserGymWorker,
    _job_id,
)
from .browsergym_workload import BrowserGymWorkload, _definition
from .case_controls import _ACTIVE_CONTROL, _CONTROL_SCHEMA, _CaseControls
from .model import _fields, _label, fingerprint, json_text, load_json
from .store import (
    _LEASE_SCHEMA,
    _checkpoint_store,
    _LeasedStore,
    _now_ms,
    _verify_store_checkpoint,
)

_APPLICATION_ID = 0x414C4731  # ALG1
_CONTROL_VERSION = 3
_TIMING_VERSION = 4
_SCHEMA_VERSION = _TIMING_VERSION
_FORMATS = {(_APPLICATION_ID, version) for version in range(1, _SCHEMA_VERSION + 1)}
DEFAULT_BROWSERGYM_LEASE_SECONDS = 90
DEFAULT_BROWSERGYM_ATTEMPTS = 3
BROWSERGYM_RETRY_ORDERS = ("suite", "fewest-failures")
_MAX_ATTEMPTS = 32
_FAILURE_KINDS = BROWSERGYM_WORKER_FAILURES | set(BROWSERGYM_CASE_FAILURES)
_FAILURE_SCHEMA = """CREATE TABLE case_failures (
    position INTEGER NOT NULL REFERENCES cases(position),
    attempt INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 32),
    kind TEXT NOT NULL,
    failure_id TEXT NOT NULL,
    PRIMARY KEY (position, attempt)
) WITHOUT ROWID"""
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
    _FAILURE_SCHEMA,
    _CONTROL_SCHEMA,
    _TIMING_SCHEMA,
    _LEASE_SCHEMA,
)
_FAILURE_COUNT = (
    "(SELECT COUNT(*) FROM case_failures WHERE case_failures.position = cases.position)"
)
_READY = (
    "FROM cases LEFT JOIN worker_leases USING (position) WHERE evidence IS NULL "
    "AND (expires_at_ms IS NULL OR expires_at_ms <= ?) AND cases.position > ? "
    "AND {failure_count} < ? AND {active_control} "
    "AND cases.position % ? = ? "
)


def _runtime_id(workload_id, chromium):
    return fingerprint({"workload_id": workload_id, "chromium": chromium})


def _evidence_id(runtime_id, position, evidence):
    return fingerprint({"runtime_id": runtime_id, "position": position, "evidence": evidence})


def _failure_id(runtime_id, position, attempt, kind):
    return fingerprint(
        {"runtime_id": runtime_id, "position": position, "attempt": attempt, "kind": kind}
    )


def _attempt_limit(limit, retry_failed, max_attempts, retry_order):
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("BrowserGym worker limit must be a nonnegative integer")
    if type(retry_failed) is not bool:
        raise ValueError("BrowserGym retry selection must be boolean")
    if type(retry_order) is not str or retry_order not in BROWSERGYM_RETRY_ORDERS:
        raise ValueError("BrowserGym retry order must be 'suite' or 'fewest-failures'")
    if type(max_attempts) is not int or not 1 <= max_attempts <= _MAX_ATTEMPTS:
        raise ValueError(f"BrowserGym attempt limit must be an integer from 1 to {_MAX_ATTEMPTS}")
    return max_attempts if retry_failed else 1


def _preview_job(workload_id, position, case, *, prior_failures=0, reclaims_expired_lease=False):
    return {
        "job_id": _job_id(workload_id, position, case.case_id),
        "case_id": case.case_id,
        "task_id": case.task_id,
        "seed": case.seed,
        "prior_failures": prior_failures,
        "reclaims_expired_lease": reclaims_expired_lease,
    }


@contextmanager
def _reuse_inline_browsergym(plan):
    plan_id = plan.id
    active = None
    disconnected = False
    with ExitStack() as browser:

        @contextmanager
        def session(pinned):
            nonlocal active, disconnected
            if pinned.id != plan_id:
                raise ValueError("Shared BrowserGym session requires the original fixture plan")
            if disconnected:
                browser.close()
                active = None
                disconnected = False
            if active is None:
                active = browser.enter_context(_open_browsergym(plan))
            version, execute = active

            def execute_case(case, add_image):
                nonlocal disconnected
                try:
                    return execute(case, add_image)
                except _BrowserGymCaseError as error:
                    disconnected = error.kind == "disconnected"
                    raise

            yield version, execute_case

        yield session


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
    lease_seconds: int


class BrowserGymRunStore(_LeasedStore):
    """A durable local queue for a bound BrowserGym Core suite."""

    def __init__(self, path: Path, *, readonly=False, create=False):
        self._path = Path(path).resolve()
        super().__init__(self._path, readonly=readonly, create=create)

    def initialize(
        self, dataset: BenchmarkDataset, plan: BrowserPlan, suite: BrowserGymSuite
    ) -> bool:
        """Seal the benchmark inputs, fixture bytes, and package versions in one transaction."""
        dataset = BenchmarkDataset.from_dict(dataset.to_dict())
        plan = _validated_plan(dataset, plan)
        suite = BrowserGymSuite.from_dict(suite.to_dict())
        suite.require_plan(plan)
        packages = _check_dependencies()
        with self._transaction(write=True):
            return self._initialize_workload(dataset, plan, suite, packages)

    def _initialize_workload(self, dataset, plan, suite, packages):
        definition = _definition(dataset, plan, suite, packages)
        workload_id = fingerprint(definition)
        payload = json_text(definition)
        if len(payload.encode("utf-8")) > _MAX_ARCHIVE_BYTES:
            raise ValueError("BrowserGym store workload exceeds its byte budget")
        identity = self._format()
        if identity in _FORMATS:
            if self._load_snapshot().workload_id != workload_id:
                raise ValueError("BrowserGym store already contains a different workload")
            self._upgrade()
            return False
        if (
            identity != (0, 0)
            or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is not None
        ):
            raise ValueError("The file is not an empty or supported WebAgentBench BrowserGym store")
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

    def initialize_from_trace(self, suite: BrowserGymSuite, trace: BrowserGymTrace) -> dict:
        """Restore a sealed queue from the full suite and portable trace fixture bytes."""
        if not isinstance(suite, BrowserGymSuite) or not isinstance(trace, BrowserGymTrace):
            raise ValueError("BrowserGym queue recovery requires a suite and a portable trace")
        suite = BrowserGymSuite.from_dict(suite.to_dict())
        verified = _validated_evidence(trace)
        suite.require_plan(verified.plan)
        report = verified.to_dict()
        with self._transaction(write=True):
            created = self._initialize_workload(
                verified.dataset, verified.plan, suite, report["runtime"]["packages"]
            )
            return {"created": created, **self._import_verified(verified, report)}

    def workload(self) -> BrowserGymWorkload:
        """Read the portably sealed inputs for dispatching this queue elsewhere."""
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
        return BrowserGymWorkload.from_inputs(
            snapshot.dataset, snapshot.plan, snapshot.suite, snapshot.packages
        )

    def initialize_from_workload(self, workload: BrowserGymWorkload) -> bool:
        """Create an empty execution queue from a verified offline workload package."""
        if not isinstance(workload, BrowserGymWorkload):
            raise ValueError("BrowserGym workload setup requires a portable workload")
        sealed = workload.from_inputs(
            workload.dataset, workload.plan, workload.suite, workload.packages
        )
        with self._transaction(write=True):
            return self._initialize_workload(
                sealed.dataset, sealed.plan, sealed.suite, sealed.packages
            )

    def _upgrade(self):
        version = self._format()[1]
        if version == 1:
            self.connection.execute(_FAILURE_SCHEMA)
        if version < _CONTROL_VERSION:
            self.connection.execute(_CONTROL_SCHEMA)
        if version < _TIMING_VERSION:
            self.connection.execute(_TIMING_SCHEMA)
        if version < _SCHEMA_VERSION:
            self.connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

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
        if self._format() not in _FORMATS:
            raise ValueError("File is not a WebAgentBench BrowserGym store")
        row = self.connection.execute(
            "SELECT CASE WHEN LENGTH(CAST(definition AS BLOB)) <= ? THEN definition END AS definition, "
            "workload_id, chromium, runtime_id FROM workload WHERE id = 1",
            (_MAX_ARCHIVE_BYTES,),
        ).fetchone()
        if row is None or row["definition"] is None:
            raise ValueError("BrowserGym store has no bounded workload definition")
        token = self._snapshot_token()
        cached = self.__dict__.get("_snapshot_cache")
        if token is not None and cached is not None and cached[0] == token:
            return cached[1]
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
        snapshot = _Snapshot(
            dataset, plan, suite, packages, workload_id, chromium, runtime_id
        )
        if token is not None:
            self.__dict__["_snapshot_cache"] = (token, snapshot)
        return snapshot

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

    def _failures(self, snapshot):
        latest = {}
        if self._format() == (_APPLICATION_ID, 1):
            return latest
        token = self._snapshot_token()
        cached = self.__dict__.get("_failures_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
        ):
            return dict(cached[2])
        for position, attempt, kind, checksum in self.connection.execute(
            "SELECT position, attempt, kind, failure_id FROM case_failures ORDER BY position, attempt"
        ):
            if (
                snapshot.runtime_id is None
                or type(position) is not int
                or not 0 <= position < len(snapshot.suite.cases)
                or type(attempt) is not int
                or not 1 <= attempt <= _MAX_ATTEMPTS
                or kind not in _FAILURE_KINDS
                or attempt != latest.get(position, {}).get("attempt", 0) + 1
                or checksum != _failure_id(snapshot.runtime_id, position, attempt, kind)
            ):
                raise ValueError("BrowserGym store failure evidence disagrees with its workload")
            latest[position] = {
                "case_id": snapshot.suite.cases[position].case_id,
                "attempt": attempt,
                "kind": kind,
            }
        if token is not None:
            self.__dict__["_failures_cache"] = (token, snapshot, latest)
        return dict(latest)

    def _control_ledger(self, snapshot):
        return _CaseControls(
            self.connection,
            snapshot.workload_id,
            tuple(case.case_id for case in snapshot.suite.cases),
            identify=_job_id,
            outcome_column="evidence",
            label="BrowserGym",
        )

    def _controls(self, snapshot):
        token = self._snapshot_token()
        cached = self.__dict__.get("_controls_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
        ):
            return {position: dict(entry) for position, entry in cached[2].items()}
        controls = self._control_ledger(snapshot).read(
            enabled=self._format()[1] >= _CONTROL_VERSION
        )
        if token is not None:
            self.__dict__["_controls_cache"] = (token, snapshot, controls)
        return {position: dict(entry) for position, entry in controls.items()}

    def _control(self, job_id, transition):
        with self._transaction(write=True):
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            ledger = self._control_ledger(snapshot)
            controls = ledger.read(enabled=self._format()[1] >= _CONTROL_VERSION)
            return ledger.change(job_id, transition, controls, self._upgrade)

    def cancel(self, job_id: str) -> bool:
        """Cancel an unfinished job and revoke any worker's right to publish its result."""
        return self._control(job_id, "cancelled")

    def requeue(self, job_id: str) -> bool:
        """Return a cancelled job to the queue with its original fixture and seed."""
        return self._control(job_id, "requeued")

    def _image_count(self):
        count, size, largest = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(content)), 0), COALESCE(MAX(LENGTH(content)), 0) FROM images"
        ).fetchone()
        if count > 192 or size > _MAX_IMAGE_TOTAL or largest > _MAX_IMAGE_BYTES:
            raise ValueError("BrowserGym store images exceed the portable trace budget")
        return count

    def _bind_chromium(self, workload_id, chromium):
        with self._transaction(write=True):
            return self._record_runtime(workload_id, chromium)

    def _record_runtime(self, workload_id, chromium):
        runtime_id = _runtime_id(workload_id, chromium)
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
                f"BrowserGym store requires Chromium {row['chromium']} but received {chromium}"
            )
        return runtime_id

    def _ready_cases(
        self,
        now,
        *,
        after=-1,
        attempt_limit=1,
        skipped=(),
        shard=(0, 1),
        retry_order="suite",
        limit=-1,
        version=_SCHEMA_VERSION,
    ):
        exclusions = (
            f"AND cases.position NOT IN ({', '.join('?' for _ in skipped)}) " if skipped else ""
        )
        order = "position" if retry_order == "suite" else "prior_failures, position"
        index, count = shard
        failure_count = "0" if version == 1 else _FAILURE_COUNT
        active_control = "1" if version < _CONTROL_VERSION else _ACTIVE_CONTROL
        ready = _READY.format(failure_count=failure_count, active_control=active_control)
        return self.connection.execute(
            f"SELECT cases.position, case_id, expires_at_ms, {failure_count} AS prior_failures "
            + ready
            + exclusions
            + f"ORDER BY {order} LIMIT ?",
            (now, after, attempt_limit, count, index, *skipped, limit),
        )

    def _claim_next(self, suite, lease_seconds, **selection):
        with self._transaction(write=True):
            now = _now_ms()
            row = self._ready_cases(now, limit=1, **selection).fetchone()
            if row is None:
                return None
            position, case_id = row["position"], row["case_id"]
            if not 0 <= position < len(suite.cases) or suite.cases[position].case_id != case_id:
                raise ValueError("BrowserGym store claim differs from the bound case")
            token = self._lease_position(position, now + lease_seconds * 1000)
        return _Claim(position, case_id, token, lease_seconds)

    def _record_failure(self, claim, runtime_id, kind, *, elapsed_us=None):
        if kind not in _FAILURE_KINDS:
            raise ValueError("Invalid BrowserGym execution failure kind")
        with self._transaction(write=True):
            if not self._delete_claim(claim.position, claim.token):
                return False
            attempt = self._next_attempt(claim.position)
            event_id = _failure_id(runtime_id, claim.position, attempt, kind)
            changed = self.connection.execute(
                "INSERT INTO case_failures SELECT ?, ?, ?, ? FROM workload WHERE runtime_id = ?",
                (
                    claim.position,
                    attempt,
                    kind,
                    event_id,
                    runtime_id,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("BrowserGym store runtime changed during the claim")
            if elapsed_us is not None:
                _save_timing(self.connection, claim.position, attempt, event_id, elapsed_us)
        return True

    def _next_attempt(self, position):
        return self.connection.execute(
            "SELECT COUNT(*) + 1 FROM case_failures WHERE position = ?", (position,)
        ).fetchone()[0]

    def _commit(self, claim, runtime_id, evidence, images, *, elapsed_us=None):
        with self._transaction(write=True):
            if not self._delete_claim(claim.position, claim.token):
                return False
            event_id = self._store_evidence(claim.position, claim.case_id, runtime_id, evidence)
            self._store_images(images.pngs.items())
            if elapsed_us is not None:
                _save_timing(
                    self.connection,
                    claim.position,
                    self._next_attempt(claim.position),
                    event_id,
                    elapsed_us,
                )
        return True

    def _store_evidence(self, position, case_id, runtime_id, evidence):
        event_id = _evidence_id(runtime_id, position, evidence)
        changed = self.connection.execute(
            "UPDATE cases SET evidence = ?, evidence_id = ? "
            "WHERE position = ? AND case_id = ? AND evidence IS NULL "
            "AND ? = (SELECT runtime_id FROM workload WHERE id = 1)",
            (
                json_text(evidence),
                event_id,
                position,
                case_id,
                runtime_id,
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("BrowserGym store case or runtime changed before publishing evidence")
        return event_id

    def _store_images(self, images):
        for digest, data in images:
            prior = self.connection.execute(
                "SELECT content FROM images WHERE digest = ?", (digest,)
            ).fetchone()
            if prior is None:
                self.connection.execute("INSERT INTO images VALUES (?, ?)", (digest, data))
            elif prior["content"] != data:
                raise ValueError("BrowserGym store image differs from its recorded checksum")
        self._image_count()

    def import_trace(self, trace: BrowserGymTrace) -> dict:
        """Retain verified trace cases and return the remaining jobs to normal scheduling."""
        if not isinstance(trace, BrowserGymTrace):
            raise ValueError("BrowserGym trace import requires a portable trace")
        incoming = _validated_evidence(trace)
        report = incoming.to_dict()
        with self._transaction(write=True):
            return self._import_verified(incoming, report)

    def _import_verified(self, incoming, report):
        runtime = report["runtime"]
        counts = {
            "source_trace_id": report["trace_id"],
            "imported": 0,
            "already_recorded": 0,
            "revoked_leases": 0,
        }
        snapshot = self._load_snapshot()
        self._check_queue(snapshot.suite)
        self._failures(snapshot)
        controls = self._controls(snapshot)
        _require_suite_subset(snapshot.suite, incoming)
        if incoming.dataset.id != snapshot.dataset.id or runtime["packages"] != snapshot.packages:
            raise ValueError(
                "BrowserGym trace import requires the sealed dataset and package versions"
            )
        version = runtime["chromium"]
        runtime_id = self._record_runtime(snapshot.workload_id, version)
        jobs = {
            row["case_id"]: row
            for row in self.connection.execute(
                "SELECT position, case_id, evidence, evidence_id FROM cases"
            )
        }
        for evidence in report["cases"]:
            case_id = evidence["id"]
            job = jobs[case_id]
            position = job["position"]
            if job["evidence"] is not None:
                if (
                    json_text(evidence) != job["evidence"]
                    or _evidence_id(runtime_id, position, evidence) != job["evidence_id"]
                ):
                    raise ValueError(f"BrowserGym imported evidence conflicts for case {case_id!r}")
                counts["already_recorded"] += 1
                continue
            if controls.get(position, {}).get("transition") == "cancelled":
                raise ValueError(f"BrowserGym cannot import a cancelled case {case_id!r}")
            counts["revoked_leases"] += self.connection.execute(
                "DELETE FROM worker_leases WHERE position = ?", (position,)
            ).rowcount
            self._store_evidence(position, case_id, runtime_id, evidence)
            counts["imported"] += 1
        self._store_images(incoming._images)
        self._verified_trace(replace(snapshot, chromium=version, runtime_id=runtime_id))
        return counts

    @contextmanager
    def _session(self, snapshot, worker_timeout, stop=None, *, inline_session=None):
        if worker_timeout is not None:
            with (
                _monitor_leases(self._path, stop) as watch,
                _BrowserGymWorker(
                    self._path, snapshot.workload_id, worker_timeout, watch
                ) as worker,
            ):

                def execute_case(claim, add_image):
                    with watch.claim(
                        claim.position, claim.token, lease_seconds=claim.lease_seconds
                    ):
                        return worker.execute(claim.position, claim.case_id, add_image)

                yield worker.version, execute_case
            return
        opener = _open_browsergym if inline_session is None else inline_session
        with opener(snapshot.plan) as (version, execute):

            def execute_case(claim, add_image):
                return execute(snapshot.suite.cases[claim.position], add_image)

            yield version, execute_case

    def _execute_claim(self, snapshot, claim, execute):
        case = snapshot.suite.cases[claim.position]
        images = _Images()
        started = monotonic_ns()
        try:
            observation = execute(claim, images.add)
        except _BrowserGymCaseError as error:
            recorded = self._record_failure(
                claim,
                snapshot.runtime_id,
                error.kind,
                elapsed_us=(monotonic_ns() - started) // 1000,
            )
            return ("failed" if recorded else "discarded"), error.kind in BROWSERGYM_STOP_ERRORS
        elapsed_us = (monotonic_ns() - started) // 1000
        evidence = _case_evidence(case, observation)
        one = replace(snapshot.suite, cases=(case,))
        report = _identity(snapshot.dataset, snapshot.plan, one, snapshot.runtime, [evidence])
        _verify_trace(snapshot.dataset, snapshot.plan, one, report, images)
        completed = self._commit(
            claim, snapshot.runtime_id, evidence, images, elapsed_us=elapsed_us
        )
        return ("completed" if completed else "discarded"), False

    def run(
        self,
        *,
        limit=None,
        lease_seconds=DEFAULT_BROWSERGYM_LEASE_SECONDS,
        retry_failed=False,
        max_attempts=DEFAULT_BROWSERGYM_ATTEMPTS,
        retry_order="suite",
        worker_timeout=None,
        run_timeout=None,
        workers=1,
        shard=(0, 1),
        _expected_chromium=None,
        _deadline=None,
        _inline_session=None,
    ):
        """Run available cases with a shared claim limit and bounded local browser workers."""
        attempt_limit = _attempt_limit(limit, retry_failed, max_attempts, retry_order)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("BrowserGym lease duration must be an integer from 1 to 86400 seconds")
        if type(workers) is not int or not 1 <= workers <= MAX_BROWSERGYM_WORKERS:
            raise ValueError(
                f"BrowserGym workers must be an integer from 1 to {MAX_BROWSERGYM_WORKERS}"
            )
        shard = _validate_shard(shard)
        deadline = _run_deadline(run_timeout) if _deadline is None else _deadline
        if worker_timeout is None:
            worker_timeout = run_timeout
            if worker_timeout is None and workers > 1:
                worker_timeout = DEFAULT_BROWSERGYM_PARALLEL_DEADLINE_SECONDS
        _validate_worker_timeout(worker_timeout)
        options = {
            "lease_seconds": lease_seconds,
            "worker_timeout": worker_timeout,
            "attempt_limit": attempt_limit,
            "retry_order": retry_order,
            "shard": shard,
            "expected_chromium": _expected_chromium,
            "inline_session": _inline_session,
        }
        if workers == 1 or limit in (0, 1):
            receipt = self._run_available(limit=limit, stop=deadline, **options)
        else:
            group = _LocalWorkers(workers, limit, stop=deadline)

            def worker():
                with BrowserGymRunStore(self._path) as lane:
                    return lane._run_available(limit=None, group=group, stop=group.stop, **options)

            receipt = group.run(worker)
        if deadline is not None:
            receipt["run_deadline_reached"] = deadline.reached
        return receipt

    def _run_available(
        self,
        *,
        limit,
        lease_seconds,
        worker_timeout,
        attempt_limit,
        retry_order,
        shard,
        group=None,
        stop=None,
        expected_chromium=None,
        inline_session=None,
    ):
        counts = {"claimed": 0, "completed": 0, "discarded": 0}
        with self._transaction(write=True):
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            self._failures(snapshot)
            self._controls(snapshot)
            if limit == 0 or (stop is not None and stop.is_set()):
                return counts
            self._upgrade()
            if (
                self._ready_cases(
                    _now_ms(), attempt_limit=attempt_limit, shard=shard, limit=1
                ).fetchone()
                is None
            ):
                return counts
        packages = _check_dependencies()
        if packages != snapshot.packages:
            raise ValueError("BrowserGym worker package versions differ from the sealed workload")
        try:
            with self._session(snapshot, worker_timeout, stop, inline_session=inline_session) as (
                version,
                execute,
            ):
                if expected_chromium is not None and version != expected_chromium:
                    raise ValueError(
                        f"BrowserGym protocol requires Chromium {expected_chromium} but received {version}"
                    )
                runtime_id = self._bind_chromium(snapshot.workload_id, version)
                snapshot = replace(snapshot, chromium=version, runtime_id=runtime_id)
                selection = {
                    "after": -1,
                    "attempt_limit": attempt_limit,
                    "retry_order": retry_order,
                    "shard": shard,
                }
                skipped = []
                while limit is None or counts["claimed"] < limit:
                    if stop is not None and stop.is_set():
                        break
                    if group is None:
                        claim = self._claim_next(
                            snapshot.suite,
                            lease_seconds,
                            skipped=skipped,
                            **selection,
                        )
                    else:
                        claim = group.claim(
                            self._claim_next,
                            snapshot.suite,
                            lease_seconds,
                            **selection,
                        )
                    if claim is None:
                        break
                    if retry_order == "suite":
                        selection["after"] = claim.position
                    elif group is None:
                        skipped.append(claim.position)
                    counts["claimed"] += 1
                    try:
                        state, stopped = self._execute_claim(snapshot, claim, execute)
                    except BaseException:
                        self._release_claim(claim.position, claim.token)
                        raise
                    counts[state] = counts.get(state, 0) + 1
                    if stopped:
                        break
        except _WorkerStopped:
            counts["discarded"] = counts["claimed"] - counts["completed"] - counts.get("failed", 0)
        return counts

    def preview(
        self,
        *,
        limit=None,
        retry_failed=False,
        max_attempts=DEFAULT_BROWSERGYM_ATTEMPTS,
        retry_order="suite",
        shard=(0, 1),
    ):
        """Read the eligible jobs in scheduler order without reserving them."""
        attempt_limit = _attempt_limit(limit, retry_failed, max_attempts, retry_order)
        index, count = _validate_shard(shard)
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            self._failures(snapshot)
            self._controls(snapshot)
            eligible = self._ready_cases(
                _now_ms(),
                attempt_limit=attempt_limit,
                shard=shard,
                retry_order=retry_order,
                version=self._format()[1],
            ).fetchall()
        selected = []
        for row in eligible[:limit]:
            position = row["position"]
            case = snapshot.suite.cases[position]
            selected.append(
                _preview_job(
                    snapshot.workload_id,
                    position,
                    case,
                    prior_failures=row["prior_failures"],
                    reclaims_expired_lease=row["expires_at_ms"] is not None,
                )
            )
        return {
            "workload_id": snapshot.workload_id,
            "shard": {"index": index, "count": count},
            "eligible": len(eligible),
            "selected": selected,
            "retry_order": retry_order,
            "effective_attempt_limit": attempt_limit,
        }

    def status(self):
        """Read queue and lease state without requiring the BrowserGym runtime."""
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            failures = self._failures(snapshot)
            jobs = self._jobs(snapshot, failures, self._controls(snapshot))
            counts = dict.fromkeys(
                ("completed", "queued", "leased", "expired", "failed", "cancelled"), 0
            )
            for job in jobs:
                counts[job["state"]] += 1
            image_count = self._image_count()
        return {
            "suite_id": snapshot.suite.id,
            "workload_id": snapshot.workload_id,
            "runtime": snapshot.runtime,
            "images": image_count,
            "pending": len(snapshot.suite.cases) - counts["completed"],
            "total": len(snapshot.suite.cases),
            "last_failures": list(failures.values()),
            **counts,
        }

    def _jobs(self, snapshot, failures, controls):
        now = _now_ms()
        jobs = []
        for position, complete, expiry in self.connection.execute(
            "SELECT cases.position, evidence IS NOT NULL, expires_at_ms FROM cases "
            "LEFT JOIN worker_leases USING (position) ORDER BY cases.position"
        ):
            case = snapshot.suite.cases[position]
            control = controls.get(position)
            if complete:
                state = "completed"
            elif control and control["transition"] == "cancelled":
                state = "cancelled"
            elif expiry is not None:
                state = "leased" if expiry > now else "expired"
            else:
                state = "failed" if position in failures else "queued"
            jobs.append(
                {
                    "job_id": _job_id(snapshot.workload_id, position, case.case_id),
                    "case_id": case.case_id,
                    "task_id": case.task_id,
                    "seed": case.seed,
                    "state": state,
                    "last_control": control,
                }
            )
        return jobs

    def jobs(self):
        """List sealed job IDs, seed assignments, and current execution state."""
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            jobs = self._jobs(snapshot, self._failures(snapshot), self._controls(snapshot))
        return {"workload_id": snapshot.workload_id, "jobs": jobs}

    def partitions(self, count):
        """Describe the nonempty positional shards of the sealed job schedule."""
        _, count = _validate_shard((0, count))
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
        partitions = [[] for _ in range(min(count, len(snapshot.suite.cases)))]
        for position, case in enumerate(snapshot.suite.cases):
            partitions[position % count].append(
                {
                    "job_id": _job_id(snapshot.workload_id, position, case.case_id),
                    "case_id": case.case_id,
                    "task_id": case.task_id,
                    "seed": case.seed,
                }
            )
        return {
            "workload_id": snapshot.workload_id,
            "suite_id": snapshot.suite.id,
            "partition_count": count,
            "partitions": [{"index": index, "jobs": jobs} for index, jobs in enumerate(partitions)],
        }

    def _verified_trace(self, snapshot):
        token = self._snapshot_token()
        cached = self.__dict__.get("_trace_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
        ):
            return cached[2]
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
            trace = None
        else:
            completed = replace(snapshot.suite, cases=tuple(cases))
            report = _identity(
                snapshot.dataset, snapshot.plan, completed, snapshot.runtime, records
            )
            trace = _verify_trace(
                snapshot.dataset, snapshot.plan, completed, report, images
            )
        if token is not None:
            self.__dict__["_trace_cache"] = (token, snapshot, trace)
        return trace

    def verify(self):
        """Validate the stored workload, PNG inventory, and recorded outcomes."""
        with self._transaction():
            if self._quick_check() != ["ok"]:
                raise ValueError("BrowserGym store SQLite integrity check failed")
            snapshot = self._load_snapshot()
            token = self._snapshot_token()
            cached = self.__dict__.get("_verify_cache")
            if (
                token is not None
                and cached is not None
                and cached[0] == token
                and cached[1] is snapshot
            ):
                return dict(cached[2])
            failures = self._failures(snapshot)
            controls = self._controls(snapshot)
            trace = self._verified_trace(snapshot)
            timings = self._timings()
            report = {
                "suite_id": snapshot.suite.id,
                "workload_id": snapshot.workload_id,
                "cases": len(snapshot.suite.cases),
                "completed": len(trace.suite.cases) if trace is not None else 0,
                "images": len(trace._images) if trace is not None else 0,
                "failure_records": sum(entry["attempt"] for entry in failures.values()),
                "control_events": sum(entry["sequence"] for entry in controls.values()),
                "timing_records": len(timings),
            }
            if token is not None:
                self.__dict__["_verify_cache"] = (token, snapshot, report)
        return dict(report)

    def _timings(self):
        if self._format()[1] < _TIMING_VERSION:
            return []
        token = self._snapshot_token()
        cached = self.__dict__.get("_timings_cache")
        if token is not None and cached is not None and cached[0] == token:
            return [dict(row) for row in cached[1]]
        timings = _read_timings(self.connection)
        if token is not None:
            self.__dict__["_timings_cache"] = (token, tuple(timings))
        return timings

    def checkpoint(self, path: Path) -> dict:
        """Create a verified BrowserGym queue copy that can resume local work immediately.

        Args:
            path: Unused destination SQLite path in a local directory.

        Returns:
            The verified queue inventory, file checksum, and removed lease count.
        """
        return _checkpoint_store(BrowserGymRunStore, self._path, path)

    def verify_checkpoint(self, receipt: dict) -> dict:
        """Verify the detached database and its recorded SHA-256 and inventory."""
        return _verify_store_checkpoint(self, self._path, receipt)

    def execution_report(self, *, shard=(0, 1), details=False, include_cases=False) -> dict:
        """Summarize verified attempt durations and timing coverage for a sealed workload.

        Args:
            shard: Zero-based shard index and count in the sealed case order.
            details: Include records for measured attempts.
            include_cases: Include outcomes and timing coverage for every selected case.

        Returns:
            A content-addressed report of the recorded execution.

        Raises:
            ValueError: The report options or stored evidence are invalid.
        """
        if type(details) is not bool:
            raise ValueError("BrowserGym execution report details selection must be boolean")
        if type(include_cases) is not bool:
            raise ValueError("BrowserGym execution report case selection must be boolean")
        shard = _validate_shard(shard)
        with self._transaction():
            snapshot = self._load_snapshot()
            failures = self._failures(snapshot)
            controls = self._controls(snapshot)
            trace = self._verified_trace(snapshot)
            timings = self._timings()
        return _execution_report(
            snapshot,
            shard,
            trace,
            failures,
            controls,
            timings,
            details=details,
            include_cases=include_cases,
        )

    def export(self, *, allow_partial=False, shard=(0, 1)) -> BrowserGymTrace:
        """Reconstruct the portable trace of recorded cases in a selected shard."""
        if type(allow_partial) is not bool:
            raise ValueError("BrowserGym partial export selection must be boolean")
        index, count = _validate_shard(shard)
        with self._transaction():
            snapshot = self._load_snapshot()
            planned = snapshot.suite.cases[index::count]
            if not planned:
                raise ValueError("BrowserGym shard contains no planned cases")
            self._failures(snapshot)
            self._controls(snapshot)
            trace = self._verified_trace(snapshot)
            if trace is None:
                raise ValueError(
                    "BrowserGym store still has pending cases and no completed evidence"
                )
            if shard != (0, 1):
                completed = {case.case_id for case in trace.suite.cases}
                selected = tuple(case for case in planned if case.case_id in completed)
                if not selected:
                    raise ValueError("BrowserGym shard has no completed evidence")
                if not allow_partial and len(selected) != len(planned):
                    raise ValueError("BrowserGym shard still has pending cases")
                return _select_evidence(trace, replace(snapshot.suite, cases=selected))
            if not allow_partial and trace.suite.id != snapshot.suite.id:
                raise ValueError("BrowserGym store still has pending cases")
        return trace
