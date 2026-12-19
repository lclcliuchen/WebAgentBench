"""Durable Chromium benchmark snapshots, worker claims, and verified exports."""

from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .benchmark import BenchmarkDataset, evaluate_predictions
from .browser import (
    _MAX_CASES,
    _MAX_FILE_BYTES,
    _MAX_FILES,
    _MAX_TOTAL_BYTES,
    DEFAULT_TIMEOUT_MS,
    BrowserOutcome,
    BrowserPlan,
    BrowserRun,
    _open_chromium,
    _validate_timeout,
    _verify_outcome,
)
from .browser_worker import (
    _BrowserWorker,
    _monitor_leases,
    _validate_worker_timeout,
    _WorkerStopped,
)
from .model import fingerprint, json_text, load_json
from .store import _LEASE_SCHEMA, _LeasedStore, _now_ms, _outcome_hash

_APPLICATION_ID = 0x414C4231  # ALB1
_STORE_VERSION = 1
DEFAULT_LEASE_SECONDS = 90
_OUTCOMES_CACHE = {}
_OUTCOMES_CACHE_LIMIT = 32
_METADATA_SCHEMA = """
CREATE TABLE benchmark (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    dataset TEXT NOT NULL,
    plan TEXT NOT NULL,
    timeout_ms INTEGER NOT NULL CHECK (timeout_ms BETWEEN 1 AND 60000),
    configuration_id TEXT NOT NULL,
    browser_version TEXT,
    browser_id TEXT,
    CHECK ((browser_version IS NULL) = (browser_id IS NULL))
)
"""
_FIXTURE_SCHEMA = """
CREATE TABLE fixtures (
    path TEXT PRIMARY KEY,
    content BLOB NOT NULL CHECK (typeof(content) = 'blob')
) WITHOUT ROWID
"""
_TASK_SCHEMA = """
CREATE TABLE tasks (
    position INTEGER PRIMARY KEY CHECK (position >= 0),
    case_id TEXT NOT NULL UNIQUE,
    job_id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    outcome TEXT,
    outcome_hash TEXT,
    CHECK (
        (state = 'pending' AND outcome IS NULL AND outcome_hash IS NULL)
        OR (state IN ('completed', 'failed') AND outcome IS NOT NULL AND outcome_hash IS NOT NULL)
    )
)
"""
_READY = (
    "FROM tasks LEFT JOIN worker_leases USING (position) WHERE state = 'pending' "
    "AND (expires_at_ms IS NULL OR expires_at_ms <= ?) AND tasks.position % ? = ? "
)


def _configuration_id(dataset, plan, timeout_ms):
    return fingerprint(
        {
            "dataset_id": dataset.id,
            "plan_id": plan.id,
            "timeout_ms": timeout_ms,
        }
    )


@lru_cache(maxsize=4096)
def _job_id(configuration_id, position, case_id):
    return fingerprint(
        {
            "configuration_id": configuration_id,
            "position": position,
            "case_id": case_id,
        }
    )


def _browser_id(configuration_id, version):
    return fingerprint(
        {
            "configuration_id": configuration_id,
            "engine": "chromium",
            "version": version,
        }
    )


@lru_cache(maxsize=4096)
def _job_browser_hash(job_id, browser_id):
    return fingerprint([job_id, browser_id])


def _saved_hash(job_id, browser_id, state, attempts, outcome, *, outcome_text=None):
    return _outcome_hash(
        _job_browser_hash(job_id, browser_id),
        state,
        attempts,
        outcome,
        outcome_text=outcome_text,
    )


@lru_cache(maxsize=8)
def _stored_dataset(text):
    return BenchmarkDataset.from_dict(load_json(text))


@lru_cache(maxsize=8)
def _stored_plan(text, fixtures):
    contents = dict(fixtures)

    def read_fixture(path):
        if path not in contents:
            raise ValueError(f"Browser store is missing fixture {path!r}")
        return contents[path]

    return BrowserPlan._from_manifest(load_json(text), read_fixture)


def _validate_shard(shard):
    if not isinstance(shard, tuple) or len(shard) != 2:
        raise ValueError("Shard must be an (index, count) tuple")
    index, count = shard
    if type(index) is not int or type(count) is not int or not 0 <= index < count <= _MAX_CASES:
        raise ValueError(f"Shard requires 0 <= index < count <= {_MAX_CASES}")
    return index, count


