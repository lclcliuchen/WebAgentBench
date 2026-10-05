"""Bind reported model token usage and exact cost estimates to browser evidence."""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .benchmark import evaluate_predictions
from .browser import _bounded_read, _digest
from .model import _fields, fingerprint, load_json

if TYPE_CHECKING:
    from .browser_policy import BrowserPolicyEvidence

_MAX_PRICE_FILE_BYTES = 4096
_MAX_TOKEN_COUNT = (1 << 31) - 1
_MICRO = 1_000_000
_RATE_TEXT = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?")
_CURRENCY = re.compile(r"[A-Z]{3}")


def _decimal(value, places):
    whole, fractional = divmod(abs(value), 10**places)
    text = f"{whole}.{fractional:0{places}d}".rstrip("0").rstrip(".")
    return f"-{text}" if value < 0 else text


def _price(value):
    if not isinstance(value, str) or not _RATE_TEXT.fullmatch(value):
        raise ValueError("Model token prices require decimal strings with at most six places")
    whole, _, fractional = value.partition(".")
    return int(whole) * _MICRO + int(fractional.ljust(6, "0"))


@dataclass(frozen=True)
class BrowserPolicyPrices:
    """A flat rate card expressed in currency units per million reported tokens."""

    currency: str
    prompt_per_million: str
    completion_per_million: str
    cached_prompt_per_million: str | None = None

    def __post_init__(self):
        if not isinstance(self.currency, str) or not _CURRENCY.fullmatch(self.currency):
            raise ValueError("Model price currency must be a three-letter uppercase code")
        for field in ("prompt_per_million", "completion_per_million", "cached_prompt_per_million"):
            value = getattr(self, field)
            if field == "cached_prompt_per_million" and value is None:
                continue
            object.__setattr__(self, field, _decimal(_price(value), 6))

    @classmethod
    def load(cls, path: Path):
        """Load an explicit rate card from a bounded local JSON file."""
        try:
            data = load_json(_bounded_read(Path(path), _MAX_PRICE_FILE_BYTES).decode("utf-8"))
        except (UnicodeError, RecursionError) as error:
            raise ValueError("Model price file is not valid JSON") from error
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data):
        """Validate rates supplied by the caller."""
        required = {"currency", "prompt_per_million", "completion_per_million"}
        if isinstance(data, dict) and "cached_prompt_per_million" in data:
            required.add("cached_prompt_per_million")
        _fields(data, required, "Browser policy prices")
        return cls(**data)

    def to_dict(self):
        return {
            "currency": self.currency,
            "prompt_per_million": self.prompt_per_million,
            "completion_per_million": self.completion_per_million,
            "cached_prompt_per_million": self.cached_prompt_per_million,
        }


def _tokens(value):
    if type(value) is not int or not 0 <= value <= _MAX_TOKEN_COUNT:
        raise ValueError("Reported token counts require bounded nonnegative integers")
    return value


@dataclass(frozen=True)
class _TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    cached_prompt_tokens: int | None

    def __post_init__(self):
        _tokens(self.prompt_tokens)
        _tokens(self.completion_tokens)
        if (
            self.cached_prompt_tokens is not None
            and _tokens(self.cached_prompt_tokens) > self.prompt_tokens
        ):
            raise ValueError("Reported cached prompt tokens exceed the prompt total")

    @classmethod
    def from_provider(cls, data):
        if data is None:
            return None
        if not isinstance(data, dict) or not {"prompt_tokens", "completion_tokens"} <= data.keys():
            raise ValueError("Token usage requires prompt and completion counts")
        details = data.get("prompt_tokens_details")
        if details is not None and not isinstance(details, dict):
            raise ValueError("Token usage prompt details must be an object")
        cached = (details or {}).get("cached_tokens")
        record = cls(data["prompt_tokens"], data["completion_tokens"], cached)
        if "total_tokens" in data and (
            type(data["total_tokens"]) is not int or data["total_tokens"] != record.total
        ):
            raise ValueError("Reported token total differs from the prompt and completion counts")
        return record

    @classmethod
    def from_dict(cls, data):
        if data is None:
            return None
        _fields(
            data, {"prompt_tokens", "completion_tokens", "cached_prompt_tokens"}, "Recorded usage"
        )
        return cls(**data)

    @property
    def total(self):
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self):
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_prompt_tokens": self.cached_prompt_tokens,
        }


@dataclass(frozen=True)
class _UsageRecord:
    request_id: str
    response_id: str
    usage: _TokenUsage | None

    @classmethod
    def from_dict(cls, data):
        _fields(data, {"request_id", "response_id", "usage"}, "Browser model usage record")
        return cls(
            _digest(data["request_id"], "Measured model request ID"),
            _digest(data["response_id"], "Measured model response ID"),
            _TokenUsage.from_dict(data["usage"]),
        )

    def to_dict(self):
        return {
            "request_id": self.request_id,
            "response_id": self.response_id,
            "usage": None if self.usage is None else self.usage.to_dict(),
        }


