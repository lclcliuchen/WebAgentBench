"""Estimate paired BrowserGym policy effects on a common reset cohort."""

from collections import Counter, defaultdict
from fractions import Fraction

from .browser_study_analysis import _confidence, _holm_adjust
from .browsergym import BrowserGymTrace
from .browsergym_comparison import _matched_stats, _outcome, _passed
from .browsergym_study import BrowserGymStudy, _checked_study_source, _scheduled_id
from .model import fingerprint, json_text

_FORMAT = "agentlab.browsergym-study-inference.v1"


def _sign_flip_p(differences):
    if not differences:
        return None
    distribution = Counter({Fraction(): 1})
    for magnitude in (abs(value) for value in differences if value):
        updated = Counter()
        for total, count in distribution.items():
            updated[total + magnitude] += count
            updated[total - magnitude] += count
        distribution = updated
    observed = abs(sum(differences, Fraction()))
    extreme = sum(count for total, count in distribution.items() if abs(total) >= observed)
    return Fraction(extreme, distribution.total())


def _seed_effects(pairs):
    deltas = defaultdict(list)
    for row in pairs:
        deltas[row["seed"]].append(int(_passed(row["candidate"])) - int(_passed(row["baseline"])))
    return {seed: Fraction(sum(values), len(values)) for seed, values in sorted(deltas.items())}


def _cohort(study, trace, records):
    arms = (study.baseline, *(name for name, _ in study.variants))
    dataset = {case.id: case for case in trace.dataset.cases}
    study_id = study.id
    rows = []
    for case in study.cohort.cases:
        observed = {arm: records[_scheduled_id(study_id, arm, case.case_id)] for arm in arms}
        resets = {arm: fingerprint(row["reset"]) for arm, row in observed.items()}
        rows.append(
            {
                "case_id": case.case_id,
                "task_id": case.task_id,
                "seed": case.seed,
                "reset_ids": resets,
                "reset_mismatches": [
                    arm for arm in arms[1:] if resets[arm] != resets[study.baseline]
                ],
                "outcomes": {
                    arm: _outcome(row, dataset[case.task_id]) for arm, row in observed.items()
                },
            }
        )
    return rows


def _comparison(rows, baseline, candidate, confidence):
    pairs = [
        {
            "seed": row["seed"],
            "baseline": row["outcomes"][baseline],
            "candidate": row["outcomes"][candidate],
        }
        for row in rows
    ]
    effects = _seed_effects(pairs)
    probability = _sign_flip_p(tuple(effects.values()))
    return {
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
    comparisons = {
        arm: _comparison(common, study.baseline, arm, confidence) for arm, _ in study.variants
    }
    adjusted = _holm_adjust({arm: row["paired_probability"] for arm, row in comparisons.items()})
    alpha = 1 - Fraction(str(confidence))
    for arm, probability in adjusted.items():
        comparisons[arm]["holm_adjusted_p"] = probability
        comparisons[arm]["reject_at_family_level"] = (
            None if probability is None else Fraction(probability) <= alpha
        )
    report = {
        "format": _FORMAT,
        "study_id": study.id,
        "schedule_trace_id": verified.id,
        "baseline": study.baseline,
        "confidence": confidence,
        "details": details,
        "method": {
            "cohort": "identical_native_reset_across_all_arms",
            "effect": "equal_weight_mean_of_paired_seed_success_differences",
            "paired_test": "two_sided_exact_seed_sign_flip",
            "multiplicity": "holm_step_down_over_declared_variants",
            "assumptions": "independent_seed_clusters_and_sign_symmetry_under_the_null",
        },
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
