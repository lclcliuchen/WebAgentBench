"""Reported-token thresholds for sealed BrowserGym model runs."""

from collections import Counter
from dataclasses import dataclass

from .browser_policy_usage import _MAX_TOKEN_COUNT
from .model import _fields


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


def _remaining_tokens(limit, used, unknown):
    return None if limit is None or unknown else max(0, limit - used)


def _scope_usage(limit, used, unknown):
    return {
        "threshold": limit,
        "reported_tokens": used,
        "calls_without_usage": unknown,
        "remaining_tokens": _remaining_tokens(limit, used, unknown),
        "reported_overage_tokens": None if limit is None else max(0, used - limit),
    }


class _TokenMeter:
    def __init__(self, budget):
        self.budget = budget
        self.total = 0
        self.case_totals = Counter()
        self.unreported = 0
        self.case_unreported = Counter()

    def observe(self, case_id, usage):
        if self.budget is None:
            return
        if usage is None:
            self.unreported += 1
            self.case_unreported[case_id] += 1
        else:
            self.total += usage.total
            self.case_totals[case_id] += usage.total

    def stop(self, case_id):
        if self.budget is None:
            return None
        for scope, limit, used, unknown in (
            ("total", self.budget.total_tokens, self.total, self.unreported),
            (
                "case",
                self.budget.case_tokens,
                self.case_totals[case_id],
                self.case_unreported[case_id],
            ),
        ):
            if limit is None:
                continue
            if unknown:
                return f"{scope}_token_usage_unavailable"
            if used >= limit:
                return f"{scope}_token_budget"
        return None

    def summary(self, cases):
        return {
            "run": _scope_usage(self.budget.total_tokens, self.total, self.unreported),
            "cases": {
                case_id: _scope_usage(
                    self.budget.case_tokens,
                    self.case_totals[case_id],
                    self.case_unreported[case_id],
                )
                for case_id in cases
            },
        }

    def admission(self, case_id):
        return {
            "remaining_total_tokens": _remaining_tokens(
                self.budget.total_tokens, self.total, self.unreported
            ),
            "remaining_case_tokens": _remaining_tokens(
                self.budget.case_tokens, self.case_totals[case_id], self.case_unreported[case_id]
            ),
            "stop": self.stop(case_id),
        }
