"""Reported token and estimated cost thresholds for sealed BrowserGym cases."""

import re
from collections import Counter
from dataclasses import dataclass

from .browser_policy_usage import (
    _MAX_TOKEN_COUNT,
    BrowserPolicyPrices,
    _amount,
    _decimal,
    _unit_rates,
)
from .model import _fields

_COST_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,12})?")
_COST_SCALE = 10**12


@dataclass(frozen=True)
class BrowserGymTokenBudget:
    """Stop admitting new calls after a reported run or case token threshold."""

    total_tokens: int | None = None
    case_tokens: int | None = None

    def __post_init__(self):
        if self.total_tokens is None and self.case_tokens is None:
            raise ValueError("BrowserGym token budget requires a run or case threshold")
        for value in (self.total_tokens, self.case_tokens):
            if value is not None and (type(value) is not int or not 0 <= value <= _MAX_TOKEN_COUNT):
                raise ValueError(
                    f"BrowserGym token thresholds must be integers from 0 to {_MAX_TOKEN_COUNT}"
                )

    @classmethod
    def from_dict(cls, data):
        """Read the exact optional run and case thresholds from archived settings."""
        _fields(data, {"total_tokens", "case_tokens"}, "BrowserGym token budget")
        return cls(**data)

    def to_dict(self):
        """Return the canonical threshold configuration."""
        return {"total_tokens": self.total_tokens, "case_tokens": self.case_tokens}


def _cost_units(amount):
    if amount is None:
        return None
    if not isinstance(amount, str) or not _COST_AMOUNT.fullmatch(amount):
        raise ValueError("Estimated cost thresholds require nonnegative decimal strings")
    whole, _, fraction = amount.partition(".")
    return int(whole) * _COST_SCALE + int(fraction.ljust(12, "0"))


@dataclass(frozen=True)
class BrowserGymCostBudget:
    """Stop model calls at estimated cost thresholds under an explicit rate card."""

    prices: BrowserPolicyPrices
    total_cost: str | None = None
    case_cost: str | None = None

    def __post_init__(self):
        if not isinstance(self.prices, BrowserPolicyPrices):
            raise ValueError("BrowserGym cost thresholds require an explicit token rate card")
        if self.total_cost is None and self.case_cost is None:
            raise ValueError("BrowserGym cost budget requires a run or case threshold")
        for field in ("total_cost", "case_cost"):
            amount = _cost_units(getattr(self, field))
            if amount is not None:
                object.__setattr__(self, field, _decimal(amount, 12))

    @classmethod
    def from_dict(cls, data):
        """Read the rate card and exact thresholds from archived settings."""
        _fields(data, {"prices", "total_cost", "case_cost"}, "BrowserGym cost budget")
        return cls(
            BrowserPolicyPrices.from_dict(data["prices"]), data["total_cost"], data["case_cost"]
        )

    def to_dict(self):
        """Return the rate card and decimal threshold configuration."""
        return {
            "prices": self.prices.to_dict(),
            "total_cost": self.total_cost,
            "case_cost": self.case_cost,
        }


def _remaining(limit, used, unknown):
    return None if limit is None or unknown else max(0, limit - used)


def _scope_usage(limit, used, unknown):
    return {
        "threshold": limit,
        "reported_tokens": used,
        "calls_without_usage": unknown,
        "remaining_tokens": _remaining(limit, used, unknown),
        "reported_overage_tokens": None if limit is None else max(0, used - limit),
    }


def _decimal_or_none(amount):
    return None if amount is None else _decimal(amount, 12)


def _scope_cost(limit, used, unknown):
    return {
        "threshold": _decimal_or_none(limit),
        "priced_subtotal": _decimal(used, 12),
        "calls_without_estimate": unknown,
        "remaining_cost": _decimal_or_none(_remaining(limit, used, unknown)),
        "estimated_overage": _decimal_or_none(None if limit is None else max(0, used - limit)),
    }


class _ThresholdMeter:
    def __init__(self, total_limit, case_limit, resource, unavailable):
        self.total_limit = total_limit
        self.case_limit = case_limit
        self.resource = resource
        self.unavailable = unavailable
        self.total = 0
        self.case_totals = Counter()
        self.unreported = 0
        self.case_unreported = Counter()

    def _record(self, case_id, amount):
        if self.total_limit is None and self.case_limit is None:
            return
        if amount is None:
            self.unreported += 1
            self.case_unreported[case_id] += 1
        else:
            self.total += amount
            self.case_totals[case_id] += amount

    def stop(self, case_id):
        for scope, limit, used, unknown in (
            ("total", self.total_limit, self.total, self.unreported),
            (
                "case",
                self.case_limit,
                self.case_totals[case_id],
                self.case_unreported[case_id],
            ),
        ):
            if limit is None:
                continue
            if unknown:
                return f"{scope}_{self.resource}_{self.unavailable}"
            if used >= limit:
                return f"{scope}_{self.resource}_budget"
        return None


class _TokenMeter(_ThresholdMeter):
    def __init__(self, budget):
        super().__init__(
            None if budget is None else budget.total_tokens,
            None if budget is None else budget.case_tokens,
            "token",
            "usage_unavailable",
        )

    def observe(self, case_id, usage):
        self._record(case_id, None if usage is None else usage.total)

    def summary(self, cases):
        return {
            "run": _scope_usage(self.total_limit, self.total, self.unreported),
            "cases": {
                case_id: _scope_usage(
                    self.case_limit,
                    self.case_totals[case_id],
                    self.case_unreported[case_id],
                )
                for case_id in cases
            },
        }

    def admission(self, case_id):
        return {
            "remaining_total_tokens": _remaining(self.total_limit, self.total, self.unreported),
            "remaining_case_tokens": _remaining(
                self.case_limit, self.case_totals[case_id], self.case_unreported[case_id]
            ),
            "stop": self.stop(case_id),
        }


class _CostMeter(_ThresholdMeter):
    def __init__(self, budget):
        super().__init__(
            None if budget is None else _cost_units(budget.total_cost),
            None if budget is None else _cost_units(budget.case_cost),
            "cost",
            "estimate_unavailable",
        )
        self.rates = None if budget is None else _unit_rates(budget.prices)
        self.currency = None if budget is None else budget.prices.currency

    def observe(self, case_id, usage):
        amount = None if self.rates is None or usage is None else _amount(usage, *self.rates)
        self._record(case_id, amount)

    def summary(self, cases):
        return {
            "currency": self.currency,
            "run": _scope_cost(self.total_limit, self.total, self.unreported),
            "cases": {
                case_id: _scope_cost(
                    self.case_limit, self.case_totals[case_id], self.case_unreported[case_id]
                )
                for case_id in cases
            },
        }

    def admission(self, case_id):
        return {
            "currency": self.currency,
            "remaining_total_cost": _decimal_or_none(
                _remaining(self.total_limit, self.total, self.unreported)
            ),
            "remaining_case_cost": _decimal_or_none(
                _remaining(
                    self.case_limit, self.case_totals[case_id], self.case_unreported[case_id]
                )
            ),
            "stop": self.stop(case_id),
        }
