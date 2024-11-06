"""Distribute official MiniWoB cases and converge their verified traces."""

from collections.abc import Iterable
from dataclasses import replace

from .browser_store import _validate_shard
from .miniwob import (
    _MAX_CASES,
    _RUN_BYTES,
    MiniWoBSuite,
    _report,
    _suite_with_episodes,
    replay_miniwob,
)
from .model import json_text


def _validate_miniwob_shard(suite, shard):
    index, count = _validate_shard(shard)
    if count > len(suite.cases):
        raise ValueError("MiniWoB shard count exceeds the number of planned cases")
    return index, count


def partition_miniwob_suite(suite: MiniWoBSuite, shard: tuple[int, int]) -> MiniWoBSuite:
    """Select a nonempty positional shard without changing its case contracts.

    Args:
        suite: Original suite to distribute.
        shard: Zero-based index and total shard count bounded by the suite size.

    Returns:
        A regular MiniWoB suite with the selected cases in canonical order.
    """
    normalized = MiniWoBSuite.from_dict(suite.to_dict())
    index, count = _validate_miniwob_shard(normalized, shard)
    return replace(normalized, cases=normalized.cases[index::count])


def merge_miniwob_traces(
    suite: MiniWoBSuite, fragments: Iterable[dict], *, allow_partial=False
) -> dict:
    """Assemble compatible fragments into a regular MiniWoB trace.

    Args:
        suite: Original manifest that fixes every case, seed, and policy.
        fragments: Decoded traces from subsets of the suite under one runtime.
        allow_partial: Allow the union of recorded cases from an unfinished suite.

    Returns:
        The canonical trace for the recorded cases, including recomputed metrics.

    Raises:
        ValueError: A fragment is missing, invalid, incompatible, or contradicts another.
    """
    if type(allow_partial) is not bool:
        raise ValueError("MiniWoB partial merge selection must be boolean")
    suite = MiniWoBSuite.from_dict(suite.to_dict())
    planned = tuple(case.identifier for case in suite.cases)
    runtime, records, evidence_bytes = None, {}, 0
    for number, trace in enumerate(fragments, 1):
        if number > 2 * _MAX_CASES:
            raise ValueError("MiniWoB trace merge has too many fragments")
        replay_miniwob(suite, trace, allow_partial=True)
        if runtime is None:
            runtime = trace["runtime"]
        elif trace["runtime"] != runtime:
            raise ValueError("MiniWoB fragments must share the recorded runtime")
        for episode in trace["episodes"]:
            identifier = episode["id"]
            canonical = json_text(episode)
            if identifier in records:
                if json_text(records[identifier]) != canonical:
                    raise ValueError(f"MiniWoB fragments conflict for case {identifier!r}")
                continue
            evidence_bytes += len(canonical)
            if evidence_bytes >= _RUN_BYTES:
                raise ValueError("MiniWoB merged trace exceeds its byte budget")
            records[identifier] = episode
    if not allow_partial and len(records) != len(planned):
        missing = ", ".join(identifier for identifier in planned if identifier not in records)
        raise ValueError(f"MiniWoB fragments are missing planned cases: {missing}")
    episodes = [records[identifier] for identifier in planned if identifier in records]
    target = _suite_with_episodes(suite, episodes) if allow_partial else suite
    merged = _report(target, runtime, episodes)
    if len(json_text(merged)) + 1 > _RUN_BYTES:
        raise ValueError("MiniWoB merged trace exceeds its byte budget")
    return merged
