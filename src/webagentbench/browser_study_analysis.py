"""Verified browser study effects using paired cases and independent seed clusters."""

import copy
from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from math import comb, fsum
from pathlib import Path
from threading import Lock

from .browser import BrowserRun, _bounded_read
from .browser_report import (
    _binary_pair,
    _case_result,
    _check_comparable,
    _read_run,
    _score,
)
from .browser_study import (
    BrowserStudy,
    BrowserStudyRun,
    BrowserStudyStore,
    _study_report,
)
from .browser_study_archive import BrowserStudyArchive
from .browser_study_graph import _variant
from .model import fingerprint, json_text, load_json

_SCHEMA = 1
_MAX_ANALYSIS_BYTES = 64 << 20
_MEASURED = frozenset({"passed", "incorrect"})
_UNPLANNED = frozenset({"not_planned", "unmatched_seed", "other_dataset"})
_PAIR_STATES = ("both_passed", "both_unsuccessful", "improved", "regressed")
_REPORT_ID_CACHE = {}
_REPORT_ID_CACHE_LOCK = Lock()
_REPORT_ID_CACHE_LIMIT = 16
_ANALYSIS_CACHE = {}
_ANALYSIS_CACHE_LOCK = Lock()
_ANALYSIS_CACHE_LIMIT = 8


def _gates_token(gates):
    return tuple(sorted((name, json_text(value)) for name, value in gates.items()))


@dataclass(frozen=True)
class _ArmRun:
    member: BrowserStudyRun
    prepared: bool
    trace: BrowserRun | None
    run_id: str | None
    tasks: dict
    outcomes: dict

    def identity(self):
        return {
            "member_id": self.member.id,
            "dataset_id": self.member.dataset.id,
            "plan_id": self.member.plan.id,
            "prepared": self.prepared,
            "run_id": self.run_id,
            "planned": len(self.tasks),
            "attempted": len(self.outcomes),
        }


def _study_report_id(study, captures, gates, capture_key):
    key = (study.id, capture_key, _gates_token(gates))
    with _REPORT_ID_CACHE_LOCK:
        cached = _REPORT_ID_CACHE.get(key)
    if cached is not None:
        return cached
    report_id = _study_report(study, captures, gates)["report_id"]
    with _REPORT_ID_CACHE_LOCK:
        if len(_REPORT_ID_CACHE) >= _REPORT_ID_CACHE_LIMIT:
            _REPORT_ID_CACHE.pop(next(iter(_REPORT_ID_CACHE)), None)
        _REPORT_ID_CACHE[key] = report_id
    return report_id


