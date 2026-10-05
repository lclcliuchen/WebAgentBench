"""Compare model runs with verified native resets and exchange accounting."""

from collections import Counter, defaultdict

from .browser_policy_comparison import _delta
from .browser_policy_usage import BrowserPolicyPrices, _totals, _UsageRecord
from .browsergym_comparison import _matched_stats, compare_browsergym_traces
from .browsergym_model import BrowserGymModelRun, _validated_model_evidence
from .browsergym_model_budget import _CostMeter, _TokenMeter
from .model import _fields, fingerprint, json_text

_FORMAT = "webagentbench.browsergym-model-comparison.v1"
_MAX_MODEL_COMPARISON_BYTES = 1 << 20


def _verified_arm(run, override):
    if not isinstance(run, BrowserGymModelRun):
        raise ValueError("BrowserGym model comparison requires two complete model archives")
    if override is not None and not isinstance(override, BrowserPolicyPrices):
        raise ValueError("BrowserGym model comparison requires a valid rate card")
    verified = _validated_model_evidence(run)
    prices = verified.usage.prices if override is None and verified.usage is not None else override
    return verified, prices


def _case_inventory(run, prices):
    grouped = defaultdict(list)
    if run.usage is None:
        records = (
            _UsageRecord(call.request.id, fingerprint(call.to_dict()["response"]), None)
            for call in run.calls
        )
    else:
        records = run.usage.records
    for call, record in zip(run.calls, records, strict=True):
        grouped[call.request.case_id].append(record)

    cases = {}
    used = 0
    tokens = _TokenMeter(run._settings.token_budget)
    costs = _CostMeter(run._settings.cost_budget)
    for case, trace, (identifier, stop) in zip(
        run.source_suite.cases, run.trace.to_dict()["cases"], run.stops, strict=True
    ):
        records = tuple(grouped[identifier])
        capacity = min(run._settings.max_calls - used, run._settings.max_case_calls, case.max_steps)
        used += len(records)
        row = {
            "seed": case.seed,
            "reset_id": fingerprint(trace["reset"]),
            "model_stop": stop,
            "effective_call_limit": capacity,
            "usage": _accounting(records, prices),
            "exchanges": [
                {"request_id": record.request_id, "response_id": record.response_id}
                for record in records
            ],
        }
        if run._settings.token_budget is not None:
            row["token_admission"] = tokens.admission(case.case_id)
            for record in records:
                tokens.observe(case.case_id, record.usage)
        if run._settings.cost_budget is not None:
            row["cost_admission"] = costs.admission(case.case_id)
            for record in records:
                costs.observe(case.case_id, record.usage)
        cases[case.case_id] = (row, records)
    return cases


def _accounting(records, prices):
    usage = _totals(records, prices)
    cost = usage["estimated_cost"]
    return {
        **usage,
        "token_coverage": _coverage(usage["calls_with_usage"], usage["calls"]),
        "cost_coverage": (
            "no_rate_card" if cost is None else _coverage(cost["calls_priced"], usage["calls"])
        ),
    }


def _coverage(available, calls):
    if not calls:
        return "no_calls"
    if available == calls:
        return "complete"
    return "partial" if available else "unavailable"


def _arm(run, override, prices, inventory):
    records = tuple(record for _, entries in inventory.values() for record in entries)
    return {
        "model_run_id": run.id,
        "trace_id": run.trace.id,
        "source_suite_id": run.source_suite.id,
        "provider": {"id": run.provider_id, "model": run.model_id},
        "settings": run._settings.to_dict(),
        "usage_captured": run.usage is not None,
        "rate_override": None if override is None else override.to_dict(),
        "applied_rates": None if prices is None else prices.to_dict(),
        "all_usage": _accounting(records, prices),
    }


def _paired_rows(native, baseline, candidate):
    for quality in native["cases"]:
        key = quality["case_id"]
        left, _ = baseline.get(key, (None, ()))
        right, _ = candidate.get(key, (None, ()))
        exclusion = quality["exclusion"]
        if exclusion is None:
            if left["effective_call_limit"] != right["effective_call_limit"]:
                exclusion = "effective_model_call_limit_changed"
            elif left.get("token_admission") != right.get("token_admission"):
                exclusion = "effective_model_token_limit_changed"
            elif left.get("cost_admission") != right.get("cost_admission"):
                exclusion = "effective_model_cost_limit_changed"
        yield {
            **quality,
            "baseline": None if left is None else {**quality["baseline"], **left},
            "candidate": None if right is None else {**quality["candidate"], **right},
            "exclusion": exclusion,
        }


def _paired_usage(rows, baseline, candidate, baseline_prices, candidate_prices):
    if not rows:
        return {"baseline": None, "candidate": None, "delta": None, "delta_blockers": None}
    matched_ids = {row["case_id"] for row in rows}
    old_records = tuple(record for key in sorted(matched_ids) for record in baseline[key][1])
    new_records = tuple(record for key in sorted(matched_ids) for record in candidate[key][1])
    before = _accounting(old_records, baseline_prices)
    after = _accounting(new_records, candidate_prices)
    delta = _delta(before, after)
    return {
        "baseline": before,
        "candidate": after,
        "delta": {"calls": len(new_records) - len(old_records), **delta},
        "delta_blockers": {
            "total_tokens": "missing_reported_usage" if delta["total_tokens"] is None else None,
            "estimated_cost": _cost_blocker(before["estimated_cost"], after["estimated_cost"]),
        },
    }


