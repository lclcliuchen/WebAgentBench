"""Estimate paired BrowserGym policy effects on a common reset cohort."""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import accumulate
from math import lcm

from .browser_study_analysis import _confidence, _holm_adjust, _seed_direction
from .browsergym import BrowserGymTrace
from .browsergym_comparison import _effect, _matched_stats, _outcome, _passed
from .browsergym_study import BrowserGymStudy, _checked_study_source, _recorded_cases
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-study-inference.v1"
_PAIRED_METHOD = {
    "cohort": "identical_native_reset_across_all_arms",
    "effect": "equal_weight_mean_of_paired_seed_success_differences",
    "paired_test": "two_sided_exact_seed_sign_flip",
    "multiplicity": "holm_step_down_over_declared_variants",
    "assumptions": "independent_seed_clusters_and_sign_symmetry_under_the_null",
}


def _signed_totals(weights):
    distribution = Counter({0: 1})
    for magnitude in weights:
        updated = Counter()
        for total, count in distribution.items():
            updated[total + magnitude] += count
            updated[total - magnitude] += count
        distribution = updated
    return distribution


def _sign_flip_p(differences):
    if not differences:
        return None
    observed = abs(sum(differences, Fraction()))
    if observed == 0:
        return Fraction(1)

    scale = lcm(*(value.denominator for value in differences))
    threshold = int(observed * scale)
    weights = [int(abs(value) * scale) for value in differences if value]
    half = len(weights) // 2
    left = _signed_totals(weights[:half])
    right = _signed_totals(weights[half:])
    totals, counts = zip(*sorted(right.items()), strict=True)
    cumulative = (0, *accumulate(counts))
    extreme = 0
    for total, multiplicity in left.items():
        below = cumulative[bisect_right(totals, -threshold - total)]
        above = cumulative[-1] - cumulative[bisect_left(totals, threshold - total)]
        extreme += multiplicity * (below + above)
    return Fraction(extreme, 1 << len(weights))


def _seed_effects(pairs):
    deltas = defaultdict(list)
    for row in pairs:
        deltas[row["seed"]].append(int(_passed(row["candidate"])) - int(_passed(row["baseline"])))
    return {seed: Fraction(sum(values), len(values)) for seed, values in sorted(deltas.items())}


def _cohort(study, trace, records):
    dataset = {case.id: case for case in trace.dataset.cases}
    rows = []
    for case, observed in _recorded_cases(study, records):
        resets = {arm: fingerprint(row["reset"]) for arm, row in observed.items()}
        rows.append(
            {
                "case_id": case.case_id,
                "task_id": case.task_id,
                "seed": case.seed,
                "reset_ids": resets,
                "reset_mismatches": [
                    arm for arm in resets if resets[arm] != resets[study.baseline]
                ],
                "outcomes": {
                    arm: _outcome(row, dataset[case.task_id]) for arm, row in observed.items()
                },
            }
        )
    return rows


def _comparison(rows, baseline, candidate, confidence, seed_groups=None):
    pairs = [
        {
            "seed": row["seed"],
            "baseline": row["outcomes"][baseline],
            "candidate": row["outcomes"][candidate],
        }
        for row in rows
    ]
    effects = _seed_effects(pairs)
    if seed_groups is None:
        values = tuple(effects.values())
    else:
        values = tuple(
            sum((effects[seed] for seed in seeds), Fraction()) / len(seeds) for seeds in seed_groups
        )
    probability = _sign_flip_p(values)
    result = {
        "matched": _matched_stats(pairs, confidence),
        "seed_effects": [
            {"seed": seed, "delta_exact": [value.numerator, value.denominator]}
            for seed, value in effects.items()
        ],
        "paired_probability": float(probability) if probability is not None else None,
        "paired_probability_exact": (
            [probability.numerator, probability.denominator] if probability is not None else None
        ),
    }
    if seed_groups is not None:
        del result["matched"]["seed_direction"]
        result["cluster_effects"] = [
            {"seeds": list(seeds), "delta_exact": [value.numerator, value.denominator]}
            for seeds, value in zip(seed_groups, values, strict=True)
        ]
        result["cluster_weighted_pass_delta"] = _effect(
            sum(values, Fraction()) / len(values) if values else None
        )
        result["cluster_direction"] = _seed_direction(values, confidence)
    return result


def _arm_comparisons(rows, baseline, variants, confidence, seed_groups=None):
    comparisons = {
        arm: _comparison(rows, baseline, arm, confidence, seed_groups) for arm in variants
    }
    adjusted = _holm_adjust({arm: row["paired_probability"] for arm, row in comparisons.items()})
    alpha = 1 - Fraction(str(confidence))
    for arm, probability in adjusted.items():
        comparisons[arm]["holm_adjusted_p"] = probability
        comparisons[arm]["reject_at_family_level"] = (
            None if probability is None else Fraction(probability) <= alpha
        )
    return comparisons


def analyze_browsergym_study(
    study: BrowserGymStudy, trace: BrowserGymTrace, *, confidence=0.95, details=False
) -> dict:
    """Compare every declared arm on cases whose resets match across the whole study.

    Args:
        study: Fixed local cohort and policy assignments.
        trace: Complete verified native trace from the study's exact schedule.
        confidence: Confidence for seed-direction intervals and the family test level.
        details: Include each case's reset identities, outcomes, and exclusions.

    Returns:
        A portable analysis with exact seed effects and Holm-adjusted paired probabilities.

    Raises:
        ValueError: The trace does not match the complete study or an option is invalid.
    """
    if type(details) is not bool:
        raise ValueError("BrowserGym study inference details must be boolean")
    confidence = _confidence(confidence)
    study, verified, records, _ = _checked_study_source(study, trace)
    rows = _cohort(study, verified, records)
    common = [row for row in rows if not row["reset_mismatches"]]
    comparisons = _arm_comparisons(
        common, study.baseline, (arm for arm, _ in study.variants), confidence
    )
    report = {
        "format": _FORMAT,
        "study_id": study.id,
        "schedule_trace_id": verified.id,
        "baseline": study.baseline,
        "confidence": confidence,
        "details": details,
        "method": dict(_PAIRED_METHOD),
        "coverage": {
            "planned_cases": len(rows),
            "matched_cases": len(common),
            "matched_seeds": len({row["seed"] for row in common}),
            "excluded_cases": len(rows) - len(common),
            "reset_mismatches": {
                arm: sum(arm in row["reset_mismatches"] for row in rows) for arm in comparisons
            },
        },
        "comparisons": comparisons,
    }
    if details:
        report["cases"] = rows
    return {**report, "analysis_id": fingerprint(report)}


def verify_browsergym_study_inference(
    study: BrowserGymStudy, trace: BrowserGymTrace, report: dict
) -> dict:
    """Recompute the common cohort and paired analysis from their original evidence."""
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or not {"confidence", "details"} <= report.keys()
    ):
        raise ValueError("Expected a BrowserGym inference report with its original options")
    actual = analyze_browsergym_study(
        study, trace, confidence=report["confidence"], details=report["details"]
    )
    if json_text(report) != json_text(actual):
        raise ValueError("BrowserGym inference differs from recomputed evidence")
    return {key: actual[key] for key in ("analysis_id", "study_id", "schedule_trace_id")}
