"""Compare a declared family of browser variants on one common cohort."""

import hashlib
from collections import Counter, defaultdict
from fractions import Fraction

from .browser_study import BrowserStudyStore
from .browser_study_analysis import (
    _MAX_ANALYSIS_BYTES,
    _by_dataset,
    _confidence,
    _holm_adjust,
    _population,
    _source_snapshot,
    _summarize,
)
from .browser_study_archive import BrowserStudyArchive
from .browser_study_graph import _variant
from .model import json_text, load_json

_SCHEMA = 1
_KIND = "webagentbench.browser-study-variants"


def _comparison_options(study, views, baseline, candidates):
    baseline = study.baseline if baseline is None else baseline
    if baseline is None:
        raise ValueError("Study variant comparison requires a baseline")
    baseline = _variant(baseline)
    arms = defaultdict(dict)
    for (variant, seed), view in views.items():
        arms[variant][seed] = view
    if baseline not in arms:
        raise ValueError("The comparison baseline must exist in the study")
    if candidates is None:
        candidates = sorted(arms.keys() - {baseline})
    if not isinstance(candidates, (tuple, list)) or not 1 <= len(candidates) < len(arms):
        raise ValueError("Select one or more study candidates distinct from the baseline")
    names = tuple(sorted(_variant(name) for name in candidates))
    if len(set(names)) != len(names) or baseline in names or set(names) - arms.keys():
        raise ValueError(
            "Comparison candidates must be unique study variants distinct from the baseline"
        )
    return baseline, names, arms


def _cohort(baseline, candidates, arms):
    union, eligible, diagnostics, datasets = set(), {}, {}, {}
    for candidate in candidates:
        rows, _, names = _population(arms[baseline], arms[candidate])
        datasets.update(names)
        matched, exclusions = {}, Counter()
        for row in rows:
            key = row["dataset_id"], row["seed"], row["case_id"]
            union.add(key)
            if row["exclusions"]:
                exclusions.update(row["exclusions"])
            else:
                matched[key] = row
        eligible[candidate] = matched
        diagnostics[candidate] = {
            "pair_case_slots": len(rows),
            "eligible_pair_slots": len(matched),
            "exclusion_reasons": dict(sorted(exclusions.items())),
        }
    common = sorted(set.intersection(*(set(values) for values in eligible.values())))
    return common, union, eligible, diagnostics, datasets


def _adjust_directions(comparisons):
    return _holm_adjust(
        {name: item["matched"]["seed_direction"]["exact_p"] for name, item in comparisons.items()}
    )


def _rank(comparisons):
    tiers = defaultdict(list)
    for candidate, result in sorted(comparisons.items()):
        seeded = result["matched"]["seed_weighted"]
        if seeded is not None:
            tiers[Fraction(*seeded["delta_exact"])].append(candidate)
    return [
        {
            "candidates": tiers[effect],
            "seed_weighted_delta_exact": [effect.numerator, effect.denominator],
        }
        for effect in sorted(tiers, reverse=True)
    ]