def _cost_blocker(before, after):
    if before is None or after is None:
        return "missing_rate_card"
    if before["currency"] != after["currency"]:
        return "currency_mismatch"
    if not before["complete"] or not after["complete"]:
        return "incomplete_pricing"
    return None


def compare_browsergym_model_runs(
    baseline: BrowserGymModelRun,
    candidate: BrowserGymModelRun,
    *,
    confidence: float = 0.95,
    baseline_prices: BrowserPolicyPrices | None = None,
    candidate_prices: BrowserPolicyPrices | None = None,
) -> dict:
    """Compare validated native outcomes and inference usage on exactly matched cases.

    Args:
        baseline: Reference BrowserGym model archive.
        candidate: Candidate BrowserGym model archive.
        confidence: Confidence for the exact paired seed-direction interval.
        baseline_prices: Optional explicit rate card for the reference run.
        candidate_prices: Optional explicit rate card for the candidate run.

    Returns:
        A portable report with complete case coverage and paired quality and usage.
    """
    before, old_rates = _verified_arm(baseline, baseline_prices)
    after, new_rates = _verified_arm(candidate, candidate_prices)
    native = compare_browsergym_traces(
        before.trace, after.trace, confidence=confidence, details=True
    )
    confidence = native["confidence"]
    old_cases, new_cases = _case_inventory(before, old_rates), _case_inventory(after, new_rates)
    rows = list(_paired_rows(native, old_cases, new_cases))
    matched = [row for row in rows if row["exclusion"] is None]
    tasks, groups = defaultdict(list), defaultdict(list)
    task_group = {case.id: case.group for case in before.trace.dataset.cases}
    for row in matched:
        task = row["task_id"]
        tasks[task].append(row)
        groups[task_group[task]].append(row)
    exclusions = Counter(row["exclusion"] for row in rows if row["exclusion"] is not None)
    report = {
        "format": _FORMAT,
        "confidence": confidence,
        "environment": {
            key: native[key] for key in ("dataset_id", "plan_id", "runtime", "viewport")
        },
        "baseline": _arm(before, baseline_prices, old_rates, old_cases),
        "candidate": _arm(after, candidate_prices, new_rates, new_cases),
        "coverage": {
            "baseline_cases": len(old_cases),
            "candidate_cases": len(new_cases),
            "union_cases": len(rows),
            "native_matched_cases": native["coverage"]["matched_cases"],
            "matched_cases": len(matched),
            "matched_without_inference": sum(
                not row["baseline"]["exchanges"] and not row["candidate"]["exchanges"]
                for row in matched
            ),
            "exclusion_reasons": dict(sorted(exclusions.items())),
        },
        "quality": {
            "native_comparison_id": native["comparison_id"],
            "matched": _matched_stats(matched, confidence),
            "tasks": {
                key: _matched_stats(value, confidence) for key, value in sorted(tasks.items())
            },
            "task_groups": {
                key: _matched_stats(value, confidence) for key, value in sorted(groups.items())
            },
            "model_stops": {
                arm: dict(sorted(Counter(row[arm]["model_stop"] for row in matched).items()))
                for arm in ("baseline", "candidate")
            },
        },
        "matched_usage": _paired_usage(matched, old_cases, new_cases, old_rates, new_rates),
        "cases": rows,
    }
    return {**report, "comparison_id": fingerprint(report)}


def verify_browsergym_model_comparison(
    baseline: BrowserGymModelRun, candidate: BrowserGymModelRun, report: dict
) -> dict:
    """Recompute an archived report against both exact BrowserGym model archives.

    Args:
        baseline: Reference BrowserGym model archive.
        candidate: Candidate BrowserGym model archive.
        report: Previously generated model comparison with original settings.

    Returns:
        The verified report identity, complete run identities, and matched count.

    Raises:
        ValueError: A report or model archive differs from verified evidence.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or "confidence" not in report
    ):
        raise ValueError("Expected a BrowserGym model comparison with its original settings")
    prices = {}
    for arm in ("baseline", "candidate"):
        entry = report.get(arm)
        _fields(
            entry,
            {
                "model_run_id",
                "trace_id",
                "source_suite_id",
                "provider",
                "settings",
                "usage_captured",
                "rate_override",
                "applied_rates",
                "all_usage",
            },
            "BrowserGym model comparison arm",
        )
        if entry["rate_override"] is not None:
            prices[f"{arm}_prices"] = BrowserPolicyPrices.from_dict(entry["rate_override"])
    actual = compare_browsergym_model_runs(
        baseline, candidate, confidence=report["confidence"], **prices
    )
    if json_text(actual) != json_text(report):
        raise ValueError("BrowserGym model comparison differs from recomputed evidence")
    return {
        "comparison_id": actual["comparison_id"],
        "baseline_model_run_id": actual["baseline"]["model_run_id"],
        "candidate_model_run_id": actual["candidate"]["model_run_id"],
        "matched_cases": actual["coverage"]["matched_cases"],
    }
