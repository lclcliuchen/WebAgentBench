"""Export verified BrowserGym model exchanges and their native transitions."""

from hashlib import sha256
from pathlib import Path

from .browser import _MAX_FILE_BYTES, _bounded_read
from .browsergym import _write_archive_bytes
from .browsergym_model import BrowserGymModelRun, _validated_model_evidence
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-model-call.v1"


def _transition(step):
    if step is None:
        return None
    return {
        "observation_id": fingerprint(step["observation"]),
        "reward": step["reward"],
        "terminated": step["terminated"],
        "truncated": step["truncated"],
    }


def _call_row(call, case, trace, record):
    request = call.request
    before = (
        trace["reset"] if request.step == 0 else trace["steps"][request.step - 1]["observation"]
    )
    after = None if call.action_id is None else trace["steps"][request.step]
    return {
        "kind": "decision",
        "case_id": case.case_id,
        "task_id": case.task_id,
        "seed": case.seed,
        "call_index": request.call_index,
        "step": request.step,
        "observation_id": fingerprint(before),
        "request_id": request.id,
        "response_id": fingerprint(call.to_dict()["response"]),
        "input_image_id": None if request.image is None else request.image.id,
        "action_id": call.action_id,
        "transition": _transition(after),
        "usage": None if record is None or record.usage is None else record.usage.to_dict(),
    }


def _decision_rows(run, cases):
    inventory = {case["id"]: case for case in run.trace.to_dict()["cases"]}
    for call in run.calls:
        key = call.request.case_id
        if key in cases:
            record = None if run.usage is None else run.usage.records[call.request.call_index]
            yield _call_row(call, cases[key], inventory[key], record)


def _table(run, case_id):
    run = _validated_model_evidence(run)
    cases = {
        case.case_id: case
        for case in run.source_suite.cases
        if case_id is None or case.case_id == case_id
    }
    if not cases:
        raise ValueError(f"BrowserGym model run has no planned case {case_id!r}")
    bindings = {
        "format": _FORMAT,
        "model_run_id": run.id,
        "trace_id": run.trace.id,
        "source_suite_id": run.source_suite.id,
        "provider": {"id": run.provider_id, "model": run.model_id},
        "usage_captured": run.usage is not None,
        "selected_case_id": case_id,
    }
    rows = list(_decision_rows(run, cases))
    emitted = {row["case_id"] for row in rows}
    without_calls = [key for key in cases if key not in emitted]
    header = {
        "kind": "table",
        **bindings,
        "case_ids": list(cases),
        "case_stops": {key: stop for key, stop in run.stops if key in cases},
        "cases_without_calls": without_calls,
    }
    body = "".join(json_text(row) + "\n" for row in (header, *rows)).encode("ascii")
    return body, {
        **bindings,
        "planned_cases": len(cases),
        "cases_without_calls": without_calls,
        "rows": len(rows),
        "rows_with_usage": sum(row["usage"] is not None for row in rows),
        "sha256": sha256(body).hexdigest(),
    }


def write_browsergym_model_calls(
    run: BrowserGymModelRun, path: Path, *, case_id: str | None = None
) -> dict:
    """Write a canonical model decision table from the verified native archive."""
    body, receipt = _table(run, case_id)
    _write_archive_bytes(Path(path), body, _MAX_FILE_BYTES, "BrowserGym model call table")
    return receipt


def verify_browsergym_model_calls(
    run: BrowserGymModelRun, path: Path, *, case_id: str | None = None
) -> dict:
    """Rebuild the call table and verify its exact bytes against the source run."""
    body, receipt = _table(run, case_id)
    if _bounded_read(Path(path), _MAX_FILE_BYTES) != body:
        raise ValueError("BrowserGym model call table differs from recomputed evidence")
    return receipt