@dataclass(frozen=True)
class _Snapshot:
    dataset: BenchmarkDataset
    plan: BrowserPlan
    timeout_ms: int
    configuration_id: str
    browser_version: str | None
    browser_id: str | None


@dataclass(frozen=True)
class _Claim:
    position: int
    job_id: str
    token: str
    attempts: int
    lease_seconds: int


class BrowserRunStore(_LeasedStore):
    """A local SQLite queue whose workers share one verified browser run."""

    def __init__(self, path: Path, *, readonly=False, create=False):
        self._path = Path(path).resolve()
        super().__init__(self._path, readonly=readonly, create=create)

    def initialize(
        self,
        dataset: BenchmarkDataset,
        plan: BrowserPlan,
        *,
        timeout_ms=DEFAULT_TIMEOUT_MS,
    ) -> bool:
        """Save the dataset, fixture snapshot, and all task identities atomically."""
        plan.require_dataset(dataset)
        _validate_timeout(timeout_ms)
        configuration_id = _configuration_id(dataset, plan, timeout_ms)
        with self._transaction(write=True):
            identity = self._format()
            if identity == (_APPLICATION_ID, _STORE_VERSION):
                if self._load_snapshot().configuration_id != configuration_id:
                    raise ValueError(
                        "Browser store already has a different plan, dataset, or timeout"
                    )
                return False
            if (
                identity != (0, 0)
                or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                is not None
            ):
                raise ValueError("The file is not an empty or supported WebAgentBench browser store")
            for schema in (
                _METADATA_SCHEMA,
                _FIXTURE_SCHEMA,
                _TASK_SCHEMA,
                _LEASE_SCHEMA,
            ):
                self.connection.execute(schema)
            self.connection.execute("CREATE INDEX browser_task_state ON tasks (state, position)")
            self.connection.execute(
                "INSERT INTO benchmark VALUES (1, ?, ?, ?, ?, NULL, NULL)",
                (
                    json_text(dataset.to_dict()),
                    json_text(plan.to_dict()),
                    timeout_ms,
                    configuration_id,
                ),
            )
            self.connection.executemany(
                "INSERT INTO fixtures VALUES (?, ?)",
                ((fixture.path, fixture.body) for fixture in plan.fixtures),
            )
            self.connection.executemany(
                "INSERT INTO tasks (position, case_id, job_id) VALUES (?, ?, ?)",
                (
                    (
                        position,
                        task.case_id,
                        _job_id(configuration_id, position, task.case_id),
                    )
                    for position, task in enumerate(plan.tasks)
                ),
            )
            self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version = {_STORE_VERSION}")
            return True

    def _load_snapshot(self):
        if self._format() != (_APPLICATION_ID, _STORE_VERSION):
            raise ValueError("File is not a WebAgentBench browser store")
        row = self.connection.execute("SELECT * FROM benchmark WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("Browser store has no run definition")
        token = self._snapshot_token()
        cached = self.__dict__.get("_snapshot_cache")
        if token is not None and cached is not None and cached[0] == token:
            return cached[1]
        sizes = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(content)), 0), COALESCE(MAX(LENGTH(content)), 0) FROM fixtures"
        ).fetchone()
        if (
            not 1 <= sizes[0] <= _MAX_FILES
            or sizes[1] > _MAX_TOTAL_BYTES
            or sizes[2] > _MAX_FILE_BYTES
        ):
            raise ValueError("Browser store fixture snapshot exceeds the supported limits")
        fixtures = dict(self.connection.execute("SELECT path, content FROM fixtures").fetchall())
        dataset = _stored_dataset(row["dataset"])
        plan = _stored_plan(row["plan"], tuple(sorted(fixtures.items())))
        if len(plan.fixtures) != len(fixtures):
            raise ValueError("Browser store contains fixtures outside its plan")
        plan.require_dataset(dataset)
        timeout_ms = row["timeout_ms"]
        _validate_timeout(timeout_ms)
        configuration_id = _configuration_id(dataset, plan, timeout_ms)
        if configuration_id != row["configuration_id"]:
            raise ValueError("Browser store configuration checksum failed")
        version, browser_id = row["browser_version"], row["browser_id"]
        if version is None:
            if browser_id is not None:
                raise ValueError("Browser store runtime checksum failed")
        elif not version or browser_id != _browser_id(configuration_id, version):
            raise ValueError("Browser store runtime checksum failed")
        snapshot = _Snapshot(
            dataset, plan, timeout_ms, configuration_id, version, browser_id
        )
        if token is not None:
            self.__dict__["_snapshot_cache"] = (token, snapshot)
        return snapshot

    def _bind_browser(self, configuration_id, version, *, retry_shard=None):
        browser_id = _browser_id(configuration_id, version)
        requeued = 0
        with self._transaction(write=True):
            saved = self.connection.execute(
                "SELECT configuration_id, browser_version, browser_id FROM benchmark WHERE id = 1"
            ).fetchone()
            if saved is None or saved["configuration_id"] != configuration_id:
                raise ValueError("Browser store definition changed")
            if saved["browser_version"] is None and saved["browser_id"] is None:
                self.connection.execute(
                    "UPDATE benchmark SET browser_version = ?, browser_id = ? WHERE id = 1",
                    (version, browser_id),
                )
            elif saved["browser_version"] != version or saved["browser_id"] != browser_id:
                raise ValueError(
                    f"Store requires Chromium {saved['browser_version']} but the worker uses {version}"
                )
            if retry_shard is not None:
                index, count = retry_shard
                requeued = self.connection.execute(
                    "UPDATE tasks SET state = 'pending', outcome = NULL, outcome_hash = NULL "
                    "WHERE state = 'failed' AND position % ? = ?",
                    (count, index),
                ).rowcount
        return browser_id, requeued

    @staticmethod
    def _validate_task_row(snapshot, position, case_id, job_id, attempts):
        if not 0 <= position < len(snapshot.plan.tasks):
            raise ValueError(f"Browser store has an unexpected task position {position}")
        task = snapshot.plan.tasks[position]
        if case_id != task.case_id or job_id != _job_id(
            snapshot.configuration_id, position, task.case_id
        ):
            raise ValueError(f"Browser task at position {position} does not match the plan")
        if type(attempts) is not int or attempts < 0:
            raise ValueError(f"Invalid browser task attempt count for {task.case_id!r}")
        return task

    def _claim_next(self, snapshot, index, count, lease_seconds):
        with self._transaction(write=True):
            now = _now_ms()
            cursor = self.connection.cursor()
            cursor.row_factory = None
            row = cursor.execute(
                "SELECT position, case_id, job_id, attempts "
                + _READY
                + "ORDER BY position LIMIT 1",
                (now, count, index),
            ).fetchone()
            if row is None:
                return None
            position, case_id, job_id, attempts = row
            self._validate_task_row(
                snapshot, position, case_id, job_id, attempts
            )
            token = self._lease_position(position, now + lease_seconds * 1000)
        return _Claim(position, job_id, token, attempts + 1, lease_seconds)

    def _commit_claim(self, claim, browser_id, state, outcome):
        with self._transaction(write=True):
            if not self._delete_claim(claim.position, claim.token):
                return False
            outcome_text = json_text(outcome)
            return (
                self.connection.execute(
                    "UPDATE tasks SET state = ?, attempts = ?, outcome = ?, outcome_hash = ? "
                    "WHERE position = ? AND job_id = ? AND state = 'pending' AND attempts = ? "
                    "AND ? = (SELECT browser_id FROM benchmark WHERE id = 1)",
                    (
                        state,
                        claim.attempts,
                        outcome_text,
                        _saved_hash(
                            claim.job_id,
                            browser_id,
                            state,
                            claim.attempts,
                            outcome,
                            outcome_text=outcome_text,
                        ),
                        claim.position,
                        claim.job_id,
                        claim.attempts - 1,
                        browser_id,
                    ),
                ).rowcount
                == 1
            )

    @contextmanager
    def _execution(self, snapshot, worker_timeout, stop):
        if worker_timeout is None:
            with _open_chromium(snapshot.plan) as (version, execute):
                yield version, lambda claim: execute(
                    snapshot.plan.tasks[claim.position], snapshot.timeout_ms
                )
            return

        documents = {
            fixture.path for fixture in snapshot.plan.fixtures if fixture.resource[1] == "document"
        }
        with (
            _monitor_leases(self._path, stop) as watch,
            _BrowserWorker(self._path, snapshot.configuration_id, worker_timeout, watch) as worker,
        ):

            def execute_isolated(claim):
                task = snapshot.plan.tasks[claim.position]
                try:
                    with watch.claim(
                        claim.position, claim.token, lease_seconds=claim.lease_seconds
                    ):
                        outcome = worker.execute(claim.position, claim.job_id)
                    _verify_outcome(task, outcome, documents)
                    return outcome
                except ValueError as error:
                    raise ValueError(f"Supervised case {task.case_id!r} failed. {error}") from error

            yield worker.version, execute_isolated

    def run(
        self,
        *,
        limit=None,
        shard=(0, 1),
        retry_failed=False,
        lease_seconds=DEFAULT_LEASE_SECONDS,
        worker_timeout=None,
        _stop=None,
    ):
        """Execute pending tasks, optionally bounding a supervised Chromium worker."""
        index, count = _validate_shard(shard)
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Run limit must be a nonnegative integer")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("Lease duration must be an integer from 1 to 86400 seconds")
        _validate_worker_timeout(worker_timeout)
        counts = {
            "claimed": 0,
            "completed": 0,
            "failed": 0,
            "discarded": 0,
            "requeued": 0,
        }
        with self._transaction():
            snapshot = self._load_snapshot()
            if limit == 0 or (_stop is not None and _stop.is_set()):
                return counts
            ready = self.connection.execute(
                "SELECT 1 " + _READY + "LIMIT 1",
                (_now_ms(), count, index),
            ).fetchone()
            retryable = (
                retry_failed
                and self.connection.execute(
                    "SELECT 1 FROM tasks WHERE state = 'failed' AND position % ? = ? LIMIT 1",
                    (count, index),
                ).fetchone()
                is not None
            )
        if ready is None and not retryable:
            return counts

        try:
            with self._execution(snapshot, worker_timeout, _stop) as (version, execute):
                browser_id, counts["requeued"] = self._bind_browser(
                    snapshot.configuration_id,
                    version,
                    retry_shard=shard if retry_failed else None,
                )
                while limit is None or counts["claimed"] < limit:
                    if _stop is not None and _stop.is_set():
                        break
                    claim = self._claim_next(snapshot, index, count, lease_seconds)
                    if claim is None:
                        break
                    counts["claimed"] += 1
                    try:
                        if _stop is not None and _stop.is_set():
                            raise _WorkerStopped
                        outcome = execute(claim)
                        state = "failed" if outcome.error else "completed"
                        committed = self._commit_claim(claim, browser_id, state, outcome.to_dict())
                    except BaseException:
                        self._release_claim(claim.position, claim.token)
                        raise
                    counts[state if committed else "discarded"] += 1
        except _WorkerStopped:
            counts["discarded"] = counts["claimed"] - counts["completed"] - counts["failed"]
        return counts

    def _validated_outcomes(self, snapshot):
        token = self._snapshot_token()
        cached = self.__dict__.get("_outcomes_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
        ):
            return cached[2]
        key = revision = None
        if token is not None:
            try:
                metadata = self._path.stat()
            except OSError:
                metadata = None
            if metadata is not None:
                revision = (
                    metadata.st_dev,
                    metadata.st_ino,
                    metadata.st_size,
                    metadata.st_mtime_ns,
                    metadata.st_ctime_ns,
                )
                key = (
                    revision,
                    token,
                    snapshot.configuration_id,
                    snapshot.browser_version,
                    snapshot.browser_id,
                )
                outcomes = _OUTCOMES_CACHE.get(key)
                if outcomes is not None:
                    self.__dict__["_outcomes_cache"] = (token, snapshot, outcomes)
                    return outcomes
        documents = {
            fixture.path for fixture in snapshot.plan.fixtures if fixture.resource[1] == "document"
        }
        cursor = self.connection.cursor()
        cursor.row_factory = None
        rows = cursor.execute(
            "SELECT position, case_id, job_id, state, attempts, outcome, "
            "outcome_hash FROM tasks ORDER BY position"
        )
        outcomes, count = [], 0
        for expected, row in enumerate(rows):
            count += 1
            position, case_id, job_id, state, attempts, outcome_text, saved_hash = row
            if position != expected:
                raise ValueError("Browser store task positions do not match its plan")
            task = self._validate_task_row(
                snapshot, position, case_id, job_id, attempts
            )
            if state == "pending":
                if outcome_text is not None or saved_hash is not None:
                    raise ValueError(f"Pending browser task {task.case_id!r} contains an outcome")
                continue
            if state not in ("completed", "failed") or attempts < 1 or snapshot.browser_id is None:
                raise ValueError(f"Invalid browser task state for {task.case_id!r}")
            data = load_json(outcome_text)
            if (
                _saved_hash(job_id, snapshot.browser_id, state, attempts, data)
                != saved_hash
            ):
                raise ValueError(f"Browser task {task.case_id!r} outcome checksum failed")
            outcome = BrowserOutcome._from_dict(data)
            if (state == "failed") != (outcome.error is not None):
                raise ValueError(
                    f"Browser task {task.case_id!r} outcome does not match its stored state"
                )
            _verify_outcome(task, outcome, documents)
            outcomes.append(outcome)
        if count != len(snapshot.plan.tasks):
            raise ValueError("Browser store task count does not match its plan")
        outcomes = tuple(outcomes)
        if token is not None:
            self.__dict__["_outcomes_cache"] = (token, snapshot, outcomes)
            if key is not None:
                try:
                    current = self._path.stat()
                except OSError:
                    current = None
                if current is not None and (
                    current.st_dev,
                    current.st_ino,
                    current.st_size,
                    current.st_mtime_ns,
                    current.st_ctime_ns,
                ) == revision:
                    if len(_OUTCOMES_CACHE) >= _OUTCOMES_CACHE_LIMIT:
                        _OUTCOMES_CACHE.pop(next(iter(_OUTCOMES_CACHE)), None)
                    _OUTCOMES_CACHE[key] = outcomes
        return outcomes

    def status(self):
        """Describe work and read-only lease state from a consistent snapshot."""
        with self._transaction():
            snapshot = self._load_snapshot()
            now = _now_ms()
            counts = self.connection.execute(
                "SELECT COUNT(*) AS total, "
                "COUNT(CASE WHEN state = 'pending' AND expires_at_ms IS NULL THEN 1 END) AS queued, "
                "COUNT(CASE WHEN state = 'pending' AND expires_at_ms > ? THEN 1 END) AS leased, "
                "COUNT(CASE WHEN state = 'pending' AND expires_at_ms <= ? THEN 1 END) AS expired, "
                "COUNT(CASE WHEN state = 'completed' THEN 1 END) AS completed, "
                "COUNT(CASE WHEN state = 'failed' THEN 1 END) AS failed, "
                "COALESCE(SUM(attempts), 0) AS attempts "
                "FROM tasks LEFT JOIN worker_leases USING (position)",
                (now, now),
            ).fetchone()
        return {
            "dataset_id": snapshot.dataset.id,
            "plan_id": snapshot.plan.id,
            "browser_version": snapshot.browser_version,
            "pending": counts["queued"] + counts["leased"] + counts["expired"],
            **dict(counts),
        }

    def verify(self):
        """Check SQLite integrity, fixture hashes, ordered tasks, and all saved results."""
        with self._transaction():
            checks = self._quick_check()
            if checks != ["ok"]:
                raise ValueError(f"SQLite integrity check failed. {'. '.join(checks)}")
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
            outcomes = self._validated_outcomes(snapshot)
            unexpected = self.connection.execute(
                "SELECT 1 FROM worker_leases LEFT JOIN tasks USING (position) "
                "WHERE tasks.position IS NULL OR tasks.state != 'pending' LIMIT 1"
            ).fetchone()
            if unexpected is not None:
                raise ValueError("Browser store has a lease outside the pending tasks")
            report = {
                "dataset_id": snapshot.dataset.id,
                "plan_id": snapshot.plan.id,
                "tasks": len(snapshot.plan.tasks),
                "outcomes": len(outcomes),
            }
            if token is not None:
                self.__dict__["_verify_cache"] = (token, snapshot, report)
        return dict(report)

    def _export(self, snapshot, allow_partial):
        outcomes = self._validated_outcomes(snapshot)
        pending = len(snapshot.plan.tasks) - len(outcomes)
        if pending and not allow_partial:
            raise ValueError(f"Browser store has {pending} pending tasks")
        if snapshot.browser_version is None:
            raise ValueError("Browser store has no recorded Chromium version")
        return BrowserRun(
            snapshot.dataset.id,
            snapshot.plan.id,
            snapshot.browser_version,
            snapshot.timeout_ms,
            outcomes,
            snapshot.plan.schema_version,
        )._mark_validated(snapshot.plan.id)

    def export(self, *, allow_partial=False) -> BrowserRun:
        """Merge all verified results in canonical task order."""
        with self._transaction():
            snapshot = self._load_snapshot()
            return self._export(snapshot, allow_partial)

    def score(self, *, allow_partial=False, details=False, require_complete=False):
        """Evaluate the verified outcomes against the saved dataset."""
        with self._transaction():
            snapshot = self._load_snapshot()
            run = self._export(snapshot, allow_partial)
        return evaluate_predictions(
            snapshot.dataset,
            run.predictions,
            details=details,
            require_complete=require_complete,
        )
