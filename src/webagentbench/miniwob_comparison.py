"""Compare verified official MiniWoB runs on matched observed resets."""

from collections import Counter, defaultdict
from fractions import Fraction

from ._miniwob_tasks import TASKS
from .browser_report import _binary_pair
from .browser_study_analysis import _confidence, _seed_direction
from .miniwob import MiniWoBSuite, _episode_outcome, replay_miniwob
from .model import fingerprint, json_text

_FORMAT = "webagentbench.miniwob-comparison.v1"
_CONTRACT = ("task", "seed", "max_actions", "timeout_ms")
_OUTCOMES = ("terminal_positive", "terminal_zero", "terminal_negative", "truncated")
_ARMS = ("baseline", "candidate")


def _snapshot(suite, trace, allow_partial):
    if not isinstance(suite, MiniWoBSuite):
        raise ValueError("MiniWoB comparison requires a suite for each trace")
    verified = MiniWoBSuite.from_dict(suite.to_dict())
    receipt = replay_miniwob(verified, trace, allow_partial=allow_partial)
    records = {episode["id"]: _episode_outcome(episode) for episode in trace["episodes"]}
    groups = defaultdict(dict)
    for case in verified.cases:
        key = tuple(getattr(case, field) for field in _CONTRACT)
        groups[key][case.identifier] = records.get(case.identifier)
    metadata = {
        "suite_id": verified.id,
        "suite_name": verified.name,
        "run_id": trace["run_id"],
        "asset_set_id": fingerprint(trace["assets"]),
        "runtime": dict(trace["runtime"]),
    }
    if allow_partial:
        metadata["recorded_suite_id"] = receipt["suite_id"]
    return metadata, groups


def _row(key, baseline=None, candidate=None, *, exclusion=None, allow_partial=False):
    baseline_id, before = baseline if baseline is not None else (None, None)
    candidate_id, after = candidate if candidate is not None else (None, None)
    row = {
        **dict(zip(_CONTRACT, key, strict=True)),
        "baseline": before,
        "candidate": after,
        "exclusion": exclusion,
    }
    if allow_partial:
        row["planned_case_ids"] = {"baseline": baseline_id, "candidate": candidate_id}
    return row


def _paired_row(key, baseline, candidate, same_runtime, allow_partial):
    _, before = baseline
    _, after = candidate
    pending = [arm for arm, outcome in zip(_ARMS, (before, after), strict=True) if outcome is None]
    if pending:
        exclusion = f"{pending[0]}_pending" if len(pending) == 1 else "both_pending"
    else:
        missing = [
            arm
            for arm, outcome in zip(_ARMS, (before, after), strict=True)
            if outcome["reset_id"] is None
        ]
        if missing:
            exclusion = (
                f"{missing[0]}_reset_unobserved" if len(missing) == 1 else "both_resets_unobserved"
            )
        elif not same_runtime:
            exclusion = "runtime_mismatch"
        elif before["reset_id"] != after["reset_id"]:
            exclusion = "reset_mismatch"
        else:
            exclusion = None
    return _row(key, baseline, candidate, exclusion=exclusion, allow_partial=allow_partial)


def _join(baseline, candidate, same_runtime, allow_partial):
    arms = (baseline, candidate)
    task_seeds = [{key[:2] for key in groups} for groups in arms]
    for key in sorted(baseline.keys() | candidate.keys()):
        left, right = (groups.get(key, {}).copy() for groups in arms)
        for identifier in sorted(left.keys() & right.keys()):
            yield _paired_row(
                key,
                (identifier, left.pop(identifier)),
                (identifier, right.pop(identifier)),
                same_runtime,
                allow_partial,
            )
        if len(left) == len(right) == 1:
            yield _paired_row(
                key,
                next(iter(left.items())),
                next(iter(right.items())),
                same_runtime,
                allow_partial,
            )
            continue
        ambiguous = bool(left and right)
        for side, entries in enumerate((left, right)):
            other = 1 - side
            if ambiguous:
                reason = "ambiguous_contract"
            elif key not in arms[other] and key[:2] in task_seeds[other]:
                reason = "budget_unmatched"
            else:
                reason = f"{_ARMS[side]}_only"
            for identifier in sorted(entries):
                yield _row(
                    key,
                    **{_ARMS[side]: (identifier, entries[identifier])},
                    exclusion=reason,
                    allow_partial=allow_partial,
                )


