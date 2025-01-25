"""Local wall-clock observations bound to verified queue outcomes."""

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
