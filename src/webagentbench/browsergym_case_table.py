"""Publish verified BrowserGym study case outcomes for offline analysis."""

from hashlib import sha256
from pathlib import Path

from .browser import _MAX_FILE_BYTES, _bounded_read
from .browsergym import BrowserGymTrace, _write_archive_bytes
from .browsergym_inference import _cohort
from .browsergym_study import BrowserGymStudy, _checked_study_source, _scheduled_id
from .model import json_text

_FORMAT = "webagentbench.browsergym-study-case.v1"


def _table(study, trace):
    study, verified, records, _ = _checked_study_source(study, trace)
    bindings = {"format": _FORMAT, "study_id": study.id, "schedule_trace_id": verified.id}
    rows = [
        {
            **bindings,
            "case_id": case["case_id"],
            "scheduled_case_id": _scheduled_id(bindings["study_id"], arm, case["case_id"]),
            "task_id": case["task_id"],
            "seed": case["seed"],
            "arm": arm,
            "baseline": arm == study.baseline,
            "reset_id": case["reset_ids"][arm],
            "common_cohort": not case["reset_mismatches"],
            "reset_mismatches": case["reset_mismatches"],
            "outcome": outcome,
        }
        for case in _cohort(study, verified, records)
        for arm, outcome in case["outcomes"].items()
    ]
    body = "".join(json_text(row) + "\n" for row in rows).encode("ascii")
    receipt = {
        **bindings,
        "rows": len(rows),
        "sha256": sha256(body).hexdigest(),
    }
    return body, receipt


def write_browsergym_study_cases(
    study: BrowserGymStudy, trace: BrowserGymTrace, path: Path
) -> dict:
    """Write one canonical JSON Lines record for every verified study case and arm."""
    data, receipt = _table(study, trace)
    _write_archive_bytes(Path(path), data, _MAX_FILE_BYTES, "BrowserGym study case table")
    return receipt


def verify_browsergym_study_cases(
    study: BrowserGymStudy, trace: BrowserGymTrace, path: Path
) -> dict:
    """Rebuild a case table and verify its binding and outcome bytes offline."""
    table, receipt = _table(study, trace)
    if _bounded_read(Path(path), _MAX_FILE_BYTES) != table:
        raise ValueError("BrowserGym study case table differs from recomputed evidence")
    return receipt