def _raw_reward(outcome):
    return Fraction(str(outcome["raw_reward"]))


def _arm_stats(outcomes):
    statuses = Counter(outcome["status"] for outcome in outcomes)
    observed = [_raw_reward(outcome) for outcome in outcomes if outcome["raw_reward"] is not None]
    raw_sum = sum(observed, Fraction())
    return {
        "cases": len(outcomes),
        "outcomes": {state: statuses[state] for state in _OUTCOMES},
        "end_reasons": dict(sorted(Counter(outcome["reason"] for outcome in outcomes).items())),
        "completed_actions": sum(outcome["completed_actions"] for outcome in outcomes),
        "raw_reward_cases": len(observed),
        "unobserved_raw_reward_cases": len(outcomes) - len(observed),
        "raw_reward_counts": {
            "negative": sum(reward < 0 for reward in observed),
            "zero": sum(reward == 0 for reward in observed),
            "partial_positive": sum(0 < reward < 1 for reward in observed),
            "full_positive": sum(reward == 1 for reward in observed),
        },
        "raw_reward_sum": float(raw_sum),
        "raw_reward_mean": float(raw_sum / len(observed)) if observed else None,
    }


def _paired_stats(pairs):
    raw = {arm: Fraction() for arm in _ARMS}
    actions, binary, transitions, direction = Counter(), Counter(), Counter(), Counter()
    for pair in pairs:
        left, right = (pair[arm] for arm in _ARMS)
        before, after = _raw_reward(left), _raw_reward(right)
        raw["baseline"] += before
        raw["candidate"] += after
        for arm in _ARMS:
            actions[arm] += pair[arm]["completed_actions"]
        states = left["status"], right["status"]
        transitions[states] += 1
        success = ["passed" if state == "terminal_positive" else "unsuccessful" for state in states]
        binary[_binary_pair(*success)] += 1
        direction["increased" if after > before else "decreased" if after < before else "tied"] += 1
    total = len(pairs)
    delta = raw["candidate"] - raw["baseline"]
    return {
        "cases": total,
        "raw_reward_sum": {arm: float(raw[arm]) for arm in _ARMS},
        "raw_reward_mean": {arm: float(raw[arm] / total) if total else None for arm in _ARMS},
        "mean_raw_reward_delta": float(delta / total) if total else None,
        "raw_reward_directions": {
            key: direction[key] for key in ("increased", "decreased", "tied")
        },
        "success_transitions": {
            key: binary[key]
            for key in ("both_passed", "both_unsuccessful", "improved", "regressed")
        },
        "outcome_transitions": [
            {"baseline": before, "candidate": after, "cases": count}
            for (before, after), count in sorted(transitions.items())
        ],
        "completed_actions": {arm: actions[arm] for arm in _ARMS},
        "completed_action_delta": actions["candidate"] - actions["baseline"],
    }


def _coverage(rows, pairs, allow_partial):
    coverage = {f"{arm}_cases": sum(row[arm] is not None for row in rows) for arm in _ARMS}
    if allow_partial:
        for arm in _ARMS:
            planned = sum(row["planned_case_ids"][arm] is not None for row in rows)
            coverage[f"{arm}_planned_cases"] = planned
            coverage[f"{arm}_pending_cases"] = planned - coverage[f"{arm}_cases"]
    return {
        **coverage,
        "matched_cases": len(pairs),
        **{f"{arm}_excluded_cases": coverage[f"{arm}_cases"] - len(pairs) for arm in _ARMS},
        "excluded_rows": len(rows) - len(pairs),
        "exclusion_reasons": dict(
            sorted(
                Counter(row["exclusion"] for row in rows if row["exclusion"] is not None).items()
            )
        ),
    }


