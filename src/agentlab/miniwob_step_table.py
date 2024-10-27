"""Export verified MiniWoB actions and their observation chains."""

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .miniwob import _RUN_BYTES, MiniWoBSuite
from .miniwob_case_table import _table_source
from .model import fingerprint, json_text

_FORMAT = "agentlab.miniwob-step.v1"
_MAX_BYTES = 2 * _RUN_BYTES


def _transitions(cases, records, bindings):
    for case in cases:
        episode = records.get(case.identifier)
        if episode is None or not episode["steps"]:
            continue
        previous = fingerprint(episode["initial"])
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
            yield row
            previous = identifier


def _emit(suite, trace, case_id, allow_partial, write):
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
    digest = sha256()
    rows, encoded_bytes = 0, 0
    for row in _transitions(cases, records, bindings):
        line = json_text(row).encode("ascii") + b"\n"
        encoded_bytes += len(line)
        if encoded_bytes > _MAX_BYTES:
            raise ValueError("MiniWoB step table exceeds its byte budget")
        write(line)
        digest.update(line)
        rows += 1
    recorded = [records[case.identifier] for case in cases if case.identifier in records]
    return {
        **bindings,
        "selected_case_id": case_id,
        "planned_cases": len(cases),
        "recorded_cases": len(recorded),
        "cases_without_actions": sum(not episode["steps"] for episode in recorded),
        "rows": rows,
        "sha256": digest.hexdigest(),
    }


def write_miniwob_steps(
    suite: MiniWoBSuite, trace: dict, path: Path, *, case_id=None, allow_partial=False
) -> dict:
    """Write one canonical JSON Lines record for each verified action."""
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(
            "wb", dir=path.parent, prefix=".miniwob-steps-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            receipt = _emit(suite, trace, case_id, allow_partial, stream.write)
        temporary.replace(path)
        return receipt
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def verify_miniwob_steps(
    suite: MiniWoBSuite, trace: dict, path: Path, *, case_id=None, allow_partial=False
) -> dict:
    """Verify every saved action row against the source trace in order."""
    with Path(path).open("rb") as stream:

        def match(expected):
            if stream.read(len(expected)) != expected:
                raise ValueError("MiniWoB step table differs from recomputed evidence")

        receipt = _emit(suite, trace, case_id, allow_partial, match)
        if stream.read(1):
            raise ValueError("MiniWoB step table has unexpected trailing data")
    return receipt
