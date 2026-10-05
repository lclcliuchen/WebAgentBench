"""Verified cancel and requeue transitions for sealed local worker queues."""

from collections.abc import Callable
from dataclasses import dataclass
from sqlite3 import Connection

from .model import fingerprint

_CONTROL_SCHEMA = """CREATE TABLE case_controls (
    position INTEGER NOT NULL REFERENCES cases(position),
    sequence INTEGER NOT NULL CHECK (sequence >= 1),
    transition TEXT NOT NULL CHECK (transition IN ('cancelled', 'requeued')),
    control_id TEXT NOT NULL,
    PRIMARY KEY (position, sequence)
) WITHOUT ROWID"""
_ACTIVE_CONTROL = (
    "COALESCE((SELECT transition FROM case_controls WHERE case_controls.position = cases.position "
    "ORDER BY sequence DESC LIMIT 1), 'requeued') = 'requeued'"
)


def _control_id(job_id, sequence, transition, previous):
    return fingerprint(
        {"job_id": job_id, "sequence": sequence, "transition": transition, "previous": previous}
    )


@dataclass(frozen=True)
class _CaseControls:
    connection: Connection
    workload_id: str
    case_ids: tuple[str, ...]
    identify: Callable[[str, int, str], str]
    outcome_column: str
    label: str

    def __post_init__(self):
        if self.outcome_column not in ("evidence", "episode"):
            raise ValueError("Unsupported browser queue outcome column")

    def read(self, *, enabled):
        controls, occupied = {}, set()
        if not enabled:
            return controls
        for position, sequence, transition, checksum, busy in self.connection.execute(
            "SELECT case_controls.position, sequence, transition, control_id, "
            f"(cases.{self.outcome_column} IS NOT NULL OR token IS NOT NULL) "
            "FROM case_controls LEFT JOIN cases USING (position) "
            "LEFT JOIN worker_leases USING (position) ORDER BY case_controls.position, sequence"
        ):
            if type(position) is not int or not 0 <= position < len(self.case_ids):
                raise ValueError(f"{self.label} store job control refers to an unplanned case")
            job_id = self.identify(self.workload_id, position, self.case_ids[position])
            previous = controls.get(position)
            expected = (
                "requeued" if previous and previous["transition"] == "cancelled" else "cancelled"
            )
            if (
                type(sequence) is not int
                or sequence != (previous["sequence"] + 1 if previous else 1)
                or transition != expected
                or checksum
                != _control_id(
                    job_id, sequence, transition, previous["control_id"] if previous else None
                )
            ):
                raise ValueError(
                    f"{self.label} store job control disagrees with its sealed history"
                )
            controls[position] = {
                "sequence": sequence,
                "transition": transition,
                "control_id": checksum,
            }
            if busy:
                occupied.add(position)
        if any(controls[position]["transition"] == "cancelled" for position in occupied):
            raise ValueError(
                f"{self.label} store has a cancelled job with active or completed work"
            )
        return controls

    def change(self, job_id, transition, controls, upgrade):
        candidates = {
            self.identify(self.workload_id, position, case_id): position
            for position, case_id in enumerate(self.case_ids)
        }
        if not isinstance(job_id, str) or job_id not in candidates:
            raise ValueError(f"{self.label} job ID is not part of the sealed workload")
        position = candidates[job_id]
        completed = self.connection.execute(
            f"SELECT {self.outcome_column} IS NOT NULL FROM cases WHERE position = ?", (position,)
        ).fetchone()[0]
        if completed:
            raise ValueError(f"{self.label} job already has committed evidence")
        previous = controls.get(position)
        if transition == (previous["transition"] if previous else "requeued"):
            return False
        upgrade()
        sequence = previous["sequence"] + 1 if previous else 1
        checksum = _control_id(
            job_id, sequence, transition, previous["control_id"] if previous else None
        )
        self.connection.execute(
            "INSERT INTO case_controls VALUES (?, ?, ?, ?)",
            (position, sequence, transition, checksum),
        )
        if transition == "cancelled":
            self.connection.execute("DELETE FROM worker_leases WHERE position = ?", (position,))
        return True
