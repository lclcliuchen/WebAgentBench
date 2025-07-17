"""Verify timed MiniWoB episodes and worker failures against their sealed work."""

from collections import defaultdict

from .browsergym_execution import _elapsed_summary, _timing_id
from .miniwob import _episode_outcome
from .model import fingerprint

_WORKER_FAILURE_KINDS = ("deadline", "exited")
_TIMING_SCHEMA = """CREATE TABLE execution_timings (
    position INTEGER NOT NULL REFERENCES cases(position),
    attempt INTEGER NOT NULL CHECK (attempt > 0),
    failure_kind TEXT CHECK (failure_kind IN ('deadline', 'exited')),
    failure_recorded_at_ms INTEGER CHECK (
        typeof(failure_recorded_at_ms) = 'integer' AND failure_recorded_at_ms >= 0
        OR failure_recorded_at_ms IS NULL
    ),
    event_id TEXT NOT NULL,
    elapsed_us INTEGER NOT NULL CHECK (typeof(elapsed_us) = 'integer' AND elapsed_us >= 0),
    timing_id TEXT NOT NULL,
    CHECK ((failure_kind IS NULL) = (failure_recorded_at_ms IS NULL)),
    PRIMARY KEY (position, attempt)
) WITHOUT ROWID"""


def _worker_failure_id(runtime_id, position, failure):
    return fingerprint({"runtime_id": runtime_id, "position": position, "failure": failure})


def _save_timing(connection, position, attempt, event_id, elapsed_us, *, failure=None):
    kind, timestamp = (
        (None, None) if failure is None else (failure["kind"], failure["recorded_at_ms"])
    )
    connection.execute(
        "INSERT INTO execution_timings VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            position,
            attempt,
            kind,
            timestamp,
            event_id,
            elapsed_us,
            _timing_id(position, attempt, event_id, elapsed_us),
        ),
    )


def _expected_event(runtime, position, attempt, kind, timestamp, episode_id, failures):
    summary = failures.get(position, {})
    count = summary.get("count", 0)
    if kind is None:
        return episode_id if attempt == count + 1 and timestamp is None else None
    if kind not in _WORKER_FAILURE_KINDS or type(timestamp) is not int or timestamp < 0:
        return None
    failure = {"count": attempt, "kind": kind, "recorded_at_ms": timestamp}
    if attempt > count or (attempt == count and failure != summary):
        return None
    return _worker_failure_id(runtime, position, failure)


def _read_timings(connection, snapshot, failures):
    rows = connection.execute(
        "SELECT t.position, t.attempt, t.failure_kind, t.failure_recorded_at_ms, "
        "t.event_id, t.elapsed_us, t.timing_id, cases.episode_id "
        "FROM execution_timings AS t LEFT JOIN cases USING (position) "
        "ORDER BY t.position, t.attempt"
    )
    timings = []
    for position, attempt, kind, timestamp, event_id, elapsed, timing_id, episode_id in rows:
        if (
            type(position) is not int
            or not 0 <= position < len(snapshot.suite.cases)
            or type(attempt) is not int
            or attempt <= 0
            or snapshot.runtime_id is None
            or type(elapsed) is not int
            or elapsed < 0
        ):
            raise ValueError("MiniWoB timing has an invalid attempt or runtime")
        expected = _expected_event(
            snapshot.runtime_id, position, attempt, kind, timestamp, episode_id, failures
        )
        if (
            expected is None
            or event_id != expected
            or timing_id != _timing_id(position, attempt, event_id, elapsed)
        ):
            raise ValueError("MiniWoB timing differs from its recorded execution outcome")
        timings.append(
            {
                "position": position,
                "attempt": attempt,
                "failure_kind": kind,
                "failure_recorded_at_ms": timestamp,
                "event_id": event_id,
                "elapsed_us": elapsed,
                "timing_id": timing_id,
            }
        )
    return timings


def _summarize(positions, completed, failures, by_position):
    episode_times = []
    failure_times = []
    for position in positions:
        for row in by_position[position]:
            elapsed = episode_times if row["failure_kind"] is None else failure_times
            elapsed.append(row["elapsed_us"])
    return {
        "planned_cases": len(positions),
        "episodes": _elapsed_summary(
            sum(position in completed for position in positions), episode_times
        ),
        "worker_failures": _elapsed_summary(
            sum(failures.get(position, {}).get("count", 0) for position in positions), failure_times
        ),
    }


def _case_execution(position, case, records, failures, controls, timings):
    episode = records.get(case.identifier)
    failure = failures.get(position)
    control = controls.get(position)
    timed_retry = [row["elapsed_us"] for row in timings if row["failure_kind"] is not None]
    timed_completion = next((row for row in timings if row["failure_kind"] is None), None)
    completed = episode is not None
    cancelled = control is not None and control["transition"] == "cancelled"
    return {
        "position": position,
        "case_id": case.identifier,
        "task": case.task,
        "seed": case.seed,
        "state": "completed" if completed else "cancelled" if cancelled else "pending",
        "outcome": _episode_outcome(episode) if completed else None,
        "episode_fingerprint": fingerprint(episode) if completed else None,
        "completion_timing": timed_completion,
        "worker_failures": _elapsed_summary(failure["count"] if failure else 0, timed_retry),
        "last_worker_failure": failure,
        "last_control": control,
    }


def _execution_report(
    snapshot, shard, episodes, failures, controls, timings, details, include_cases
):
    cases = snapshot.suite.cases
    index, count = shard
    positions = range(index, len(cases), count)
    recorded = {episode["id"]: episode for episode in episodes}
    completed = {position for position in positions if cases[position].identifier in recorded}
    by_position, by_task = defaultdict(list), defaultdict(list)
    for row in timings:
        by_position[row["position"]].append(row)
    for position in positions:
        by_task[cases[position].task].append(position)
    report = {
        "schema_version": 1,
        "suite_id": snapshot.suite.id,
        "workload_id": snapshot.workload_id,
        "runtime": {**snapshot.packages, "chromium": snapshot.chromium},
        "shard": {"index": index, "count": count},
        "details": details,
        "totals": _summarize(positions, completed, failures, by_position),
        "tasks": {
            task: _summarize(selected, completed, failures, by_position)
            for task, selected in sorted(by_task.items())
        },
    }
    if details:
        report["attempts"] = [
            {
                "case_id": cases[position].identifier,
                "task": cases[position].task,
                "seed": cases[position].seed,
                **row,
            }
            for position in positions
            for row in by_position[position]
        ]
    if include_cases:
        report["cases"] = [
            _case_execution(
                position, cases[position], recorded, failures, controls, by_position[position]
            )
            for position in positions
        ]
    return {**report, "report_id": fingerprint(report)}
