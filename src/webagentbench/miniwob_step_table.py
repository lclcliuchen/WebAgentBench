"""Export verified MiniWoB actions and their observation chains."""

from pathlib import Path

from .jsonl_table import _emit_jsonl, _verify_jsonl, _write_jsonl
from .miniwob import _RUN_BYTES, MiniWoBSuite
from .miniwob_case_table import _table_source
from .miniwob_decisions import _recorded_selection
from .model import fingerprint

_FORMAT = "webagentbench.miniwob-step.v1"
_LABEL = "MiniWoB step table"
_MAX_BYTES = 2 * _RUN_BYTES


def _transitions(cases, records, bindings, include_decisions):
    for case in cases:
        episode = records.get(case.identifier)
        if episode is None or not episode["steps"]:
            continue
        before = episode["initial"]
        previous = fingerprint(before)
        for index, step in enumerate(episode["steps"]):
            after = step["after"]
            identifier = fingerprint(after)
            row = {
                **bindings,
                "case_id": case.identifier,
                "task": case.task,
                "seed": case.seed,
                "step": index,
                "action": step["action"],
                "previous_observation_id": previous,
                "observation_id": identifier,
                "observation": after,
                "reason": episode["reason"] if index + 1 == len(episode["steps"]) else None,
            }
            if index == 0:
                row.update(goal=episode["goal"], initial=episode["initial"])
            if include_decisions:
                row["decision"] = _recorded_selection(case, before, index)
            yield row
            before, previous = after, identifier


def _emit(suite, trace, case_id, allow_partial, include_decisions, write):
    if type(include_decisions) is not bool:
        raise ValueError("MiniWoB step-table decision selection must be boolean")
    suite, source, records = _table_source(suite, trace, allow_partial)
    cases = (
        suite.cases
        if case_id is None
        else tuple(case for case in suite.cases if case.identifier == case_id)
    )
    if not cases:
        raise ValueError(f"MiniWoB suite has no planned case {case_id!r}")
    bindings = {"format": _FORMAT, **source}
    if case_id is not None:
        bindings["selected_case_id"] = case_id
    receipt = _emit_jsonl(
        _transitions(cases, records, bindings, include_decisions), write, _MAX_BYTES, _LABEL
    )
    recorded = [records[case.identifier] for case in cases if case.identifier in records]
    summary = {
        **bindings,
        "selected_case_id": case_id,
        "planned_cases": len(cases),
        "recorded_cases": len(recorded),
        "cases_without_actions": sum(not episode["steps"] for episode in recorded),
        **receipt,
    }
    if include_decisions:
        summary["include_decisions"] = True
    return summary


def write_miniwob_steps(
    suite: MiniWoBSuite,
    trace: dict,
    path: Path,
    *,
    case_id=None,
    allow_partial=False,
    include_decisions=False,
) -> dict:
    """Write one canonical JSON Lines record for each verified action."""
    return _write_jsonl(
        path,
        ".miniwob-steps-",
        lambda write: _emit(suite, trace, case_id, allow_partial, include_decisions, write),
    )


def verify_miniwob_steps(
    suite: MiniWoBSuite,
    trace: dict,
    path: Path,
    *,
    case_id=None,
    allow_partial=False,
    include_decisions=False,
) -> dict:
    """Verify every saved action row against the source trace in order."""
    return _verify_jsonl(
        path,
        _LABEL,
        lambda write: _emit(suite, trace, case_id, allow_partial, include_decisions, write),
    )
