"""Compare verified BrowserGym traces on identical seeded task resets."""

from collections import Counter, defaultdict
from fractions import Fraction

from .browser_report import _binary_pair
from .browser_study_analysis import _confidence, _seed_direction
from .browsergym import BrowserGymTrace, _validated_evidence
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-comparison.v1"
_ENVIRONMENT_FIELDS = ("dataset_id", "plan_id", "viewport", "runtime")


def _case_contract(case):
    return {
        name: value for name, value in case.to_dict().items() if name not in {"script", "policy"}
    }


def _snapshot(trace):
    if not isinstance(trace, BrowserGymTrace):
        raise ValueError("BrowserGym comparison requires two trace archives")
    verified = _validated_evidence(trace)
    report = verified.to_dict()
    entries = dict(
        zip((case.case_id for case in verified.suite.cases), report["cases"], strict=True)
    )
    contracts = {case.case_id: _case_contract(case) for case in verified.suite.cases}
    return report, entries, contracts, {case.id: case for case in verified.dataset.cases}


def _outcome(case, expected):
    if case is None:
        return None
    steps = case["steps"]
    final = steps[-1] if steps else None
    observation = final["observation"] if final else case["reset"]
    answer = observation["answer"]
    return {
        "end": case["end"],
        "actions": len(steps),
        "reward": final["reward"] if final else 0.0,
        "terminated": final["terminated"] if final else False,
        "truncated": final["truncated"] if final else False,
        "status": observation["status"],
        "dataset_grade": expected.score(answer) if answer is not None else None,
    }


def _compare_cases(before, after, previous_contracts, next_contracts, expected):
    for identifier in sorted(before.keys() | after.keys()):
        left, right = before.get(identifier), after.get(identifier)
        mismatch = None
        if left is None:
            mismatch = "baseline_unplanned"
        elif right is None:
            mismatch = "candidate_unplanned"
        elif previous_contracts[identifier] != next_contracts[identifier]:
            mismatch = "case_contract_changed"
        elif json_text(left["reset"]) != json_text(right["reset"]):
            mismatch = "reset_changed"
        old_contract = previous_contracts.get(identifier)
        new_contract = next_contracts.get(identifier)
        yield {
            "case_id": identifier,
            "task_id": (old_contract or new_contract)["task_id"],
            "seed": (left or right)["seed"],
            "baseline": _outcome(left, expected[old_contract["task_id"]]) if left else None,
            "candidate": _outcome(right, expected[new_contract["task_id"]]) if right else None,
            "exclusion": mismatch,
        }


def _paired_traces(baseline, candidate):
    previous, before, previous_contracts, expected = _snapshot(baseline)
    current, after, next_contracts, _ = _snapshot(candidate)
    for field in _ENVIRONMENT_FIELDS:
        if previous[field] != current[field]:
            raise ValueError(f"BrowserGym comparison requires matching {field} values")
    rows = list(_compare_cases(before, after, previous_contracts, next_contracts, expected))
    return previous, current, before, after, rows


def _effect(value):
    if value is None:
        return None
    return {"delta": float(value), "delta_exact": [value.numerator, value.denominator]}


def _passed(outcome):
    return outcome["reward"] == 1.0 and outcome["terminated"]


