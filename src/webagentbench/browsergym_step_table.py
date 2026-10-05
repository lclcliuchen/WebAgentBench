"""Export each reset and typed transition from a verified BrowserGym archive."""

from itertools import chain
from pathlib import Path

from .browsergym import _MAX_ARCHIVE_BYTES, BrowserGymTrace, _validated_evidence
from .jsonl_table import _emit_jsonl, _verify_jsonl, _write_jsonl
from .model import fingerprint

_FORMAT = "webagentbench.browsergym-step.v1"
_LABEL = "BrowserGym step table"
_MAX_BYTES = 2 * _MAX_ARCHIVE_BYTES


def _frames(selected, bindings):
    for case, record in selected:
        actions = dict(case.actions)
        previous = None
        reset = {
            "action": None,
            "observation": record["reset"],
            "reward": None,
            "terminated": None,
            "truncated": None,
        }
        for index, frame in enumerate(chain((reset,), record["steps"])):
            identifier = fingerprint(frame["observation"])
            action_id = frame["action"]
            yield {
                **bindings,
                "case_id": case.case_id,
                "task_id": case.task_id,
                "seed": case.seed,
                "registration": case.registration,
                "goal": case.goal,
                "observation_index": index,
                "previous_observation_id": previous,
                "observation_id": identifier,
                "observation": frame["observation"],
                "action_id": action_id,
                "action": actions[action_id].to_dict() if action_id is not None else None,
                "decision": frame.get("decision"),
                "reward": frame["reward"],
                "terminated": frame["terminated"],
                "truncated": frame["truncated"],
                "end": record["end"] if index == len(record["steps"]) else None,
            }
            previous = identifier


def _emit(trace, case_id, write):
    if not isinstance(trace, BrowserGymTrace):
        raise ValueError("BrowserGym step export requires a verified trace archive")
    trace = _validated_evidence(trace)
    records = zip(trace.suite.cases, trace.to_dict()["cases"], strict=True)
    selected = [
        (case, record) for case, record in records if case_id is None or case.case_id == case_id
    ]
    if not selected:
        raise ValueError(f"BrowserGym trace has no recorded case {case_id!r}")
    bindings = {"format": _FORMAT, "trace_id": trace.id, "suite_id": trace.suite.id}
    receipt = _emit_jsonl(_frames(selected, bindings), write, _MAX_BYTES, _LABEL)
    return {
        **bindings,
        "selected_case_id": case_id,
        "reset_rows": len(selected),
        "transition_rows": receipt["rows"] - len(selected),
        **receipt,
    }


def write_browsergym_steps(
    trace: BrowserGymTrace, path: Path, *, case_id: str | None = None
) -> dict:
    """Write canonical step records for all cases or one named case."""
    return _write_jsonl(path, ".browsergym-steps-", lambda write: _emit(trace, case_id, write))


def verify_browsergym_steps(
    trace: BrowserGymTrace, path: Path, *, case_id: str | None = None
) -> dict:
    """Recompute and verify every step record against the original archive."""
    return _verify_jsonl(path, _LABEL, lambda write: _emit(trace, case_id, write))
