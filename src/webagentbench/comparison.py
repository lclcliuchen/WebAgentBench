"""Paired evaluation of verified configurations on a shared dataset."""

from pathlib import Path

from .model import fingerprint
from .store import STATES, ExperimentStore


def _summary(plan, configuration, outcomes):
    summary = {
        "name": plan.name,
        "plan_id": plan.id,
        "configuration": configuration,
        "passed": 0,
        **dict.fromkeys(STATES, 0),
    }
    for state, outcome in outcomes.values():
        summary[state] += 1
        if state == "completed":
            summary["passed"] += outcome["passed"]
    return summary


def compare_experiments(
    baseline,
    candidate,
    *,
    baseline_config=None,
    candidate_config=None,
    details=False,
    recompute=False,
    max_regressions=None,
):
    """Compare two configurations after validating their plans and selected trials.

    Each store is opened read-only and read in a consistent transaction. When
    both paths refer to the same store, the two configurations share a snapshot.

    Args:
        baseline: Path to the baseline experiment database.
        candidate: Path to the candidate experiment database.
        baseline_config: Configuration selector for the baseline store.
        candidate_config: Configuration selector for the candidate store.
        details: Include changed results and the states of unpaired samples.
        recompute: Recompute completed results when checking the saved trials.
        max_regressions: Require complete pairs and cap newly incorrect samples.

    Returns:
        Dataset identity, cohort summaries, and paired pass-rate results.

    Raises:
        ValueError: The plans differ or the regression limit is invalid.
    """
    if max_regressions is not None and (type(max_regressions) is not int or max_regressions < 0):
        raise ValueError("max_regressions must be a nonnegative integer")
    baseline, candidate = Path(baseline), Path(candidate)
    with ExperimentStore(baseline, readonly=True) as before_store, before_store._transaction():
        before_plan = before_store.load_plan()
        before_config, before = before_store._read_cohort(
            before_plan,
            baseline_config,
            recompute=recompute,
        )
        if baseline.samefile(candidate):
            after_plan = before_plan
            after_config, after = before_store._read_cohort(
                after_plan,
                candidate_config,
                recompute=recompute,
            )
        else:
            with (
                ExperimentStore(candidate, readonly=True) as after_store,
                after_store._transaction(),
            ):
                after_plan = after_store.load_plan()
                after_config, after = after_store._read_cohort(
                    after_plan,
                    candidate_config,
                    recompute=recompute,
                )

    if before_plan.evaluator != after_plan.evaluator:
        raise ValueError("The baseline and candidate must use the same evaluator")
    before_samples = {sample.id: sample.to_dict() for sample in before_plan.samples}
    after_samples = {sample.id: sample.to_dict() for sample in after_plan.samples}
    if before_samples != after_samples:
        raise ValueError(
            "The baseline and candidate must contain the same sample IDs and definitions"
        )

    counts = dict.fromkeys(("improved", "regressed", "both_passed", "both_incorrect"), 0)
    changes = []
    unpaired = []
    for sample_id in sorted(before_samples):
        before_state, before_result = before[sample_id]
        after_state, after_result = after[sample_id]
        if before_state != "completed" or after_state != "completed":
            if details:
                unpaired.append(
                    {
                        "sample_id": sample_id,
                        "baseline_state": before_state,
                        "candidate_state": after_state,
                    }
                )
            continue
        before_passed, after_passed = before_result["passed"], after_result["passed"]
        if before_passed == after_passed:
            counts["both_passed" if before_passed else "both_incorrect"] += 1
            continue
        direction = "improved" if after_passed else "regressed"
        counts[direction] += 1
        if details:
            changes.append(
                {
                    "sample_id": sample_id,
                    "direction": direction,
                    "baseline_observed": before_result["observed"],
                    "candidate_observed": after_result["observed"],
                }
            )

    completed = sum(counts.values())
    paired = {
        **counts,
        "completed": completed,
        "unpaired": len(before_samples) - completed,
        "baseline_pass_rate": None,
        "candidate_pass_rate": None,
        "pass_rate_delta": None,
    }
    if completed:
        paired.update(
            {
                "baseline_pass_rate": (counts["both_passed"] + counts["regressed"]) / completed,
                "candidate_pass_rate": (counts["both_passed"] + counts["improved"]) / completed,
                "pass_rate_delta": (counts["improved"] - counts["regressed"]) / completed,
            }
        )
    report = {
        "dataset_id": fingerprint(before_samples),
        "evaluator": before_plan.evaluator,
        "sample_count": len(before_samples),
        "baseline": _summary(before_plan, before_config, before),
        "candidate": _summary(after_plan, after_config, after),
        "paired": paired,
        "recomputed": recompute,
    }
    if details:
        report["changes"] = changes
        report["unpaired_samples"] = unpaired
    if max_regressions is not None:
        report["regression_check"] = {
            "max_regressions": max_regressions,
            "passed": paired["unpaired"] == 0 and counts["regressed"] <= max_regressions,
        }
    return report