def _matched_stats(rows, confidence):
    pairs, graded_pairs = Counter(), Counter()
    stops = {"baseline": Counter(), "candidate": Counter()}
    all_action_deltas, success_deltas = [], []
    by_seed = defaultdict(list)
    for row in rows:
        left, right = row["baseline"], row["candidate"]
        old_success, new_success = _passed(left), _passed(right)
        pair = _binary_pair(
            "passed" if old_success else "unsuccessful", "passed" if new_success else "unsuccessful"
        )
        pairs[pair] += 1
        graded_pairs[_binary_pair(left["dataset_grade"], right["dataset_grade"])] += 1
        by_seed[row["seed"]].append(int(new_success) - int(old_success))
        stops["baseline"][left["end"]] += 1
        stops["candidate"][right["end"]] += 1
        delta = right["actions"] - left["actions"]
        all_action_deltas.append(delta)
        if old_success and new_success:
            success_deltas.append(delta)

    deltas = [Fraction(sum(values), len(values)) for _, values in sorted(by_seed.items())]
    changed = pairs["improved"] - pairs["regressed"]
    graded_change = graded_pairs["improved"] - graded_pairs["regressed"]
    transitions = ("both_passed", "both_unsuccessful", "improved", "regressed")
    return {
        "pairs": len(rows),
        "seeds": len(deltas),
        "transitions": {name: pairs[name] for name in transitions},
        "dataset_transitions": {name: graded_pairs[name] for name in transitions},
        "end_reasons": {arm: dict(sorted(counter.items())) for arm, counter in stops.items()},
        "case_weighted_pass_delta": _effect(Fraction(changed, len(rows)) if rows else None),
        "dataset_pass_delta": _effect(Fraction(graded_change, len(rows)) if rows else None),
        "seed_weighted_pass_delta": _effect(
            sum(deltas, Fraction()) / len(deltas) if deltas else None
        ),
        "seed_direction": _seed_direction(deltas, confidence),
        "mean_action_delta": _effect(
            Fraction(sum(all_action_deltas), len(all_action_deltas)) if all_action_deltas else None
        ),
        "mean_action_delta_both_passed": _effect(
            Fraction(sum(success_deltas), len(success_deltas)) if success_deltas else None
        ),
    }


def compare_browsergym_traces(
    baseline: BrowserGymTrace,
    candidate: BrowserGymTrace,
    *,
    confidence: float = 0.95,
    details: bool = False,
) -> dict:
    """Measure paired outcome and action changes on verified BrowserGym evidence.

    Args:
        baseline: Reference BrowserGym trace with sealed fixtures and observations.
        candidate: Candidate BrowserGym trace running the same dataset and plan.
        confidence: Confidence for the exact interval on non-tied seed directions.
        details: Include each case outcome and any exclusion reason.

    Returns:
        A reproducible comparison of the same case contracts and reset states.

    Raises:
        ValueError: A trace, comparison option, or shared runtime contract is invalid.
    """
    if type(details) is not bool:
        raise ValueError("BrowserGym comparison details must be boolean")
    confidence = _confidence(confidence)
    previous, current, before, after, all_rows = _paired_traces(baseline, candidate)
    matched = [row for row in all_rows if row["exclusion"] is None]
    tasks = defaultdict(list)
    for row in matched:
        tasks[row["task_id"]].append(row)
    exclusions = Counter(row["exclusion"] for row in all_rows if row["exclusion"] is not None)
    report = {
        "format": _FORMAT,
        "baseline_trace_id": previous["trace_id"],
        "candidate_trace_id": current["trace_id"],
        **{key: previous[key] for key in _ENVIRONMENT_FIELDS},
        "confidence": confidence,
        "details": details,
        "coverage": {
            "baseline_cases": len(before),
            "candidate_cases": len(after),
            "union_cases": len(all_rows),
            "matched_cases": len(matched),
            "exclusion_reasons": dict(sorted(exclusions.items())),
        },
        "matched": _matched_stats(matched, confidence),
        "tasks": {name: _matched_stats(rows, confidence) for name, rows in sorted(tasks.items())},
    }
    if details:
        report["cases"] = all_rows
    return {**report, "comparison_id": fingerprint(report)}


def verify_browsergym_comparison(
    baseline: BrowserGymTrace, candidate: BrowserGymTrace, report: dict
) -> dict:
    """Recompute a saved BrowserGym comparison against its two source traces.

    Args:
        baseline: Reference BrowserGym trace.
        candidate: Candidate BrowserGym trace.
        report: Previously generated comparison.

    Returns:
        The recomputed comparison and source trace identities.

    Raises:
        ValueError: The report or a source trace differs from verified evidence.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or not {"confidence", "details"} <= report.keys()
    ):
        raise ValueError("Expected a BrowserGym comparison with its original options")
    actual = compare_browsergym_traces(
        baseline, candidate, confidence=report["confidence"], details=report["details"]
    )
    if json_text(report) != json_text(actual):
        raise ValueError("BrowserGym comparison differs from recomputed evidence")
    return {
        key: actual[key] for key in ("comparison_id", "baseline_trace_id", "candidate_trace_id")
    }