def _summarize(rows, confidence, allow_partial):
    pairs = [row for row in rows if row["exclusion"] is None]
    seeds = defaultdict(list)
    for row in rows:
        seeds[row["seed"]].append(row)
    clusters, differences = [], []
    for seed, entries in sorted(seeds.items()):
        matched = [row for row in entries if row["exclusion"] is None]
        mean = None
        if matched:
            total = sum(
                _raw_reward(row["candidate"]) - _raw_reward(row["baseline"]) for row in matched
            )
            mean = total / len(matched)
            differences.append(mean)
        clusters.append(
            {
                "seed": seed,
                **_coverage(entries, matched, allow_partial),
                "mean_raw_reward_delta": float(mean) if mean is not None else None,
            }
        )
    return {
        "coverage": _coverage(rows, pairs, allow_partial),
        **{arm: _arm_stats([row[arm] for row in rows if row[arm] is not None]) for arm in _ARMS},
        "matched": _paired_stats(pairs),
        "seed_clusters": clusters,
        "measured_seed_clusters": len(differences),
        "seed_weighted_raw_reward_delta": (
            float(sum(differences) / len(differences)) if differences else None
        ),
        "seed_direction": _seed_direction(differences, confidence),
    }


def compare_miniwob_runs(
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    *,
    confidence: float = 0.95,
    details: bool = False,
    allow_partial: bool = False,
) -> dict:
    """Compare official outcomes and completed actions in two verified MiniWoB runs.

    Args:
        baseline_suite: Original suite for the baseline trace.
        baseline_trace: Recorded baseline goals, observations, and outcomes.
        candidate_suite: Original suite for the candidate trace.
        candidate_trace: Recorded candidate goals, observations, and outcomes.
        confidence: Confidence level for the interval on non-tied seed directions.
        details: Include per-case matches and exclusions.
        allow_partial: Pair planned cases and compare the jointly recorded outcomes.

    Returns:
        A reproducible comparison bound to both source runs.

    Raises:
        ValueError: An input suite, trace, or comparison option is invalid.
    """
    if type(details) is not bool:
        raise ValueError("MiniWoB comparison details must be boolean")
    if type(allow_partial) is not bool:
        raise ValueError("MiniWoB partial comparison selection must be boolean")
    confidence = _confidence(confidence)
    baseline, before = _snapshot(baseline_suite, baseline_trace, allow_partial)
    candidate, after = _snapshot(candidate_suite, candidate_trace, allow_partial)
    same_runtime = baseline["runtime"] == candidate["runtime"]
    rows = list(_join(before, after, same_runtime, allow_partial))
    tasks = defaultdict(list)
    for row in rows:
        tasks[row["task"]].append(row)
    report = {
        "format": _FORMAT,
        "miniwob_revision": baseline_trace["miniwob_revision"],
        "sources": {"baseline": baseline, "candidate": candidate},
        "runtime_match": same_runtime,
        "confidence": confidence,
        "details": details,
        "overall": _summarize(rows, confidence, allow_partial),
        "tasks": {
            task: {
                "official_class": TASKS[task].class_name,
                **_summarize(entries, confidence, allow_partial),
            }
            for task, entries in sorted(tasks.items())
        },
    }
    if allow_partial:
        report["allow_partial"] = True
    if details:
        report["cases"] = rows
    return {**report, "comparison_id": fingerprint(report)}


def verify_miniwob_comparison(
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    report: dict,
) -> dict:
    """Recompute a saved MiniWoB comparison against its source suite and traces.

    Args:
        baseline_suite: Original suite for the baseline trace.
        baseline_trace: Original baseline run record.
        candidate_suite: Original suite for the candidate trace.
        candidate_trace: Original candidate run record.
        report: Previously generated MiniWoB comparison.

    Returns:
        The verified comparison and matching source run identities.

    Raises:
        ValueError: A report or source trace differs from the recomputed evidence.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or not {"confidence", "details"} <= report.keys()
    ):
        raise ValueError("Expected a MiniWoB comparison with its original options")
    actual = compare_miniwob_runs(
        baseline_suite,
        baseline_trace,
        candidate_suite,
        candidate_trace,
        confidence=report["confidence"],
        details=report["details"],
        allow_partial=report.get("allow_partial", False),
    )
    if json_text(report) != json_text(actual):
        raise ValueError("MiniWoB comparison differs from recomputed evidence")
    return {
        "comparison_id": actual["comparison_id"],
        "baseline_run_id": actual["sources"]["baseline"]["run_id"],
        "candidate_run_id": actual["sources"]["candidate"]["run_id"],
    }