@dataclass(frozen=True)
class _UsageLedger:
    records: tuple[_UsageRecord, ...]
    prices: BrowserPolicyPrices | None

    @classmethod
    def read_records(cls, data, expected_calls):
        _fields(data, {"records", "prices"}, "Browser model usage ledger")
        if not isinstance(data["records"], list) or len(data["records"]) != expected_calls:
            raise ValueError("Browser model usage needs one record per verified inference call")
        records = tuple(_UsageRecord.from_dict(row) for row in data["records"])
        prices = None if data["prices"] is None else BrowserPolicyPrices.from_dict(data["prices"])
        return cls(records, prices)

    def require_calls(self, calls):
        if len(self.records) != len(calls):
            raise ValueError("Browser model usage needs one record per verified inference call")
        for record, call in zip(self.records, calls, strict=True):
            model_call = call.to_dict()
            if record.request_id != call.request.id or record.response_id != fingerprint(
                model_call["response"]
            ):
                raise ValueError(
                    "Browser model usage record differs from its verified inference call"
                )

    @classmethod
    def from_dict(cls, data, calls):
        ledger = cls.read_records(data, len(calls))
        ledger.require_calls(calls)
        return ledger

    def to_dict(self):
        return {
            "records": [record.to_dict() for record in self.records],
            "prices": None if self.prices is None else self.prices.to_dict(),
        }


def _amount(usage, input_rate, output_rate, cached_rate):
    cached = usage.cached_prompt_tokens
    if input_rate != cached_rate and cached is None and usage.prompt_tokens:
        return None
    cached = cached or 0
    return (
        (usage.prompt_tokens - cached) * input_rate
        + cached * cached_rate
        + usage.completion_tokens * output_rate
    )


def _unit_rates(prices):
    prompt = _price(prices.prompt_per_million)
    completion = _price(prices.completion_per_million)
    cached = (
        prompt
        if prices.cached_prompt_per_million is None
        else _price(prices.cached_prompt_per_million)
    )
    return prompt, completion, cached


def _totals(records, prices):
    reported = [record.usage for record in records if record.usage is not None]
    known_cache = [
        usage.cached_prompt_tokens for usage in reported if usage.cached_prompt_tokens is not None
    ]
    counts = {
        "calls": len(records),
        "calls_with_usage": len(reported),
        "calls_with_cached_breakdown": len(known_cache),
        "reported_prompt_tokens": sum(usage.prompt_tokens for usage in reported),
        "reported_completion_tokens": sum(usage.completion_tokens for usage in reported),
        "reported_total_tokens": sum(usage.total for usage in reported),
        "reported_cached_prompt_tokens": sum(known_cache),
        "estimated_cost": None,
    }
    if prices is not None:
        rates = _unit_rates(prices)
        subtotals = [_amount(usage, *rates) for usage in reported]
        costed = [amount for amount in subtotals if amount is not None]
        counts["estimated_cost"] = {
            "currency": prices.currency,
            "calls_priced": len(costed),
            "priced_subtotal": _decimal(sum(costed), 12),
            "complete": len(costed) == len(records),
        }
    return counts


def _verified_usage(evidence, prices):
    from .browser_policy import _verified_evidence

    evidence = _verified_evidence(evidence)
    if evidence.usage is None:
        raise ValueError("Browser policy evidence has no model usage ledger")
    if prices is not None and not isinstance(prices, BrowserPolicyPrices):
        raise ValueError("Browser model usage requires a BrowserPolicyPrices rate card")
    return evidence, evidence.usage.prices if prices is None else prices


def _case_records(evidence):
    grouped = defaultdict(list)
    for call, record in zip(evidence.calls, evidence.usage.records, strict=True):
        grouped[call.request.case_id].append(record)
    return grouped


def summarize_browser_policy_usage(
    evidence: "BrowserPolicyEvidence", *, prices: BrowserPolicyPrices | None = None
):
    """Verify model usage and score each case using an optional replacement rate card."""
    evidence, prices = _verified_usage(evidence, prices)
    grouped = _case_records(evidence)
    scored = evaluate_predictions(evidence.dataset, evidence.run.predictions, details=True)
    report = {
        "format": "webagentbench.browser-policy-usage.v1",
        "evidence_id": evidence.id,
        "provider": {"id": evidence.provider_id, "model": evidence.model_id},
        "prices": None if prices is None else prices.to_dict(),
        "totals": _totals(evidence.usage.records, prices),
        "metrics": scored["metrics"],
        "cases": [
            {
                "id": case["id"],
                "group": case["group"],
                "status": case["status"],
                **_totals(grouped[case["id"]], prices),
            }
            for case in scored["cases"]
        ],
    }
    return {**report, "report_id": fingerprint(report)}
