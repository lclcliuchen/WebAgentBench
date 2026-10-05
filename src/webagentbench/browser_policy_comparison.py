"""Compare model accuracy and usage on matched local browser resets."""

from collections import Counter
from fractions import Fraction
from typing import TYPE_CHECKING

from .benchmark import evaluate_predictions
from .browser_policy_usage import (
    BrowserPolicyPrices,
    _case_records,
    _decimal,
    _totals,
    _verified_usage,
)
from .browser_report import _binary_pair
from .model import _fields, fingerprint, json_text

if TYPE_CHECKING:
    from .browser_policy import BrowserPolicyEvidence

_FORMAT = "webagentbench.browser-policy-usage-comparison.v1"
_PAIRS = ("both_passed", "both_unsuccessful", "improved", "regressed")


def _settings(evidence):
    return {
        "dataset_id": evidence.dataset.id,
        "plan_id": evidence.plan.id,
        "policy_id": evidence.spec.id,
        "browser_version": evidence.run.browser_version,
        "timeout_ms": evidence.run.timeout_ms,
        "viewport": None if evidence.viewport is None else evidence.viewport.to_dict(),
    }


def _resets(evidence):
    images = {
        call.request.case_id: call.request.image.id
        for call in evidence.calls
        if call.request.step == 0 and call.request.image is not None
    }
    for outcome in evidence.run.outcomes:
        steps = outcome.episode.steps
        if not steps:
            yield outcome.case_id, (None, "missing_reset")
            continue
        if evidence.viewport is not None and outcome.case_id not in images:
            yield outcome.case_id, (None, "missing_reset_image")
            continue
        reset = {
            "page": steps[0].page,
            "values": dict(steps[0].observations),
            "image_id": images.get(outcome.case_id),
        }
        yield outcome.case_id, (fingerprint(reset), None)


def _arm(evidence, prices):
    scored = evaluate_predictions(evidence.dataset, evidence.run.predictions, details=True)
    identity = {
        "evidence_id": evidence.id,
        "provider": {"id": evidence.provider_id, "model": evidence.model_id},
        "prices": None if prices is None else prices.to_dict(),
    }
    return identity, {row["id"]: row["status"] for row in scored["cases"]}, _case_records(evidence)


def _delta(before, after):
    token_delta = None
    if all(arm["calls_with_usage"] == arm["calls"] for arm in (before, after)):
        token_delta = after["reported_total_tokens"] - before["reported_total_tokens"]
    cost_before, cost_after = before["estimated_cost"], after["estimated_cost"]
    cost_delta = None
    if (
        cost_before is not None
        and cost_after is not None
        and cost_before["complete"]
        and cost_after["complete"]
        and cost_before["currency"] == cost_after["currency"]
    ):
        difference = Fraction(cost_after["priced_subtotal"]) - Fraction(
            cost_before["priced_subtotal"]
        )
        cost_delta = {
            "currency": cost_before["currency"],
            "amount": _decimal(int(difference * 10**12), 12),
        }
    return {"total_tokens": token_delta, "estimated_cost": cost_delta}


def compare_browser_policy_usage(
    baseline: "BrowserPolicyEvidence",
    candidate: "BrowserPolicyEvidence",
    *,
    baseline_prices: BrowserPolicyPrices | None = None,
    candidate_prices: BrowserPolicyPrices | None = None,
):
    """Compare verified model outcomes and usage on equally observed cases."""
    baseline, baseline_prices = _verified_usage(baseline, baseline_prices)
    candidate, candidate_prices = _verified_usage(candidate, candidate_prices)
    settings = _settings(baseline)
    alternative = _settings(candidate)
    for name, value in settings.items():
        if value != alternative[name]:
            raise ValueError(f"Browser policy usage comparison requires matching {name}")

    previous, old_grades, old_usage = _arm(baseline, baseline_prices)
    current, new_grades, new_usage = _arm(candidate, candidate_prices)
    resets = dict(_resets(candidate))
    pairs, exclusions = Counter(), Counter()
    old_records, new_records, rows = [], [], []
    for identifier, (left_reset, left_error) in _resets(baseline):
        right_reset, right_error = resets[identifier]
        cause = left_error or right_error
        if cause is None and left_reset != right_reset:
            cause = "reset_changed"
        earlier, later = old_grades[identifier], new_grades[identifier]
        if cause is None:
            pairs[_binary_pair(earlier, later)] += 1
            old_records.extend(old_usage[identifier])
            new_records.extend(new_usage[identifier])
        else:
            exclusions[cause] += 1
        rows.append(
            {
                "id": identifier,
                "baseline_status": earlier,
                "candidate_status": later,
                "baseline_reset": left_reset,
                "candidate_reset": right_reset,
                "exclusion": cause,
            }
        )

    matched = sum(pairs.values())
    before = _totals(old_records, baseline_prices) if matched else None
    after = _totals(new_records, candidate_prices) if matched else None
    report = {
        "format": _FORMAT,
        "settings": settings,
        "baseline": previous,
        "candidate": current,
        "coverage": {
            "planned_cases": len(rows),
            "matched_cases": matched,
            "exclusions": dict(sorted(exclusions.items())),
        },
        "transitions": {name: pairs[name] for name in _PAIRS},
        "matched_usage": {
            "baseline": before,
            "candidate": after,
            "delta": _delta(before, after) if matched else None,
        },
        "cases": rows,
    }
    return {**report, "comparison_id": fingerprint(report)}


def verify_browser_policy_usage_comparison(
    baseline: "BrowserPolicyEvidence", candidate: "BrowserPolicyEvidence", report: dict
):
    """Recompute an archived usage comparison from its two evidence files."""
    if not isinstance(report, dict) or report.get("format") != _FORMAT:
        raise ValueError("Expected a browser policy usage comparison")
    prices = {}
    for arm in ("baseline", "candidate"):
        record = report.get(arm)
        _fields(record, {"evidence_id", "provider", "prices"}, "Browser policy comparison arm")
        if record["prices"] is not None:
            prices[f"{arm}_prices"] = BrowserPolicyPrices.from_dict(record["prices"])
    actual = compare_browser_policy_usage(baseline, candidate, **prices)
    if json_text(actual) != json_text(report):
        raise ValueError("Browser policy usage comparison differs from recomputed evidence")
    return {
        "comparison_id": actual["comparison_id"],
        "matched_cases": actual["coverage"]["matched_cases"],
    }