def compare_browser_variants(
    source: BrowserStudyStore | BrowserStudyArchive,
    candidates: list[str] | tuple[str, ...] | None = None,
    *,
    baseline: str | None = None,
    confidence: float = 0.95,
    details: bool = False,
) -> dict:
    """Compare variants on the intersection of their measured case slots.

    Args:
        source: An open local study store or a verified portable archive.
        candidates: Fixed family of variant names, defaulting to all non-baseline variants.
        baseline: Reference variant, defaulting to the study baseline.
        confidence: Confidence for each candidate's interval against the reference.
        details: Include the measured and unmeasured keys of the comparison cohort.

    Returns:
        A verified-snapshot comparison with a common ranking and Holm-adjusted sign tests.

    Raises:
        ValueError: A requested option or study snapshot is invalid, or the report is too large.
    """
    if type(details) is not bool:
        raise ValueError("Comparison details must be boolean")
    confidence = _confidence(confidence)
    study, views, study_report_id, cache_token = _source_snapshot(source)
    baseline, candidates, arms = _comparison_options(study, views, baseline, candidates)
    cache_key = None
    if cache_token is not None:
        cache_key = (cache_token, baseline, candidates, confidence, details)
        cached = source.__dict__.get("_variant_report_cache", {}).get(cache_key)
        if cached is not None:
            return load_json(cached)
    common, union, eligible, diagnostics, datasets = _cohort(baseline, candidates, arms)
    comparisons = {}
    for candidate in candidates:
        rows = [eligible[candidate][key] for key in common]
        comparisons[candidate] = {
            "pair_coverage": diagnostics[candidate],
            "matched": _summarize(rows, confidence),
            "datasets": _by_dataset(rows, datasets, confidence),
        }
    for candidate, adjusted in _adjust_directions(comparisons).items():
        comparisons[candidate]["holm_adjusted_p"] = adjusted
    result = {
        "kind": _KIND,
        "schema_version": _SCHEMA,
        "study_id": study.id,
        "study_report_id": study_report_id,
        "baseline_variant": baseline,
        "candidate_variants": list(candidates),
        "confidence": confidence,
        "details": details,
        "method": {
            "primary_effect": "equal_weight_mean_of_paired_seed_risk_differences",
            "case_population": "intersection_of_typed_measured_pairs_across_all_candidates",
            "direction_test": "two_sided_exact_binomial_sign_test",
            "direction_interval": "per_candidate_clopper_pearson_non_tied_seed_sign_proportion",
            "multiplicity": "holm_step_down_over_declared_family",
            "assumptions": "independent_seed_clusters_and_common_non_tied_sign_probability_per_arm",
            "group_tests": "unadjusted_exploratory_directions_within_each_reported_group",
        },
        "cohort": {
            "total_case_slots": len(union),
            "common_case_slots": len(common),
            "excluded_case_slots": len(union) - len(common),
            "common_seeds": len({seed for _, seed, _ in common}),
        },
        "ranking": _rank(comparisons),
        "comparisons": comparisons,
    }
    if details:
        result["cases"] = [
            {
                "dataset_id": dataset,
                "seed": seed,
                "case_id": case,
                "unmeasured_candidates": [
                    name for name in candidates if (dataset, seed, case) not in eligible[name]
                ],
            }
            for dataset, seed, case in sorted(union)
        ]
    encoded = json_text(result)
    if len(encoded) > _MAX_ANALYSIS_BYTES - 128:
        raise ValueError(
            "Study variant comparison exceeds the report size limit; omit case details"
        )
    report = {
        **result,
        "analysis_id": hashlib.sha256(encoded.encode("ascii")).hexdigest(),
    }
    if cache_key is not None:
        source.__dict__.setdefault("_variant_report_cache", {})[cache_key] = json_text(
            report
        )
    return report


def verify_browser_variants(source: BrowserStudyStore | BrowserStudyArchive, report: dict) -> dict:
    """Verify a complete comparison by recomputing it on its original snapshot.

    Args:
        source: An open local study store or a verified portable archive.
        report: Original variant comparison document.

    Returns:
        The comparison, study, and study-report identities.

    Raises:
        ValueError: The report or its source does not match recomputed evidence.
    """
    fields = {"baseline_variant", "candidate_variants", "confidence", "details"}
    if not isinstance(report, dict) or report.get("kind") != _KIND or not fields <= report.keys():
        raise ValueError("Study variant comparison has no reproducible options")
    actual = compare_browser_variants(
        source,
        report["candidate_variants"],
        baseline=report["baseline_variant"],
        confidence=report["confidence"],
        details=report["details"],
    )
    if json_text(actual) != json_text(report):
        raise ValueError("Study variant comparison differs from recomputed evidence")
    return {key: actual[key] for key in ("analysis_id", "study_id", "study_report_id")}