def _source_snapshot(source):
    capture_key = capture_stable = None
    cache_token = None
    if isinstance(source, BrowserStudyArchive):
        definition, captures, gates = source.study, source._captures, source._gates
        cache_token = (
            "archive",
            definition.id,
            source.archive_id,
            _gates_token(gates),
        )
        cached = source.__dict__.get("_analysis_snapshot_cache")
        if cached is not None and cached[0] == cache_token:
            return (*cached[1], cache_token)
    elif isinstance(source, BrowserStudyStore):
        with source._transaction():
            definition = source._load()
            gates = source._dependency_gates(definition)
            captures = {}
            for item in definition.runs:
                _, stored, trace = source._capture_member(item)
                captures[item.id] = (stored is not None, trace)
            capture_key, capture_stable = source._capture_token(definition)
            if capture_stable:
                cache_token = (
                    "store",
                    definition.id,
                    capture_key,
                    _gates_token(gates),
                )
                cached = source.__dict__.get("_analysis_snapshot_cache")
                if cached is not None and cached[0] == cache_token:
                    return (*cached[1], cache_token)
    else:
        raise ValueError("Study analysis requires a BrowserStudyStore or BrowserStudyArchive")

    if (
        type(definition) is BrowserStudy
        and definition.__dict__.get("_canonical_study") is True
    ):
        study = definition
    else:
        study = BrowserStudy.from_runs(
            definition.name, definition.runs, baseline=definition.baseline
        )
    if study.id != definition.id or set(captures) != {item.id for item in study.runs}:
        raise ValueError("Study analysis snapshot differs from the canonical study definition")
    verified, views = {}, {}
    for item in study.runs:
        prepared, trace = captures[item.id]
        if type(prepared) is not bool or (trace is not None and not prepared):
            raise ValueError("Study analysis snapshot has an invalid member state")
        run_id, outcomes = None, {}
        if trace is not None:
            trace, run_id, outcomes = _read_run(item.plan, trace, role="Study", allow_partial=True)
            if trace.timeout_ms != item.timeout_ms:
                raise ValueError("Study analysis trace timeout differs from the member")
        verified[item.id] = (prepared, trace)
        views[item.key] = _ArmRun(
            item,
            prepared,
            trace,
            run_id,
            {task.case_id: task for task in item.plan.tasks},
            outcomes,
        )
    if isinstance(source, BrowserStudyArchive):
        report_id = source._report_id()
    elif isinstance(source, BrowserStudyStore):
        key = (definition.id, capture_key, _gates_token(gates))
        cached = source.__dict__.get("_study_report_id_cache")
        if cached is not None and cached[0] == key:
            report_id = cached[1]
        else:
            report_id = (
                _study_report_id(study, verified, gates, capture_key)
                if capture_stable
                else _study_report(study, verified, gates)["report_id"]
            )
            if capture_stable:
                source.__dict__["_study_report_id_cache"] = (key, report_id)
    else:
        report_id = _study_report(study, verified, gates)["report_id"]
    if cache_token is not None:
        source.__dict__["_analysis_snapshot_cache"] = (
            cache_token,
            (study, views, report_id),
        )
    return study, views, report_id, cache_token


def _confidence(value):
    if type(value) not in (float, int) or not 0 < value < 1:
        raise ValueError("Study confidence must be a number strictly between zero and one")
    return float(value)


def _binomial_lower(successes, total, alpha):
    if successes == 0:
        return 0.0
    coefficients = [(k, comb(total, k)) for k in range(successes, total + 1)]
    low, high = 0.0, 1.0
    for _ in range(64):
        value = (low + high) / 2
        tail = fsum(count * value**k * (1 - value) ** (total - k) for k, count in coefficients)
        if tail < alpha:
            low = value
        else:
            high = value
    return (low + high) / 2


def _seed_direction(differences, confidence):
    improved = sum(delta > 0 for delta in differences)
    regressed = sum(delta < 0 for delta in differences)
    tied = len(differences) - improved - regressed
    signs = improved + regressed
    result = {
        "improved": improved,
        "regressed": regressed,
        "tied": tied,
        "non_tied": signs,
        "exact_p": 1.0 if tied else None,
        "positive_fraction": None,
        "positive_fraction_interval": None,
    }
    if signs:
        possibilities = 2**signs
        tail = sum(comb(signs, k) for k in range(min(improved, regressed) + 1))
        alpha = (1 - confidence) / 2
        result.update(
            exact_p=min(possibilities, 2 * tail) / possibilities,
            positive_fraction=improved / signs,
            positive_fraction_interval=[
                _binomial_lower(improved, signs, alpha),
                1 - _binomial_lower(regressed, signs, alpha),
            ],
        )
    return result


def _holm_adjust(probabilities):
    available = sorted((value, name) for name, value in probabilities.items() if value is not None)
    adjusted = dict.fromkeys(probabilities)
    maximum = 0.0
    for position, (value, name) in enumerate(available):
        maximum = min(1.0, max(maximum, (len(probabilities) - position) * value))
        adjusted[name] = maximum
    return adjusted


def _result(case, view, missing_status):
    if view is None:
        return {"status": missing_status}
    result = _case_result(case, view.tasks.get(case.id), view.outcomes.get(case.id))
    return {key: value for key, value in result.items() if key != "value"}


