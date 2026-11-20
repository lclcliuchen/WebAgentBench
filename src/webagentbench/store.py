"""SQLite persistence for resumable offline experiment trials."""

import sqlite3
import time
from contextlib import closing, contextmanager, suppress
from hashlib import file_digest, sha256
from itertools import zip_longest
from os import fstat, link, urandom
from os.path import lexists
from pathlib import Path
from tempfile import TemporaryDirectory

from .model import (
    SCHEMA_VERSION,
    Plan,
    Trial,
    configuration_text,
    evaluate,
    json_text,
    load_json,
)

_APPLICATION_ID = 0x414C5632  # ALV2
STATES = ("pending", "completed", "failed")
_CHECKPOINT_BYTES = 256 << 20
_CHECKPOINT_SECONDS = 30

_METADATA_SCHEMA = """
CREATE TABLE metadata (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    plan TEXT NOT NULL,
    plan_id TEXT NOT NULL
)
"""
_TRIAL_SCHEMA = """
CREATE TABLE trials (
    position INTEGER PRIMARY KEY CHECK (position >= 0),
    id TEXT NOT NULL UNIQUE,
    configuration TEXT NOT NULL,
    sample_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    outcome TEXT,
    outcome_hash TEXT,
    passed INTEGER CHECK (passed IN (0, 1)),
    CHECK (
        (state = 'pending' AND outcome IS NULL AND outcome_hash IS NULL AND passed IS NULL)
        OR (state = 'completed' AND outcome IS NOT NULL AND outcome_hash IS NOT NULL AND passed IS NOT NULL)
        OR (state = 'failed' AND outcome IS NOT NULL AND outcome_hash IS NOT NULL AND passed IS NULL)
    )
)
"""
_LEASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_leases (
    position INTEGER PRIMARY KEY,
    token TEXT NOT NULL,
    expires_at_ms INTEGER NOT NULL
) WITHOUT ROWID
"""


def _now_ms():
    return time.time_ns() // 1_000_000


def _evaluate(plan, trial):
    try:
        observed, passed = evaluate(plan.evaluator, trial)
    except ArithmeticError as error:
        return "failed", {"error": str(error)}, None
    return "completed", {"observed": observed, "passed": passed}, int(passed)


def _outcome_hash(trial_id, state, attempts, outcome, *, outcome_text=None):
    encoded = json_text(outcome) if outcome_text is None else outcome_text
    payload = (
        '{"attempts":'
        + str(attempts)
        + ',"outcome":'
        + encoded
        + ',"state":'
        + json_text(state)
        + ',"trial":'
        + json_text(trial_id)
        + "}"
    )
    return sha256(payload.encode("ascii")).hexdigest()


def _sqlite_files(path):
    database = path.resolve()
    return (
        database,
        *(database.with_name(database.name + suffix) for suffix in ("-journal", "-wal", "-shm")),
    )


def _require_distinct_output(output, sources, *, label):
    resolved = output.resolve()
    output_exists = output.exists()
    if any(
        resolved == source.resolve()
        or (output_exists and source.exists() and output.samefile(source))
        for source in sources
    ):
        raise ValueError(f"{label} output must differ from its inputs")


def _publish_store(path, initialize):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(prefix=".prepare-", dir=path.parent) as temporary:
        staged = Path(temporary) / "run.sqlite"
        initialize(staged)
        try:
            link(staged, path)
        except FileExistsError:
            return False
    return True


def _copy_checkpoint(source, destination):
    size = source.execute("PRAGMA page_size").fetchone()[0]
    count = source.execute("PRAGMA page_count").fetchone()[0]
    if size * count > _CHECKPOINT_BYTES:
        raise ValueError("Queue checkpoint exceeds its database size limit")
    deadline = time.monotonic() + _CHECKPOINT_SECONDS

    def progress(_status, _remaining, total):
        if size * total > _CHECKPOINT_BYTES:
            raise ValueError("Queue checkpoint exceeds its database size limit")
        if time.monotonic() >= deadline:
            raise ValueError("Queue checkpoint could not copy the source within 30 seconds")

    with closing(sqlite3.connect(destination)) as output:
        source.backup(output, pages=64, progress=progress, sleep=0.02)


def _checkpoint_identity(path):
    with path.open("rb") as database:
        size = fstat(database.fileno()).st_size
        if size > _CHECKPOINT_BYTES:
            raise ValueError("Queue checkpoint exceeds its database size limit")
        return {
            "database_bytes": size,
            "database_sha256": file_digest(database, "sha256").hexdigest(),
        }


def _checkpoint_store(open_store, source, output):
    output = Path(output).absolute()
    _require_distinct_output(output, _sqlite_files(source), label="Queue checkpoint")
    if any(lexists(path) for path in (output, *_sqlite_files(output)[1:])):
        raise ValueError("Queue checkpoint requires an unused destination")
    receipt = {}

    def stage(path):
        with open_store(source, readonly=True) as reader:
            _copy_checkpoint(reader.connection, path)
        with open_store(path) as checkpoint:
            receipt.update(checkpoint.verify())
            with checkpoint._transaction(write=True):
                cleared = checkpoint.connection.execute("DELETE FROM worker_leases").rowcount
            checkpoint.connection.execute("PRAGMA journal_mode = DELETE")
            checkpoint.connection.execute("VACUUM")
        path.chmod(0o600)
        receipt.update(_checkpoint_identity(path), cleared_leases=cleared)

    if not _publish_store(output, stage):
        raise ValueError("Queue checkpoint requires an unused destination")
    return receipt


def _verify_store_checkpoint(store, source, receipt):
    if not isinstance(receipt, dict) or type(receipt.get("cleared_leases")) is not int:
        raise ValueError("Expected a queue checkpoint receipt")
    if any(lexists(path) for path in _sqlite_files(source)[1:]):
        raise ValueError("Queue checkpoint verification requires a standalone SQLite file")
    with store._transaction():
        if store.connection.execute("SELECT 1 FROM worker_leases LIMIT 1").fetchone() is not None:
            raise ValueError("Queue checkpoint has an active worker lease")
        actual = _checkpoint_identity(source)
        if any(receipt.get(field) != value for field, value in actual.items()):
            raise ValueError("Queue checkpoint checksum differs from the saved database")
        with type(store)(source, readonly=True) as inspector:
            verified = {**inspector.verify(), **actual}
    recorded = {field: value for field, value in receipt.items() if field != "cleared_leases"}
    count = verified.get("cases", verified.get("trials"))
    if (
        type(count) is not int
        or not 0 <= receipt["cleared_leases"] <= count
        or json_text(recorded) != json_text(verified)
    ):
        raise ValueError("Queue checkpoint receipt differs from the verified database")
    return verified


class _LeasedStore:
    def __init__(self, path: Path, *, readonly=False, create=False):
        if create and readonly:
            raise ValueError("Cannot create a read-only store")
        mode = "rwc" if create else "ro" if readonly else "rw"
        self.connection = sqlite3.connect(
            Path(path).resolve().as_uri() + f"?mode={mode}",
            uri=True,
            isolation_level=None,
        )
        self.connection.row_factory = sqlite3.Row

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.connection.close()

    @contextmanager
    def _transaction(self, *, write=False):
        self.connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _snapshot_token(self):
        """Identify the current SQLite snapshot for immutable metadata caching."""
        if not self.connection.in_transaction:
            return None
        return (
            self.connection.execute("PRAGMA data_version").fetchone()[0],
            self.connection.execute("PRAGMA schema_version").fetchone()[0],
            self.connection.total_changes,
        )

    def _quick_check(self):
        token = self._snapshot_token()
        cached = self.__dict__.get("_quick_check_cache")
        if token is not None and cached is not None and cached[0] == token:
            return list(cached[1])
        results = [row[0] for row in self.connection.execute("PRAGMA quick_check")]
        if results == ["ok"] and token is not None:
            self.__dict__["_quick_check_cache"] = (token, tuple(results))
        return results

    def _format(self):
        app_id = self.connection.execute("PRAGMA application_id").fetchone()[0]
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        return app_id, version

    def _lease_position(self, position, expires_at_ms):
        token = urandom(16).hex()
        self.connection.execute(
            "INSERT INTO worker_leases (position, token, expires_at_ms) VALUES (?, ?, ?) "
            "ON CONFLICT (position) DO UPDATE SET token = excluded.token, "
            "expires_at_ms = excluded.expires_at_ms",
            (position, token, expires_at_ms),
        )
        return token

    def _delete_claim(self, position, token):
        return (
            self.connection.execute(
                "DELETE FROM worker_leases WHERE position = ? AND token = ?",
                (position, token),
            ).rowcount
            == 1
        )

    def _release_claim(self, position, token):
        with suppress(sqlite3.Error), self._transaction(write=True):
            self._delete_claim(position, token)


class ExperimentStore(_LeasedStore):
    def __init__(self, path: Path, *, readonly=False, create=False):
        self._path = Path(path).resolve()
        super().__init__(self._path, readonly=readonly, create=create)

    def initialize(self, plan: Plan) -> bool:
        """Create the plan and all pending trials in a single transaction."""
        with self._transaction(write=True):
            identity = self._format()
            if identity == (_APPLICATION_ID, SCHEMA_VERSION):
                if self.load_plan().id != plan.id:
                    raise ValueError("Store already contains a different plan")
                return False
            if (
                identity != (0, 0)
                or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                is not None
            ):
                raise ValueError("The file is not an empty or supported WebAgentBench v2 store")
            self.connection.execute(_METADATA_SCHEMA)
            self.connection.execute(_TRIAL_SCHEMA)
            self.connection.execute(_LEASE_SCHEMA)
            self.connection.execute("CREATE INDEX trial_state ON trials (state, position)")
            self.connection.execute(
                "INSERT INTO metadata VALUES (1, ?, ?)",
                (json_text(plan.to_dict()), plan.id),
            )
            self.connection.executemany(
                "INSERT INTO trials (position, id, configuration, sample_id) VALUES (?, ?, ?, ?)",
                (
                    (trial.position, trial.id, json_text(trial.configuration), trial.sample.id)
                    for trial in plan.trials()
                ),
            )
            self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return True

    def load_plan(self) -> Plan:
        if self._format() != (_APPLICATION_ID, SCHEMA_VERSION):
            raise ValueError("File is not a WebAgentBench v2 store")
        row = self.connection.execute("SELECT plan, plan_id FROM metadata WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("Store has no experiment plan")
        cached = getattr(self, "_plan_cache", None)
        if cached is not None:
            cached_id, cached_text, cached_plan = cached
            if cached_id == row["plan_id"] and cached_text == row["plan"]:
                return cached_plan
        plan = Plan.from_dict(load_json(row["plan"]))
        if row["plan_id"] != plan.id:
            raise ValueError("Stored plan checksum does not match its contents")
        self._plan_cache = (row["plan_id"], row["plan"], plan)
        return plan

    def checkpoint(self, path: Path) -> dict:
        """Copy a verified detached store and clear active worker leases."""
        return _checkpoint_store(ExperimentStore, self._path, path)

    def verify_checkpoint(self, receipt: dict) -> dict:
        """Verify a detached store against its recorded receipt and inventory."""
        return _verify_store_checkpoint(self, self._path, receipt)

    @staticmethod
    def _validate_trial(row, trial):
        if (row["id"], row["configuration"], row["sample_id"], row["position"]) != (
            trial.id,
            configuration_text(trial.configuration),
            trial.sample.id,
            trial.position,
        ):
            raise ValueError(f"Stored trial at position {row['position']} does not match the plan")

    def run(self, *, limit=None, retry_failed=False, lease_seconds=60, batch_size=1):
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Run limit must be a nonnegative integer")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 86_400:
            raise ValueError("Lease duration must be an integer from 1 to 86400 seconds")
        if type(batch_size) is not int or batch_size < 1:
            raise ValueError("Batch size must be a positive integer")
        plan = self.load_plan()
        counts = {"processed": 0, "completed": 0, "failed": 0}
        if limit == 0:
            return counts
        with self._transaction(write=True):
            self.connection.execute(_LEASE_SCHEMA)
            if retry_failed:
                self.connection.execute(
                    "DELETE FROM worker_leases WHERE position IN "
                    "(SELECT position FROM trials WHERE state = 'failed')"
                )
                self.connection.execute(
                    "UPDATE trials SET state = 'pending', outcome = NULL, outcome_hash = NULL "
                    "WHERE state = 'failed'"
                )
        while limit is None or counts["processed"] < limit:
            take = (
                batch_size
                if limit is None
                else min(batch_size, limit - counts["processed"])
            )
            claims = self._claim_batch(plan, lease_seconds, take)
            if not claims:
                break
            try:
                done = []
                for trial, token, attempts in claims:
                    state, outcome, passed = _evaluate(plan, trial)
                    done.append((trial, token, attempts, state, outcome, passed))
            except BaseException:
                for trial, token, _ in claims:
                    self._release_claim(trial.position, token)
                raise
            for committed, entry in zip(self._commit_batch(done), done):
                if committed:
                    counts["processed"] += 1
                    counts[entry[3]] += 1
        return counts

    def _claim_batch(self, plan, lease_seconds, count):
        with self._transaction(write=True):
            now = _now_ms()
            rows = self.connection.execute(
                "SELECT trials.* FROM trials LEFT JOIN worker_leases USING (position) "
                "WHERE state = 'pending' AND (expires_at_ms IS NULL OR expires_at_ms <= ?) "
                "ORDER BY position LIMIT ?",
                (now, count),
            ).fetchall()
            claims = []
            for row in rows:
                trial = plan.trial_at(row["position"])
                self._validate_trial(row, trial)
                claims.append((trial, urandom(16).hex(), row["attempts"] + 1))
            expires_at_ms = now + lease_seconds * 1000
            self.connection.executemany(
                "INSERT INTO worker_leases (position, token, expires_at_ms) VALUES (?, ?, ?) "
                "ON CONFLICT (position) DO UPDATE SET token = excluded.token, "
                "expires_at_ms = excluded.expires_at_ms",
                (
                    (trial.position, token, expires_at_ms)
                    for trial, token, _ in claims
                ),
            )
        return claims

    def _commit_batch(self, done):
        committed = []
        with self._transaction(write=True):
            for trial, token, attempts, state, outcome, passed in done:
                if not self._delete_claim(trial.position, token):
                    committed.append(False)
                    continue
                outcome_text = json_text(outcome)
                updated = self.connection.execute(
                    "UPDATE trials SET state = ?, attempts = ?, outcome = ?, outcome_hash = ?, passed = ? "
                    "WHERE position = ? AND state = 'pending' AND attempts = ?",
                    (
                        state,
                        attempts,
                        outcome_text,
                        _outcome_hash(
                            trial.id,
                            state,
                            attempts,
                            outcome,
                            outcome_text=outcome_text,
                        ),
                        passed,
                        trial.position,
                        attempts - 1,
                    ),
                )
                committed.append(updated.rowcount == 1)
        return committed

    def _claim_next(self, plan, lease_seconds):
        with self._transaction(write=True):
            now = _now_ms()
            row = self.connection.execute(
                "SELECT trials.* FROM trials LEFT JOIN worker_leases USING (position) "
                "WHERE state = 'pending' AND (expires_at_ms IS NULL OR expires_at_ms <= ?) "
                "ORDER BY position LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                return None
            trial = plan.trial_at(row["position"])
            self._validate_trial(row, trial)
            token = self._lease_position(trial.position, now + lease_seconds * 1000)
        return trial, token, row["attempts"] + 1

    def _commit_claim(self, trial, token, attempts, state, outcome, passed):
        with self._transaction(write=True):
            if not self._delete_claim(trial.position, token):
                return False
            outcome_text = json_text(outcome)
            updated = self.connection.execute(
                "UPDATE trials SET state = ?, attempts = ?, outcome = ?, outcome_hash = ?, passed = ? "
                "WHERE position = ? AND state = 'pending' AND attempts = ?",
                (
                    state,
                    attempts,
                    outcome_text,
                    _outcome_hash(
                        trial.id,
                        state,
                        attempts,
                        outcome,
                        outcome_text=outcome_text,
                    ),
                    passed,
                    trial.position,
                    attempts - 1,
                ),
            )
            return updated.rowcount == 1

    def schedule(self):
        """Describe available and leased pending trials without claiming any work."""
        with self._transaction():
            plan = self.load_plan()
            has_leases = (
                self.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'worker_leases'"
                ).fetchone()
                is not None
            )
            if has_leases:
                now = _now_ms()
                row = self.connection.execute(
                    "SELECT COUNT(*) AS pending, COUNT(CASE WHEN expires_at_ms > ? THEN 1 END) AS leased, "
                    "COUNT(CASE WHEN expires_at_ms <= ? THEN 1 END) AS expired "
                    "FROM trials LEFT JOIN worker_leases USING (position) WHERE state = 'pending'",
                    (now, now),
                ).fetchone()
                pending, leased, expired = row["pending"], row["leased"], row["expired"]
            else:
                pending = self.connection.execute(
                    "SELECT COUNT(*) FROM trials WHERE state = 'pending'"
                ).fetchone()[0]
                leased = expired = 0
        return {
            "plan_id": plan.id,
            "pending": pending,
            "queued": pending - leased - expired,
            "leased": leased,
            "expired": expired,
        }

    def query(
        self,
        *,
        state=None,
        sample_id=None,
        configuration=None,
        passed=None,
        error=None,
        limit=None,
        after_position=None,
    ):
        """Yield matching trials strictly after the last position read, in plan order."""
        plan = self.load_plan()
        if state is not None and state not in STATES:
            raise ValueError("Unknown trial state")
        if passed is not None and type(passed) is not bool:
            raise ValueError("Query passed must be a boolean")
        if error is not None and not isinstance(error, str):
            raise ValueError("Query error must be a string")
        for name, value in (("limit", limit), ("after_position", after_position)):
            if value is not None and (type(value) is not int or not 0 <= value < 2**63):
                raise ValueError(f"Query {name} must be a nonnegative integer below 2^63")
        start, stop = 0, plan.size
        if configuration is not None:
            _, positions = plan.select_configuration(configuration)
            start, stop = positions.start, positions.stop
        passed_value = None if passed is None else int(passed)
        error_output = None if error is None else json_text({"error": error})
        cursor = self.connection.cursor()
        cursor.row_factory = None
        rows = cursor.execute(
            "SELECT position, id, configuration, sample_id, state, attempts, outcome "
            "FROM trials WHERE position > ? AND position >= ? AND position < ? "
            "AND (? IS NULL OR state = ?) AND (? IS NULL OR sample_id = ?) "
            "AND (? IS NULL OR passed = ?) "
            "AND (? IS NULL OR (state = 'failed' AND outcome = ?)) "
            "ORDER BY position LIMIT ?",
            (
                after_position if after_position is not None else -1,
                start,
                stop,
                state,
                state,
                sample_id,
                sample_id,
                passed_value,
                passed_value,
                error_output,
                error_output,
                limit if limit is not None else -1,
            ),
        )
        configurations = {}
        for position, trial_id, encoded, sample_id_value, state_value, attempts, outcome in rows:
            configuration = configurations.get(encoded)
            if configuration is None:
                configuration = load_json(encoded)
                configurations[encoded] = configuration
            yield {
                "position": position,
                "id": trial_id,
                "sample_id": sample_id_value,
                "configuration": configuration.copy(),
                "state": state_value,
                "attempts": attempts,
                "outcome": None if outcome is None else load_json(outcome),
            }

    def report(self):
        plan = self.load_plan()
        groups = self.connection.execute(
            "SELECT configuration, COUNT(*) AS total, COUNT(CASE WHEN state = 'pending' THEN 1 END) AS pending, "
            "COUNT(CASE WHEN state = 'completed' THEN 1 END) AS completed, "
            "COUNT(CASE WHEN state = 'failed' THEN 1 END) AS failed, "
            "COALESCE(SUM(passed), 0) AS passed FROM trials GROUP BY configuration ORDER BY configuration"
        )
        report = {
            "plan_id": plan.id,
            "name": plan.name,
            "evaluator": plan.evaluator,
            "total": 0,
            "pending": 0,
            "completed": 0,
            "failed": 0,
            "passed": 0,
            "groups": [],
        }
        for group in groups:
            summary = dict(group)
            summary["configuration"] = load_json(summary["configuration"])
            for metric in ("total", "pending", "completed", "failed", "passed"):
                report[metric] += summary[metric]
            report["groups"].append(summary)
        failures = {}
        for encoded, count in self.connection.execute(
            "SELECT outcome, COUNT(*) FROM trials WHERE state = 'failed' GROUP BY outcome"
        ):
            error = load_json(encoded)["error"]
            failures[error] = failures.get(error, 0) + count
        report["failed_errors"] = [
            {"error": error, "count": count}
            for error, count in sorted(
                failures.items(), key=lambda item: (-item[1], item[0])
            )
        ]
        return report

    def verify(self, *, recompute=False):
        with self._transaction():
            results = self._quick_check()
            if results != ["ok"]:
                raise ValueError("SQLite integrity check failed: " + "; ".join(results))
            token = self._snapshot_token()
            cached = self.__dict__.get("_verify_cache")
            if (
                token is not None
                and cached is not None
                and cached[0] == token
                and cached[1] == recompute
            ):
                return dict(cached[2])
            plan = self.load_plan()
            cursor = self.connection.cursor()
            cursor.row_factory = None
            rows = cursor.execute(
                "SELECT position, id, configuration, sample_id, state, attempts, "
                "outcome, outcome_hash, passed FROM trials ORDER BY position"
            )
            for row, expected in zip_longest(rows, plan._trial_records()):
                if row is None or expected is None:
                    raise ValueError("Trial count does not match the plan")
                (
                    row_position,
                    row_id,
                    row_configuration,
                    row_sample_id,
                    row_state,
                    row_attempts,
                    row_outcome,
                    row_outcome_hash,
                    row_passed,
                ) = row
                position, trial_id, configuration_json, configuration, sample = expected
                if (
                    row_id,
                    row_configuration,
                    row_sample_id,
                    row_position,
                ) != (trial_id, configuration_json, sample.id, position):
                    raise ValueError(
                        f"Stored trial at position {row_position} does not match the plan"
                    )
                if row_state == "pending":
                    if (
                        row_outcome is not None
                        or row_outcome_hash is not None
                        or row_passed is not None
                    ):
                        raise ValueError(
                            f"Invalid pending record at position {position}"
                        )
                    continue
                self._verify_trial_record(
                    plan,
                    trial_id,
                    position,
                    row_state,
                    row_attempts,
                    row_outcome,
                    row_outcome_hash,
                    row_passed,
                    configuration,
                    sample,
                    recompute=recompute,
                )
            report = {
                "plan_id": plan.id,
                "trials": plan.size,
                "recomputed": recompute,
            }
            if token is not None:
                self.__dict__["_verify_cache"] = (token, recompute, report)
        return dict(report)

    def _verify_trial(self, plan, row, trial, *, recompute=False):
        self._validate_trial(row, trial)
        return self._verify_trial_record(
            plan,
            trial.id,
            trial.position,
            row["state"],
            row["attempts"],
            row["outcome"],
            row["outcome_hash"],
            row["passed"],
            trial.configuration,
            trial.sample,
            recompute=recompute,
        )

    def _verify_trial_record(
        self,
        plan,
        trial_id,
        position,
        state,
        attempts,
        outcome_text,
        stored_hash,
        passed,
        configuration,
        sample,
        *,
        recompute=False,
    ):
        if state == "pending":
            if outcome_text is not None or stored_hash is not None or passed is not None:
                raise ValueError(f"Invalid pending record at position {position}")
            return None
        if state not in STATES:
            raise ValueError(f"Unknown trial state at position {position}")
        outcome = load_json(outcome_text)
        expected_hash = _outcome_hash(trial_id, state, attempts, outcome)
        if expected_hash != stored_hash:
            raise ValueError(f"Outcome checksum failed at position {position}")
        if not isinstance(outcome, dict) or attempts < 1:
            raise ValueError(f"Invalid outcome at position {position}")
        if state == "completed" and (
            outcome.keys() != {"observed", "passed"}
            or type(outcome["passed"]) is not bool
            or int(outcome["passed"]) != passed
        ):
            raise ValueError(f"Pass flag does not match the outcome at position {position}")
        if state == "failed" and (
            outcome.keys() != {"error"}
            or not isinstance(outcome["error"], str)
            or passed is not None
        ):
            raise ValueError(f"Invalid failure record at position {position}")
        if recompute:
            trial = Trial(position, trial_id, configuration, sample)
            if (state, outcome, passed) != _evaluate(plan, trial):
                raise ValueError(f"Recomputed trial differs at position {position}")
        return outcome

    def _read_cohort(self, plan, selector, *, recompute=False):
        """Read and verify a configuration within the caller's read transaction."""
        configuration, positions = plan.select_configuration(selector)
        cursor = self.connection.cursor()
        cursor.row_factory = None
        rows = cursor.execute(
            "SELECT position, id, configuration, sample_id, state, attempts, "
            "outcome, outcome_hash, passed FROM trials "
            "WHERE position >= ? AND position < ? ORDER BY position",
            (positions.start, positions.stop),
        )
        outcomes = {}
        for row, position in zip_longest(rows, positions):
            if row is None or position is None:
                raise ValueError("Trial count does not match the selected configuration")
            (
                row_position,
                row_id,
                row_configuration,
                row_sample_id,
                state,
                attempts,
                outcome_text,
                outcome_hash,
                passed,
            ) = row
            if row_position != position:
                raise ValueError("Trial count does not match the selected configuration")
            trial = plan.trial_at(position)
            if (
                row_id,
                row_configuration,
                row_sample_id,
                row_position,
            ) != (
                trial.id,
                configuration_text(trial.configuration),
                trial.sample.id,
                trial.position,
            ):
                raise ValueError(
                    f"Stored trial at position {row_position} does not match the plan"
                )
            outcome = self._verify_trial_record(
                plan,
                trial.id,
                position,
                state,
                attempts,
                outcome_text,
                outcome_hash,
                passed,
                trial.configuration,
                trial.sample,
                recompute=recompute,
            )
            outcomes[trial.sample.id] = (state, outcome)
        return configuration, outcomes
