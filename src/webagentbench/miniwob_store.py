"""Durable work queues and canonical exports for pinned MiniWoB fixtures."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic_ns

from .browser import _MAX_FILE_BYTES, _MAX_TOTAL_BYTES
from .browser_store import _job_id
from .browser_worker import (
    _monitor_leases,
    _validate_worker_timeout,
    _WorkerStopped,
    _WorkerUnavailable,
)
from .browsergym_coordinator import _run_deadline
from .case_controls import _ACTIVE_CONTROL, _CONTROL_SCHEMA, _CaseControls
from .miniwob import (
    _RUN_BYTES,
    MiniWoBSuite,
    _episode_outcome,
    _fixture_routes,
    _open_miniwob,
    _report,
    _runtime_versions,
    _suite_with_episodes,
    _validate_recorded_runtime,
    _verify_episode,
    replay_miniwob,
)
from .miniwob_execution import (
    _TIMING_SCHEMA,
    _WORKER_FAILURE_KINDS,
    _execution_report,
    _read_timings,
    _save_timing,
    _worker_failure_id,
)
from .miniwob_shards import _validate_miniwob_shard
from .miniwob_worker import _MiniWoBWorker
from .miniwob_workload import MiniWoBWorkload, _definition
from .model import _fields, fingerprint, json_text, load_json
from .store import (
    _LEASE_SCHEMA,
    _checkpoint_store,
    _LeasedStore,
    _now_ms,
    _verify_store_checkpoint,
)

_APPLICATION_ID = 0x414C4D31  # ALM1
_FAILURE_VERSION = 2
_TIMING_VERSION = 3
_CONTROL_VERSION = 4
_STORE_VERSION = _CONTROL_VERSION
_FORMATS = {(_APPLICATION_ID, version) for version in range(1, _STORE_VERSION + 1)}
DEFAULT_MINIWOB_LEASE_SECONDS = 180
MINIWOB_RETRY_ORDERS = ("suite", "fewest-failures")
_JOB_STATES = ("queued", "leased", "expired", "completed", "cancelled")
_WORKER_FAILURE_SCHEMA = """CREATE TABLE worker_failures (
    position INTEGER PRIMARY KEY CHECK (position >= 0),
    count INTEGER NOT NULL CHECK (count > 0),
    kind TEXT NOT NULL CHECK (kind IN ('deadline', 'exited')),
    recorded_at_ms INTEGER NOT NULL CHECK (recorded_at_ms >= 0),
    failure_id TEXT NOT NULL
)"""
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
           episode TEXT,
           episode_id TEXT,
           CHECK ((episode IS NULL) = (episode_id IS NULL))
       )""",
    _LEASE_SCHEMA,
    _WORKER_FAILURE_SCHEMA,
    _TIMING_SCHEMA,
    _CONTROL_SCHEMA,
)
_READY = (
    "FROM cases LEFT JOIN worker_leases USING (position) WHERE episode IS NULL "
    "AND (expires_at_ms IS NULL OR expires_at_ms <= ?) AND cases.position % ? = ? "
)
_FAILURE_COUNT = "COALESCE((SELECT count FROM worker_failures WHERE position = cases.position), 0)"


def _runtime_id(workload_id, chromium):
    return fingerprint({"workload_id": workload_id, "chromium": chromium})


def _episode_id(runtime_id, position, episode):
    return fingerprint({"runtime_id": runtime_id, "position": position, "episode": episode})


def _validate_claim_limit(limit):
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("MiniWoB worker limit must be a nonnegative integer")


def _validate_retry_options(retry_order, max_attempts):
    if retry_order not in MINIWOB_RETRY_ORDERS:
        raise ValueError("MiniWoB retry order must be 'suite' or 'fewest-failures'")
    if max_attempts is not None and (
        type(max_attempts) is not int or not 1 <= max_attempts < 2**63
    ):
        raise ValueError(
            "MiniWoB attempt limit must be a positive integer up to 9223372036854775807"
        )


def _job_binding(workload_id, position, case):
    return {
        "job_id": _job_id(workload_id, position, case.identifier),
        "position": position,
        "case_id": case.identifier,
        "task": case.task,
        "seed": case.seed,
    }


@dataclass(frozen=True)
class _Snapshot:
    suite: MiniWoBSuite
    packages: dict[str, str]
    workload_id: str
    chromium: str | None
    runtime_id: str | None


@dataclass(frozen=True)
class _Claim:
    position: int
    case_id: str
    token: str
    lease_seconds: int