def _unmeasured_reason(role, outcome):
    score = _score(outcome)
    if score in _MEASURED:
        return None
    if score == "terminal_failure":
        return f"{role}_terminal_result_missing"
    if score == "failed":
        return f"{role}_runtime_error"
    return f"{role}_{score}"


def _case_rows(dataset, seed, before, after, *, exclusion=None, missing="unmatched_seed"):
    dataset_id = dataset.id
    for case in dataset.cases:
        left, right = _result(case, before, missing), _result(case, after, missing)
        if exclusion is None:
            reasons = [
                reason
                for reason in (
                    _unmeasured_reason("baseline", left),
                    _unmeasured_reason("candidate", right),
                )
                if reason is not None
            ]
        else:
            reasons = [exclusion]
        yield {
            "seed": seed,
            "case_id": case.id,
            "dataset_id": dataset_id,
            "task_group": case.group,
            "baseline": left,
            "candidate": right,
            "exclusions": reasons,
        }


def _population(baseline, candidate):
    rows, seeds, dataset_names = [], [], {}
    for seed in sorted(baseline.keys() | candidate.keys()):
        before, after = baseline.get(seed), candidate.get(seed)
        pair = {
            "seed": seed,
            "baseline": before.identity() if before else None,
            "candidate": after.identity() if after else None,
        }
        if before is None or after is None:
            existing = before or after
            dataset = existing.member.dataset
            dataset_names[dataset.id] = dataset.name
            rows.extend(_case_rows(dataset, seed, before, after, exclusion="unmatched_seed"))
            pair.update(status="excluded", reason="unmatched_seed")
        elif before.member.dataset.id != after.member.dataset.id:
            for left, right in ((before, None), (None, after)):
                dataset = (left or right).member.dataset
                dataset_names[dataset.id] = dataset.name
                rows.extend(
                    _case_rows(
                        dataset,
                        seed,
                        left,
                        right,
                        exclusion="dataset_mismatch",
                        missing="other_dataset",
                    )
                )
            pair.update(status="excluded", reason="dataset_mismatch")
        else:
            dataset = before.member.dataset
            dataset_names[dataset.id] = dataset.name
            exclusion = None
            if before.trace is None or after.trace is None:
                pair.update(status="unobserved", reason="missing_run_trace")
            else:
                try:
                    _check_comparable(
                        before.member.plan, before.trace, after.member.plan, after.trace
                    )
                except ValueError as error:
                    exclusion = "incompatible_runs"
                    pair.update(status="excluded", reason=exclusion, detail=str(error))
                else:
                    pair.update(status="matched")
            rows.extend(_case_rows(dataset, seed, before, after, exclusion=exclusion))
        seeds.append(pair)
    return rows, seeds, dataset_names


def _rate(count, denominator):
    return count / denominator if denominator else None


def _arm_summary(outcomes):
    statuses = Counter(item["status"] for item in outcomes)
    errors = Counter(item["error"] for item in outcomes if "error" in item)
    scores = Counter(_score(item) for item in outcomes)
    planned = len(outcomes) - sum(statuses[name] for name in _UNPLANNED)
    attempted = planned - statuses["missing"]
    return {
        "planned": planned,
        "attempted": attempted,
        "measured": scores["passed"] + scores["incorrect"],
        "status_counts": dict(sorted(statuses.items())),
        "score_counts": {name: scores[name] for name in ("passed", "incorrect", "invalid")},
        "error_counts": dict(sorted(errors.items())),
    }


def _pair_rates(counts):
    size = sum(counts.values())
    baseline = Fraction(counts["both_passed"] + counts["regressed"], size)
    candidate = Fraction(counts["both_passed"] + counts["improved"], size)
    return baseline, candidate


def _rates(before, after):
    difference = after - before
    return {
        "baseline": float(before),
        "candidate": float(after),
        "delta": float(difference),
        "delta_exact": [difference.numerator, difference.denominator],
    }


