"""Local wall-clock observations bound to verified queue outcomes."""

from collections import defaultdict

from .model import fingerprint

_TIMING_SCHEMA = """CREATE TABLE case_timings (
    position INTEGER NOT NULL REFERENCES cases(position),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    event_id TEXT NOT NULL,
    elapsed_us INTEGER NOT NULL CHECK (typeof(elapsed_us) = 'integer' AND elapsed_us >= 0),
    timing_id TEXT NOT NULL,
    PRIMARY KEY (position, attempt)
) WITHOUT ROWID"""


def _timing_id(position, attempt, event_id, elapsed_us):
    return fingerprint(
        {"position": position, "attempt": attempt, "event_id": event_id, "elapsed_us": elapsed_us}
    )


def _save_timing(connection, position, attempt, event_id, elapsed_us):
    connection.execute(
        "INSERT INTO case_timings VALUES (?, ?, ?, ?, ?)",
        (
            position,
            attempt,
            event_id,
            elapsed_us,
            _timing_id(position, attempt, event_id, elapsed_us),
        ),
    )


def _read_timings(connection):
    rows = connection.execute(
        "SELECT t.position, t.attempt, t.event_id, t.elapsed_us, t.timing_id, failed.kind, "
        "CASE WHEN failed.failure_id IS NOT NULL THEN failed.failure_id "
        "WHEN t.attempt = 1 + (SELECT COUNT(*) FROM case_failures WHERE position = t.position) "
        "THEN cases.evidence_id END "
        "FROM case_timings AS t LEFT JOIN cases USING (position) "
        "LEFT JOIN case_failures AS failed ON failed.position = t.position "
        "AND failed.attempt = t.attempt ORDER BY t.position, t.attempt"
    )
    records = []
    for position, attempt, event_id, elapsed_us, timing_id, failure, expected in rows:
        if (
            expected is None
            or event_id != expected
            or type(elapsed_us) is not int
            or elapsed_us < 0
            or timing_id != _timing_id(position, attempt, event_id, elapsed_us)
        ):
            raise ValueError("BrowserGym store timing disagrees with its execution outcome")
        records.append(
            {
                "position": position,
                "attempt": attempt,
                "event_id": event_id,
                "elapsed_us": elapsed_us,
                "timing_id": timing_id,
                "failure_kind": failure,
            }
        )
    return records


def _elapsed_summary(recorded, measurements):
    ordered = sorted(measurements)
    count = len(ordered)
    return {
        "recorded": recorded,
        "measured": count,
        "without_timing": recorded - count,
        "total_us": sum(ordered),
        "min_us": ordered[0] if count else None,
        "p50_us": ordered[(50 * count - 1) // 100] if count else None,
        "p95_us": ordered[(95 * count - 1) // 100] if count else None,
        "max_us": ordered[-1] if count else None,
    }


def _summarize_cases(positions, cases, completed, failures, by_position):
    elapsed = {"completed": [], "failed": []}
    completed_count = failure_count = 0
    for position in positions:
        completed_count += cases[position].case_id in completed
        failure_count += failures.get(position, {}).get("attempt", 0)
        for row in by_position[position]:
            result = "completed" if row["failure_kind"] is None else "failed"
            elapsed[result].append(row["elapsed_us"])
    return {
        "planned_cases": len(positions),
        "completed": _elapsed_summary(completed_count, elapsed["completed"]),
        "failed": _elapsed_summary(failure_count, elapsed["failed"]),
    }


def _execution_report(snapshot, shard, completed, failures, timings, details):
    index, count = shard
    cases = snapshot.suite.cases
    positions = range(index, len(cases), count)
    by_position = defaultdict(list)
    for row in timings:
        by_position[row["position"]].append(row)
    by_task = defaultdict(list)
    for position in positions:
        by_task[cases[position].task_id].append(position)
    report = {
        "schema_version": 1,
        "workload_id": snapshot.workload_id,
        "suite_id": snapshot.suite.id,
        "runtime": snapshot.runtime,
        "shard": {"index": index, "count": count},
        "totals": _summarize_cases(positions, cases, completed, failures, by_position),
        "tasks": {
            task: _summarize_cases(selected, cases, completed, failures, by_position)
            for task, selected in sorted(by_task.items())
        },
    }
    if details:
        report["attempts"] = [
            {"case_id": cases[position].case_id, "seed": cases[position].seed, **row}
            for position in positions
            for row in by_position[position]
        ]
    return {**report, "report_id": fingerprint(report)}