class MiniWoBRunStore(_LeasedStore):
    """A sealed local queue for one official MiniWoB suite and runtime."""

    def __init__(self, path: Path, *, readonly=False, create=False):
        self._path = Path(path).resolve()
        super().__init__(self._path, readonly=readonly, create=create)

    def initialize(self, suite: MiniWoBSuite, assets: Path) -> bool:
        """Snapshot the suite, official fixture bytes, package versions, and pending cases."""
        if not isinstance(suite, MiniWoBSuite):
            raise ValueError("MiniWoB store initialization requires a MiniWoBSuite")
        return self._initialize(MiniWoBWorkload.from_inputs(suite, assets, _runtime_versions()))

    def initialize_from_workload(self, workload: MiniWoBWorkload) -> bool:
        """Restore an empty official queue from its portable fixtures and pinned versions."""
        if not isinstance(workload, MiniWoBWorkload):
            raise ValueError("MiniWoB queue setup requires a portable workload")
        suite = MiniWoBSuite.from_dict(workload.suite.to_dict())
        sealed = MiniWoBWorkload._from_fixtures(suite, workload.packages, workload.fixtures)
        return self._initialize(sealed)

    def _initialize(self, workload):
        suite = workload.suite
        definition = _definition(suite, workload.packages)
        workload_id = fingerprint(definition)
        packed = json_text(definition)
        if len(packed) > _RUN_BYTES:
            raise ValueError("MiniWoB store workload exceeds its supported size")
        with self._transaction(write=True):
            identity = self._format()
            if identity in _FORMATS:
                if self._load_snapshot().workload_id != workload_id:
                    raise ValueError(
                        "MiniWoB store already has a different suite, fixture pin, or runtime"
                    )
                return False
            if (
                identity != (0, 0)
                or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                is not None
            ):
                raise ValueError("The file is not an empty or supported WebAgentBench MiniWoB store")
            for statement in _SCHEMA:
                self.connection.execute(statement)
            self.connection.execute(
                "INSERT INTO workload (id, definition, workload_id) VALUES (1, ?, ?)",
                (packed, workload_id),
            )
            self.connection.executemany(
                "INSERT INTO fixtures VALUES (?, ?)",
                workload.fixtures.items(),
            )
            self.connection.executemany(
                "INSERT INTO cases (position, case_id) VALUES (?, ?)",
                ((position, case.identifier) for position, case in enumerate(suite.cases)),
            )
            self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version = {_STORE_VERSION}")
        return True

    def _load_snapshot(self):
        if self._format() not in _FORMATS:
            raise ValueError("File is not a WebAgentBench MiniWoB store")
        row = self.connection.execute(
            "SELECT CASE WHEN LENGTH(CAST(definition AS BLOB)) <= ? THEN definition END AS definition, "
            "workload_id, chromium, runtime_id FROM workload WHERE id = 1",
            (_RUN_BYTES,),
        ).fetchone()
        if row is None or row["definition"] is None:
            raise ValueError("MiniWoB store has no bounded workload definition")
        token = self._snapshot_token()
        cached = self.__dict__.get("_snapshot_cache")
        if token is not None and cached is not None and cached[0] == token:
            return cached[1]
        definition = load_json(row["definition"])
        _fields(definition, {"suite", "miniwob_revision", "assets", "packages"}, "MiniWoB workload")
        suite = MiniWoBSuite.from_dict(definition["suite"])
        packages = definition["packages"]
        _validate_recorded_runtime(packages, require_chromium=False)
        workload_id = fingerprint(_definition(suite, packages))
        if fingerprint(definition) != workload_id or row["workload_id"] != workload_id:
            raise ValueError("MiniWoB store workload checksum failed")
        chromium, runtime_id = row["chromium"], row["runtime_id"]
        if chromium is not None:
            _validate_recorded_runtime({**packages, "chromium": chromium})
        if runtime_id != (_runtime_id(workload_id, chromium) if chromium is not None else None):
            raise ValueError("MiniWoB store runtime checksum failed")
        snapshot = _Snapshot(suite, packages, workload_id, chromium, runtime_id)
        if token is not None:
            self.__dict__["_snapshot_cache"] = (token, snapshot)
        return snapshot

    def load_suite(self) -> MiniWoBSuite:
        """Retrieve the original suite manifest from the sealed queue."""
        with self._transaction():
            return self._load_snapshot().suite

    def workload(self) -> MiniWoBWorkload:
        """Read the verified official fixture snapshot for offline workload transfer."""
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            contents = self._fixture_contents(snapshot.suite)
        return MiniWoBWorkload._from_fixtures(snapshot.suite, snapshot.packages, contents)

    def _fixture_contents(self, suite):
        count, size, largest = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(content)), 0), COALESCE(MAX(LENGTH(content)), 0) FROM fixtures"
        ).fetchone()
        if count != len(suite.assets) or size > _MAX_TOTAL_BYTES or largest > _MAX_FILE_BYTES:
            raise ValueError("MiniWoB store fixture snapshot has an invalid count or size")
        contents = dict(self.connection.execute("SELECT path, content FROM fixtures"))
        if contents.keys() != suite.assets.keys():
            raise ValueError("MiniWoB store fixture paths differ from the pinned suite")
        return contents

    def _fixtures(self, suite):
        token = self._snapshot_token()
        cached = self.__dict__.get("_fixtures_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is suite
        ):
            return dict(cached[2])
        fixtures = _fixture_routes(
            suite, self._fixture_contents(suite).__getitem__
        )
        if token is not None:
            self.__dict__["_fixtures_cache"] = (token, suite, fixtures)
        return fixtures

    def _check_queue(self, suite):
        actual = [
            tuple(row)
            for row in self.connection.execute(
                "SELECT position, case_id FROM cases ORDER BY position"
            )
        ]
        expected = [(position, case.identifier) for position, case in enumerate(suite.cases)]
        if actual != expected:
            raise ValueError("MiniWoB store case order or identities differ from the sealed suite")
        if (
            self.connection.execute(
                "SELECT 1 FROM worker_leases LEFT JOIN cases USING (position) "
                "WHERE cases.position IS NULL OR episode IS NOT NULL LIMIT 1"
            ).fetchone()
            is not None
        ):
            raise ValueError("MiniWoB store has a lease outside the pending cases")

    def _bind_runtime(self, workload_id, chromium):
        with self._transaction(write=True):
            return self._record_runtime(workload_id, chromium)

    def _record_runtime(self, workload_id, chromium):
        runtime_id = _runtime_id(workload_id, chromium)
        row = self.connection.execute(
            "SELECT workload_id, chromium, runtime_id FROM workload WHERE id = 1"
        ).fetchone()
        if row is None or row["workload_id"] != workload_id:
            raise ValueError("MiniWoB store workload changed")
        if row["chromium"] is None and row["runtime_id"] is None:
            self.connection.execute(
                "UPDATE workload SET chromium = ?, runtime_id = ? WHERE id = 1",
                (chromium, runtime_id),
            )
        elif (row["chromium"], row["runtime_id"]) != (chromium, runtime_id):
            raise ValueError(
                f"MiniWoB store requires Chromium {row['chromium']} but received {chromium}"
            )
        return runtime_id

    def _ready_cases(self, now, shard, retry_order, *, max_attempts=None, limit=-1):
        index, count = shard
        version = self._format()[1]
        use_failures = retry_order == "fewest-failures" or max_attempts is not None
        failures = _FAILURE_COUNT if use_failures and version >= _FAILURE_VERSION else "0"
        active = _ACTIVE_CONTROL if version >= _CONTROL_VERSION else "1"
        order = "cases.position" if retry_order == "suite" else f"{failures}, cases.position"
        return self.connection.execute(
            "SELECT cases.position, case_id, expires_at_ms "
            + _READY
            + f"AND {active} AND (? IS NULL OR {failures} < ?) ORDER BY {order} LIMIT ?",
            (now, count, index, max_attempts, max_attempts, limit),
        )

    def _claim_next(
        self, suite, lease_seconds, *, shard=(0, 1), retry_order="suite", max_attempts=None
    ):
        with self._transaction(write=True):
            now = _now_ms()
            row = self._ready_cases(
                now, shard, retry_order, max_attempts=max_attempts, limit=1
            ).fetchone()
            if row is None:
                return None
            position, case_id, _ = row
            if not 0 <= position < len(suite.cases) or suite.cases[position].identifier != case_id:
                raise ValueError("MiniWoB store claim differs from the sealed case")
            token = self._lease_position(position, now + lease_seconds * 1000)
        return _Claim(position, case_id, token, lease_seconds)

    def _upgrade(self):
        _, version = self._format()
        if version < _FAILURE_VERSION:
            self.connection.execute(_WORKER_FAILURE_SCHEMA)
        if version < _TIMING_VERSION:
            self.connection.execute(_TIMING_SCHEMA)
        if version < _CONTROL_VERSION:
            self.connection.execute(_CONTROL_SCHEMA)
        if version < _STORE_VERSION:
            self.connection.execute(f"PRAGMA user_version = {_STORE_VERSION}")

    def _control_ledger(self, snapshot):
        return _CaseControls(
            self.connection,
            snapshot.workload_id,
            tuple(case.identifier for case in snapshot.suite.cases),
            identify=_job_id,
            outcome_column="episode",
            label="MiniWoB",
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
        """Cancel an unfinished official case and revoke any active worker claim for it."""
        return self._control(job_id, "cancelled")

    def requeue(self, job_id: str) -> bool:
        """Return a cancelled MiniWoB case to the queue with its original seed and fixture."""
        return self._control(job_id, "requeued")

    def _commit(self, claim, runtime_id, episode, *, elapsed_us=None):
        with self._transaction(write=True):
            if not self._delete_claim(claim.position, claim.token):
                return False
            event_id = self._store_episode(claim.position, claim.case_id, runtime_id, episode)
            if elapsed_us is not None:
                self._upgrade()
                attempt = self.connection.execute(
                    "SELECT COALESCE((SELECT count FROM worker_failures WHERE position = ?), 0) + 1",
                    (claim.position,),
                ).fetchone()[0]
                _save_timing(self.connection, claim.position, attempt, event_id, elapsed_us)
        return True

    def _store_episode(self, position, identifier, runtime_id, episode):
        event_id = _episode_id(runtime_id, position, episode)
        changed = self.connection.execute(
            "UPDATE cases SET episode = ?, episode_id = ? "
            "WHERE position = ? AND case_id = ? AND episode IS NULL "
            "AND ? = (SELECT runtime_id FROM workload WHERE id = 1)",
            (
                json_text(episode),
                event_id,
                position,
                identifier,
                runtime_id,
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("MiniWoB store case or runtime changed before publishing an episode")
        return event_id

    def _worker_failures(self, snapshot):
        if self._format() == (_APPLICATION_ID, 1):
            return {}
        token = self._snapshot_token()
        cached = self.__dict__.get("_failures_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
        ):
            return dict(cached[2])
        failures = {}
        for position, count, kind, recorded_at, identifier in self.connection.execute(
            "SELECT position, count, kind, recorded_at_ms, failure_id FROM worker_failures"
        ):
            failure = {"count": count, "kind": kind, "recorded_at_ms": recorded_at}
            if (
                not 0 <= position < len(snapshot.suite.cases)
                or type(count) is not int
                or count <= 0
                or kind not in _WORKER_FAILURE_KINDS
                or type(recorded_at) is not int
                or recorded_at < 0
                or snapshot.runtime_id is None
                or identifier != _worker_failure_id(snapshot.runtime_id, position, failure)
            ):
                raise ValueError(
                    "MiniWoB worker failure record has an invalid contract or checksum"
                )
            failures[position] = failure
        if token is not None:
            self.__dict__["_failures_cache"] = (token, snapshot, failures)
        return dict(failures)

    def _record_worker_failure(self, claim, runtime_id, kind, *, elapsed_us=None):
        if kind not in _WORKER_FAILURE_KINDS:
            raise ValueError("Unknown MiniWoB worker failure kind")
        with self._transaction(write=True):
            if not self._delete_claim(claim.position, claim.token):
                return False
            snapshot = self._load_snapshot()
            if (
                snapshot.runtime_id != runtime_id
                or not 0 <= claim.position < len(snapshot.suite.cases)
                or snapshot.suite.cases[claim.position].identifier != claim.case_id
                or self.connection.execute(
                    "SELECT 1 FROM cases WHERE position = ? AND case_id = ? AND episode IS NULL",
                    (claim.position, claim.case_id),
                ).fetchone()
                is None
            ):
                raise ValueError("MiniWoB failure no longer matches its sealed case and runtime")
            self._upgrade()
            prior = self._worker_failures(snapshot).get(claim.position)
            count = 1 if prior is None else prior["count"] + 1
            now = _now_ms()
            failure = {"count": count, "kind": kind, "recorded_at_ms": now}
            event_id = _worker_failure_id(runtime_id, claim.position, failure)
            self.connection.execute(
                "INSERT INTO worker_failures (position, count, kind, recorded_at_ms, failure_id) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (position) DO UPDATE SET "
                "count = excluded.count, kind = excluded.kind, "
                "recorded_at_ms = excluded.recorded_at_ms, failure_id = excluded.failure_id",
                (
                    claim.position,
                    count,
                    kind,
                    now,
                    event_id,
                ),
            )
            if elapsed_us is not None:
                _save_timing(
                    self.connection, claim.position, count, event_id, elapsed_us, failure=failure
                )
        return True

    def import_trace(self, trace: dict) -> dict:
        """Retain verified results from the original suite or one of its subsets.

        Args:
            trace: Decoded trace from the sealed suite under its recorded runtime.

        Returns:
            Source run ID and counts of new results, repeated results, and revoked claims.

        Raises:
            ValueError: The trace disagrees with the sealed workload or recorded outcomes.
        """
        with self._transaction():
            expected = self._load_snapshot()
        replay_miniwob(expected.suite, trace, allow_partial=True)
        runtime = trace["runtime"]
        if any(runtime[key] != value for key, value in expected.packages.items()):
            raise ValueError("MiniWoB trace package versions differ from the sealed workload")
        counts = {
            "source_run_id": trace["run_id"],
            "imported": 0,
            "already_recorded": 0,
            "revoked_leases": 0,
        }
        positions = {
            case.identifier: position for position, case in enumerate(expected.suite.cases)
        }
        with self._transaction(write=True):
            snapshot = self._load_snapshot()
            if snapshot.workload_id != expected.workload_id:
                raise ValueError("MiniWoB store workload changed before importing results")
            self._fixtures(snapshot.suite)
            existing = {episode["id"]: episode for episode in self._verified_episodes(snapshot)}
            controls = self._controls(snapshot)
            runtime_id = self._record_runtime(snapshot.workload_id, runtime["chromium"])
            for episode in trace["episodes"]:
                identifier = episode["id"]
                if identifier in existing:
                    if json_text(episode) != json_text(existing[identifier]):
                        raise ValueError(
                            f"MiniWoB imported episode conflicts for case {identifier!r}"
                        )
                    counts["already_recorded"] += 1
                    continue
                position = positions[identifier]
                if controls.get(position, {}).get("transition") == "cancelled":
                    raise ValueError(f"MiniWoB cannot import a cancelled case {identifier!r}")
                counts["revoked_leases"] += self.connection.execute(
                    "DELETE FROM worker_leases WHERE position = ?", (position,)
                ).rowcount
                self._store_episode(position, identifier, runtime_id, episode)
                counts["imported"] += 1
            self._check_episode_size()
        return counts

    @contextmanager
    def _session(self, snapshot, fixtures, worker_timeout, stop=None):
        if worker_timeout is None:
            with _open_miniwob(fixtures, snapshot.packages) as (runtime, execute):

                def execute_claim(claim):
                    return execute(snapshot.suite.cases[claim.position])

                yield runtime["chromium"], execute_claim
            return
        with (
            _monitor_leases(self._path, stop) as watch,
            _MiniWoBWorker(self._path, snapshot.workload_id, worker_timeout, watch) as worker,
        ):

            def execute_claim(claim):
                with watch.claim(claim.position, claim.token, lease_seconds=claim.lease_seconds):
                    return worker.execute(claim.position, claim.case_id)

            yield worker.version, execute_claim

    def run(
        self,
        *,
        limit=None,
        lease_seconds=DEFAULT_MINIWOB_LEASE_SECONDS,
        worker_timeout=None,
        run_timeout=None,
        retry_order="suite",
        max_attempts=None,
        shard=(0, 1),
    ):
        """Execute available cases and publish verified complete episodes.

        Args:
            limit: Maximum case claims for this invocation.
            lease_seconds: Reclaim window renewed while a supervised worker remains active.
            worker_timeout: Optional POSIX subprocess deadline for startup and each case.
            run_timeout: Optional POSIX elapsed budget shared by startup and all cases.
            retry_order: Suite order or priority for cases with fewer recorded worker failures.
            max_attempts: Optional per-case limit based on verified worker failure counts.
            shard: Optional zero-based index and count for case-position sharding.

        Returns:
            Counts of claims, published episodes, and discarded claims.

        Raises:
            ValueError: The queue, browser result, or worker configuration is invalid.
            _WorkerUnavailable: A supervised worker exited or exceeded its deadline.
            BaseException: An interruption propagated after releasing the active claim.
        """
        _validate_claim_limit(limit)
        _validate_retry_options(retry_order, max_attempts)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("MiniWoB lease duration must be an integer from 1 to 86400 seconds")
        deadline = _run_deadline(run_timeout, label="MiniWoB")
        if worker_timeout is None:
            worker_timeout = run_timeout
        _validate_worker_timeout(worker_timeout)
        counts = {"claimed": 0, "completed": 0, "discarded": 0}
        with self._transaction():
            snapshot = self._load_snapshot()
            index, count = _validate_miniwob_shard(snapshot.suite, shard)
            self._check_queue(snapshot.suite)
            self._controls(snapshot)
            if retry_order == "fewest-failures" or max_attempts is not None:
                self._worker_failures(snapshot)
            if (
                limit == 0
                or (deadline is not None and deadline.is_set())
                or self._ready_cases(
                    _now_ms(), (index, count), retry_order, max_attempts=max_attempts, limit=1
                ).fetchone()
                is None
            ):
                if deadline is not None:
                    counts["run_deadline_reached"] = deadline.reached
                return counts
            fixtures = self._fixtures(snapshot.suite) if worker_timeout is None else None
        if _runtime_versions() != snapshot.packages:
            raise ValueError("MiniWoB worker package versions differ from the sealed workload")
        try:
            with self._session(snapshot, fixtures, worker_timeout, deadline) as (chromium, execute):
                runtime_id = self._bind_runtime(snapshot.workload_id, chromium)
                while limit is None or counts["claimed"] < limit:
                    if deadline is not None and deadline.is_set():
                        break
                    claim = self._claim_next(
                        snapshot.suite,
                        lease_seconds,
                        shard=(index, count),
                        retry_order=retry_order,
                        max_attempts=max_attempts,
                    )
                    if claim is None:
                        break
                    counts["claimed"] += 1
                    case = snapshot.suite.cases[claim.position]
                    started = monotonic_ns()
                    try:
                        episode = execute(claim)
                        elapsed = (monotonic_ns() - started) // 1_000
                        _verify_episode(case, episode)
                        committed = self._commit(claim, runtime_id, episode, elapsed_us=elapsed)
                    except _WorkerUnavailable as error:
                        elapsed = (monotonic_ns() - started) // 1_000
                        self._record_worker_failure(
                            claim, runtime_id, error.kind, elapsed_us=elapsed
                        )
                        raise
                    except BaseException:
                        self._release_claim(claim.position, claim.token)
                        raise
                    counts["completed" if committed else "discarded"] += 1
        except _WorkerStopped:
            counts["discarded"] = counts["claimed"] - counts["completed"]
        if deadline is not None:
            counts["run_deadline_reached"] = deadline.reached
        return counts

    def preview(self, *, limit=None, shard=(0, 1), retry_order="suite", max_attempts=None) -> dict:
        """Read the eligible MiniWoB jobs in the worker's claim order without reserving cases."""
        _validate_claim_limit(limit)
        _validate_retry_options(retry_order, max_attempts)
        with self._transaction():
            snapshot = self._load_snapshot()
            index, count = _validate_miniwob_shard(snapshot.suite, shard)
            self._check_queue(snapshot.suite)
            self._controls(snapshot)
            failures = self._worker_failures(snapshot)
            now = _now_ms()
            ready = self._ready_cases(
                now, (index, count), retry_order, max_attempts=max_attempts
            ).fetchall()
            cap = {}
            if max_attempts is not None:
                unbounded = self._ready_cases(now, (index, count), "suite").fetchall()
                cap = {
                    "max_attempts": max_attempts,
                    "deferred_by_attempt_limit": len(unbounded) - len(ready),
                }
        return {
            "suite_id": snapshot.suite.id,
            "workload_id": snapshot.workload_id,
            "shard": {"index": index, "count": count},
            "retry_order": retry_order,
            "eligible": len(ready),
            **cap,
            "selected": [
                {
                    **_job_binding(snapshot.workload_id, position, snapshot.suite.cases[position]),
                    "prior_worker_failures": failures.get(position, {}).get("count", 0),
                    "reclaims_expired_lease": expires is not None,
                }
                for position, _, expires in ready[:limit]
            ],
        }

    def status(self):
        """Read queue progress and lease state without opening a browser."""
        with self._transaction():
            snapshot = self._load_snapshot()
            self._check_queue(snapshot.suite)
            controls = self._controls(snapshot)
            now = _now_ms()
            counts = dict(
                self.connection.execute(
                    "SELECT COUNT(*) AS total, COUNT(episode) AS completed, "
                    "COUNT(CASE WHEN episode IS NULL AND expires_at_ms IS NULL THEN 1 END) AS queued, "
                    "COUNT(CASE WHEN episode IS NULL AND expires_at_ms > ? THEN 1 END) AS leased, "
                    "COUNT(CASE WHEN episode IS NULL AND expires_at_ms <= ? THEN 1 END) AS expired "
                    "FROM cases LEFT JOIN worker_leases USING (position)",
                    (now, now),
                ).fetchone()
            )
        cancelled = sum(control["transition"] == "cancelled" for control in controls.values())
        counts["queued"] -= cancelled
        return {
            "suite_id": snapshot.suite.id,
            "workload_id": snapshot.workload_id,
            "runtime": {**snapshot.packages, "chromium": snapshot.chromium},
            "pending": counts["total"] - counts["completed"],
            "cancelled": cancelled,
            **counts,
        }

    def jobs(self, *, state=None):
        """Read verified results and lease states for the planned jobs.

        Args:
            state: Optional queue state to select.

        Returns:
            The suite and workload identities and the selected jobs in case order.

        Raises:
            ValueError: The queue evidence or state filter is invalid.
        """
        if state is not None and state not in _JOB_STATES:
            raise ValueError("Unknown MiniWoB job state")
        with self._transaction():
            snapshot = self._load_snapshot()
            records = {episode["id"]: episode for episode in self._verified_episodes(snapshot)}
            failures = self._worker_failures(snapshot)
            controls = self._controls(snapshot)
            now = _now_ms()
            leases = dict(
                self.connection.execute("SELECT position, expires_at_ms FROM worker_leases")
            )
        jobs = []
        for position, case in enumerate(snapshot.suite.cases):
            episode = records.get(case.identifier)
            expires = leases.get(position)
            control = controls.get(position)
            if episode is not None:
                current = "completed"
            elif control is not None and control["transition"] == "cancelled":
                current = "cancelled"
            elif expires is None:
                current = "queued"
            else:
                current = "leased" if expires > now else "expired"
            if state is not None and current != state:
                continue
            jobs.append(
                {
                    **_job_binding(snapshot.workload_id, position, case),
                    "state": current,
                    "lease_expires_at_ms": expires,
                    "worker_failure": failures.get(position),
                    "control": control,
                    "outcome": (
                        {**_episode_outcome(episode), "reward": episode["reward"]}
                        if episode is not None
                        else None
                    ),
                }
            )
        return {"suite_id": snapshot.suite.id, "workload_id": snapshot.workload_id, "jobs": jobs}

    def _check_episode_size(self, shard=(0, 1)):
        index, count = shard
        size = self.connection.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(episode AS BLOB))), 0) FROM cases WHERE position % ? = ?",
            (count, index),
        ).fetchone()[0]
        if size > _RUN_BYTES:
            raise ValueError("MiniWoB store episodes exceed the supported trace size")

    def _verified_episodes(self, snapshot, *, shard=(0, 1)):
        index, count = shard
        token = self._snapshot_token()
        cached = self.__dict__.get("_episodes_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
            and cached[2] == shard
        ):
            return list(cached[3])
        self._check_queue(snapshot.suite)
        self._check_episode_size(shard)
        verified = []
        for position, body, saved in self.connection.execute(
            "SELECT position, episode, episode_id FROM cases WHERE position % ? = ? ORDER BY position",
            (count, index),
        ):
            if body is None and saved is None:
                continue
            if body is None or snapshot.runtime_id is None:
                raise ValueError("MiniWoB store has an episode without a bound runtime")
            episode = load_json(body)
            if saved != _episode_id(snapshot.runtime_id, position, episode):
                raise ValueError(f"MiniWoB case at position {position} episode checksum failed")
            _verify_episode(snapshot.suite.cases[position], episode)
            verified.append(episode)
        if token is not None:
            self.__dict__["_episodes_cache"] = (
                token,
                snapshot,
                shard,
                tuple(verified),
            )
        return verified

    def verify(self):
        """Check SQLite integrity, fixture hashes, episodes, and local execution timings."""
        with self._transaction():
            if self._quick_check() != ["ok"]:
                raise ValueError("MiniWoB store SQLite integrity check failed")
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
            fixtures = self._fixtures(snapshot.suite)
            episodes = self._verified_episodes(snapshot)
            failures = self._worker_failures(snapshot)
            self._controls(snapshot)
            self._timings(snapshot, failures)
            report = {
                "suite_id": snapshot.suite.id,
                "workload_id": snapshot.workload_id,
                "cases": len(snapshot.suite.cases),
                "fixtures": len(fixtures),
                "completed": len(episodes),
            }
            if token is not None:
                self.__dict__["_verify_cache"] = (token, snapshot, report)
        return dict(report)

    def checkpoint(self, path: Path) -> dict:
        """Create a verified MiniWoB queue copy that can resume local work immediately.

        Args:
            path: Unused destination SQLite path in a local directory.

        Returns:
            The verified queue inventory, file checksum, and removed lease count.
        """
        return _checkpoint_store(MiniWoBRunStore, self._path, path)

    def verify_checkpoint(self, receipt: dict) -> dict:
        """Verify the detached database and its recorded SHA-256 and inventory."""
        return _verify_store_checkpoint(self, self._path, receipt)

    def _timings(self, snapshot, failures):
        if self._format()[1] < _TIMING_VERSION:
            return []
        token = self._snapshot_token()
        cached = self.__dict__.get("_timings_cache")
        if (
            token is not None
            and cached is not None
            and cached[0] == token
            and cached[1] is snapshot
            and cached[2] == failures
        ):
            return [dict(row) for row in cached[3]]
        timings = _read_timings(self.connection, snapshot, failures)
        if token is not None:
            self.__dict__["_timings_cache"] = (
                token,
                snapshot,
                failures,
                timings,
            )
        return [dict(row) for row in timings]

    def execution_report(self, *, shard=(0, 1), details=False, include_cases=False) -> dict:
        """Summarize verified local attempt durations and timing coverage by official task.

        Args:
            shard: Zero-based index and total number of disjoint shards.
            details: Include a record for every measured attempt.
            include_cases: Include outcomes and timing coverage for every planned case.

        Returns:
            A content-addressed report of the recorded execution.

        Raises:
            ValueError: The evidence or report options are invalid.
        """
        if type(details) is not bool or type(include_cases) is not bool:
            raise ValueError("MiniWoB execution report detail selections must be boolean")
        with self._transaction():
            snapshot = self._load_snapshot()
            shard = _validate_miniwob_shard(snapshot.suite, shard)
            self._fixtures(snapshot.suite)
            episodes = self._verified_episodes(snapshot)
            failures = self._worker_failures(snapshot)
            controls = self._controls(snapshot)
            timings = self._timings(snapshot, failures)
        return _execution_report(
            snapshot, shard, episodes, failures, controls, timings, details, include_cases
        )

    def verify_execution_report(self, report: dict) -> dict:
        """Recompute a saved timing report using its original queue shard and detail selection."""
        if (
            not isinstance(report, dict)
            or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1
            or type(report.get("details")) is not bool
        ):
            raise ValueError("Expected a MiniWoB execution report with its original options")
        shard = report.get("shard")
        _fields(shard, {"index", "count"}, "MiniWoB execution report shard")
        expected = self.execution_report(
            shard=(shard["index"], shard["count"]),
            details=report["details"],
            include_cases="cases" in report,
        )
        if json_text(report) != json_text(expected):
            raise ValueError("MiniWoB execution report differs from recorded outcomes and timings")
        return {name: expected[name] for name in ("report_id", "suite_id", "workload_id", "shard")}

    def export(self, *, allow_partial=False, shard=(0, 1)):
        """Export verified episodes in the canonical MiniWoB trace format.

        Args:
            allow_partial: Export the recorded subset of a suite with pending cases.
            shard: Optional zero-based index and count for case-position sharding.

        Returns:
            A regular trace for the selected suite cases in canonical order.

        Raises:
            ValueError: Evidence or options are invalid, or required episodes are pending.
        """
        if type(allow_partial) is not bool:
            raise ValueError("MiniWoB partial export selection must be boolean")
        with self._transaction():
            snapshot = self._load_snapshot()
            index, count = _validate_miniwob_shard(snapshot.suite, shard)
            self._fixtures(snapshot.suite)
            self._controls(snapshot)
            episodes = self._verified_episodes(snapshot, shard=(index, count))
        suite = snapshot.suite
        if count > 1:
            suite = replace(suite, cases=suite.cases[index::count])
        if len(episodes) != len(suite.cases):
            if not allow_partial:
                raise ValueError("MiniWoB store still has pending cases")
            if not episodes:
                raise ValueError("MiniWoB store has no completed episodes to export")
            suite = _suite_with_episodes(suite, episodes)
        trace = _report(suite, {**snapshot.packages, "chromium": snapshot.chromium}, episodes)
        if len(json_text(trace).encode("utf-8")) >= _RUN_BYTES:
            raise ValueError("MiniWoB export exceeds the supported trace size")
        return trace