def _summarize(rows, confidence):
    by_seed = defaultdict(Counter)
    counts = Counter()
    exclusions = Counter()
    planned = attempted = 0
    for row in rows:
        before, after = row["baseline"], row["candidate"]
        if before["status"] not in _UNPLANNED and after["status"] not in _UNPLANNED:
            planned += 1
            attempted += before["status"] != "missing" and after["status"] != "missing"
        if row["exclusions"]:
            exclusions.update(row["exclusions"])
        else:
            category = _binary_pair(_score(before), _score(after))
            counts[category] += 1
            by_seed[row["seed"]][category] += 1

    measured = sum(counts.values())
    seeded = [_pair_rates(count) for _, count in sorted(by_seed.items())]
    seeds = len({row["seed"] for row in rows})
    return {
        "coverage": {
            "case_slots": len(rows),
            "planned_pairs": planned,
            "attempted_pairs": attempted,
            "measured_pairs": measured,
            "excluded_slots": len(rows) - measured,
            "measured_share_of_planned_pairs": _rate(measured, planned),
            "population_seeds": seeds,
            "measured_seeds": len(seeded),
            "excluded_seeds": seeds - len(seeded),
            "exclusion_reasons": dict(sorted(exclusions.items())),
        },
        "baseline": _arm_summary([row["baseline"] for row in rows]),
        "candidate": _arm_summary([row["candidate"] for row in rows]),
        "paired": dict.fromkeys(_PAIR_STATES, 0) | dict(counts),
        "case_weighted": _rates(*_pair_rates(counts)) if measured else None,
        "seed_weighted": (
            _rates(
                sum(left for left, _ in seeded) / len(seeded),
                sum(right for _, right in seeded) / len(seeded),
            )
            if seeded
            else None
        ),
        "seed_direction": _seed_direction([right - left for left, right in seeded], confidence),
    }


def _by_dataset(rows, dataset_names, confidence):
    datasets = defaultdict(list)
    task_groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        identifier = row["dataset_id"]
        datasets[identifier].append(row)
        task_groups[identifier][row["task_group"]].append(row)
    return [
        {
            "dataset_id": identifier,
            "name": dataset_names[identifier],
            **_summarize(values, confidence),
            "task_groups": {
                group: _summarize(items, confidence)
                for group, items in sorted(task_groups[identifier].items())
            },
        }
        for identifier, values in sorted(datasets.items())
    ]


