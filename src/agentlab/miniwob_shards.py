"""Distribute official MiniWoB cases and converge their verified traces."""

from collections.abc import Iterable
from dataclasses import replace

from .browser_store import _validate_shard
from .miniwob import _MAX_CASES, _RUN_BYTES, MiniWoBSuite, _report, replay_miniwob
from .model import json_text


def partition_miniwob_suite(suite: MiniWoBSuite, shard: tuple[int, int]) -> MiniWoBSuite:
    """Select a nonempty positional shard without changing its case contracts.

    Args:
        suite: Original suite to distribute.
        shard: Zero-based shard index and total shard count.

    Returns:
        A regular MiniWoB suite with the selected cases in canonical order.

    Raises:
        ValueError: The index or count is invalid or would permit empty shards.
    """
    normalized = MiniWoBSuite.from_dict(suite.to_dict())
    index, count = _validate_shard(shard)
    if count > len(normalized.cases):
        raise ValueError("MiniWoB shard count exceeds the number of planned cases")
    return replace(normalized, cases=normalized.cases[index::count])


def _fragment_cases(trace, planned):
    episodes = trace.get("episodes") if isinstance(trace, dict) else None
    if not isinstance(episodes, list) or not 1 <= len(episodes) <= len(planned):
        raise ValueError("MiniWoB fragment requires a nonempty list of planned episodes")
    included = set()
    for episode in episodes:
        identifier = episode.get("id") if isinstance(episode, dict) else None
        if not isinstance(identifier, str) or identifier not in planned:
            raise ValueError("MiniWoB fragment contains an unknown case ID")
        if identifier in included:
            raise ValueError(f"MiniWoB fragment repeats case {identifier!r}")
        included.add(identifier)
    return tuple(case for identifier, case in planned.items() if identifier in included)


def _replay_fragment(suite, trace):
    planned = {case.identifier: case for case in suite.cases}
    subset = replace(suite, cases=_fragment_cases(trace, planned))
    replay_miniwob(subset, trace)


def merge_miniwob_traces(suite: MiniWoBSuite, fragments: Iterable[dict]) -> dict:
    """Assemble compatible fragments into a regular, complete MiniWoB trace.

    Args:
        suite: Original manifest that fixes every case, seed, and policy.
        fragments: Decoded traces from subsets of the suite under one runtime.

    Returns:
        The canonical trace for the original suite, including its recomputed metrics.

    Raises:
        ValueError: A fragment is missing, invalid, incompatible, or contradicts another.
    """
    suite = MiniWoBSuite.from_dict(suite.to_dict())
    planned = tuple(case.identifier for case in suite.cases)
    runtime, records, evidence_bytes = None, {}, 0
    for number, trace in enumerate(fragments, 1):
        if number > 2 * _MAX_CASES:
            raise ValueError("MiniWoB trace merge has too many fragments")
        _replay_fragment(suite, trace)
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
    if len(records) != len(planned):
        missing = ", ".join(identifier for identifier in planned if identifier not in records)
        raise ValueError(f"MiniWoB fragments are missing planned cases: {missing}")
    merged = _report(suite, runtime, [records[identifier] for identifier in planned])
    if len(json_text(merged)) + 1 > _RUN_BYTES:
        raise ValueError("MiniWoB merged trace exceeds its byte budget")
    return merged
