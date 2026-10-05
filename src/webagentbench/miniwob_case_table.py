"""Export official MiniWoB outcomes for offline case-level analysis."""

from hashlib import sha256
from pathlib import Path

from .browser import _MAX_FILE_BYTES, _bounded_read
from .browsergym import _write_archive_bytes
from .miniwob import MiniWoBSuite, _episode_outcome, replay_miniwob
from .model import fingerprint, json_text

_FORMAT = "webagentbench.miniwob-case.v1"


def _case_result(case, episode):
    if episode is not None:
        return {**_episode_outcome(episode), "reward": episode["reward"]}
    return {
        "case_id": case.identifier,
        "reset_id": None,
        "completed_actions": None,
        "raw_reward": None,
        "reward": None,
        "status": "pending",
        "reason": None,
    }


def _table_source(suite, trace, allow_partial):
    if not isinstance(suite, MiniWoBSuite):
        raise ValueError("MiniWoB table export requires the planned suite")
    suite = MiniWoBSuite.from_dict(suite.to_dict())
    verified = replay_miniwob(suite, trace, allow_partial=allow_partial)
    bindings = {
        "planned_suite_id": suite.id,
        "recorded_suite_id": verified["suite_id"],
        "run_id": verified["run_id"],
        "asset_set_id": fingerprint(trace["assets"]),
    }
    records = {episode["id"]: episode for episode in trace["episodes"]}
    return suite, bindings, records


def _table(suite, trace, allow_partial):
    suite, source, records = _table_source(suite, trace, allow_partial)
    bindings = {"format": _FORMAT, **source}
    lines = []
    for case in suite.cases:
        contract = case.to_dict()
        row = {
            **bindings,
            "task": case.task,
            "seed": case.seed,
            "max_actions": case.max_actions,
            "timeout_ms": case.timeout_ms,
            "policy_type": contract["policy"]["type"],
            "case_contract_id": fingerprint(contract),
            **_case_result(case, records.get(case.identifier)),
        }
        lines.append(json_text(row))
    body = ("\n".join(lines) + "\n").encode("ascii")
    receipt = {
        **bindings,
        "rows": len(lines),
        "recorded": len(records),
        "pending": len(lines) - len(records),
        "sha256": sha256(body).hexdigest(),
    }
    return body, receipt


def write_miniwob_cases(
    suite: MiniWoBSuite, trace: dict, path: Path, *, allow_partial=False
) -> dict:
    """Write one canonical JSON Lines record for each planned MiniWoB case."""
    body, receipt = _table(suite, trace, allow_partial)
    _write_archive_bytes(Path(path), body, _MAX_FILE_BYTES, "MiniWoB case table")
    return receipt


def verify_miniwob_cases(
    suite: MiniWoBSuite, trace: dict, path: Path, *, allow_partial=False
) -> dict:
    """Rebuild a case table and verify its exact bytes against the source trace."""
    body, receipt = _table(suite, trace, allow_partial)
    if _bounded_read(Path(path), _MAX_FILE_BYTES) != body:
        raise ValueError("MiniWoB case table differs from recomputed evidence")
    return receipt