def analyze_browser_study(
    source: BrowserStudyStore | BrowserStudyArchive,
    candidate: str,
    *,
    baseline: str | None = None,
    confidence: float = 0.95,
    details: bool = False,
) -> dict:
    """Calculate matched browser effects with an exact seed-level directional analysis.

    The primary risk difference weights the measured seed clusters equally.
    The sign test and Clopper–Pearson interval describe direction among
    independent, non-tied seed clusters with a common sign probability.
    Missing and invalid results do not enter the paired differences.
    Seed identifiers describe clusters and do not establish independent sampling.

    Args:
        source: An open local study store or verified portable archive.
        candidate: Name of the candidate variant.
        baseline: Reference variant name, defaulting to the study baseline.
        confidence: Confidence level for the conditional sign proportion.
        details: Include each case slot and its individual exclusion reasons.
            Raw values are available in the linked run traces.

    Returns:
        Content-identified effects, coverage, and inference by dataset and task group.

    Raises:
        ValueError: The requested options or verified study snapshot are invalid.
    """
    if type(details) is not bool:
        raise ValueError("Study analysis details must be boolean")
    confidence = _confidence(confidence)
    study, views, study_report_id, cache_token = _source_snapshot(source)
    baseline = study.baseline if baseline is None else baseline
    if baseline is None:
        raise ValueError("Study analysis requires a baseline variant")
    baseline, candidate = _variant(baseline), _variant(candidate)
    if baseline == candidate:
        raise ValueError("Study analysis requires distinct baseline and candidate variants")
    before = {seed: view for (variant, seed), view in views.items() if variant == baseline}
    after = {seed: view for (variant, seed), view in views.items() if variant == candidate}
    if not before or not after:
        raise ValueError("Both requested analysis variants must exist in the study")
    cache_key = None
    if cache_token is not None:
        cache_key = (cache_token, baseline, candidate, confidence, details)
        cached = source.__dict__.get("_analysis_cache", {}).get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
        with _ANALYSIS_CACHE_LOCK:
            cached = _ANALYSIS_CACHE.get(cache_key)
        if cached is not None:
            source.__dict__.setdefault("_analysis_cache", {})[cache_key] = cached
            return copy.deepcopy(cached)
    rows, seeds, datasets = _population(before, after)
    result = {
        "schema_version": _SCHEMA,
        "study_id": study.id,
        "study_report_id": study_report_id,
        "baseline_variant": baseline,
        "candidate_variant": candidate,
        "confidence": confidence,
        "details": details,
        "method": {
            "primary_effect": "equal_weight_mean_of_paired_seed_risk_differences",
            "direction_test": "two_sided_exact_binomial_sign_test",
            "direction_interval": "clopper_pearson_non_tied_seed_sign_proportion",
            "paired_outcomes": "matched_only_with_typed_measured_scores",
            "exclusion_counts": "reasons_can_overlap_per_case_slot",
            "assumptions": "independent_seed_clusters_and_common_non_tied_sign_probability",
            "group_tests": "unadjusted_directions_within_each_reported_group",
        },
        "overall": _summarize(rows, confidence),
        "datasets": _by_dataset(rows, datasets, confidence),
        "seed_inventory": seeds,
    }
    if details:
        result["cases"] = sorted(
            rows, key=lambda row: (row["dataset_id"], row["seed"], row["case_id"])
        )
    # The digest and trailing newline must also fit the portable reader's bound.
    if len(json_text(result)) > _MAX_ANALYSIS_BYTES - 128:
        raise ValueError("Study analysis exceeds the report size limit; try omitting case details")
    report = {**result, "analysis_id": fingerprint(result)}
    if cache_key is not None:
        cached_report = copy.deepcopy(report)
        source.__dict__.setdefault("_analysis_cache", {})[cache_key] = cached_report
        with _ANALYSIS_CACHE_LOCK:
            if len(_ANALYSIS_CACHE) >= _ANALYSIS_CACHE_LIMIT:
                _ANALYSIS_CACHE.pop(next(iter(_ANALYSIS_CACHE)), None)
            _ANALYSIS_CACHE[cache_key] = cached_report
    return report


def load_browser_study_analysis(path: Path) -> dict:
    """Read a bounded analysis document for reverification."""
    try:
        report = load_json(_bounded_read(Path(path), _MAX_ANALYSIS_BYTES).decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError("Study analysis must be a UTF-8 JSON document") from error
    if not isinstance(report, dict):
        raise ValueError("Study analysis must be a JSON object")
    return report


def verify_browser_study_analysis(
    source: BrowserStudyStore | BrowserStudyArchive, report: dict
) -> dict:
    """Recompute an analysis from the associated verified study snapshot.

    Args:
        source: An open local study store or verified portable archive.
        report: The full original analysis document.

    Returns:
        The verified analysis, study, and underlying study report identities.

    Raises:
        ValueError: The analysis differs or cannot be reverified on the source.
    """
    fields = {"baseline_variant", "candidate_variant", "confidence", "details"}
    if not isinstance(report, dict) or not fields <= report.keys():
        raise ValueError("Study analysis has no reproducible options")
    actual = analyze_browser_study(
        source,
        report["candidate_variant"],
        baseline=report["baseline_variant"],
        confidence=report["confidence"],
        details=report["details"],
    )
    if json_text(actual) != json_text(report):
        raise ValueError("Study analysis differs from recomputed evidence")
    return {field: actual[field] for field in ("analysis_id", "study_id", "study_report_id")}
