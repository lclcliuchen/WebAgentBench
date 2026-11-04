"""Run and replay typed model decisions in sealed native BrowserGym episodes."""

from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .benchmark import BenchmarkDataset
from .browser import BrowserPlan, _remaining
from .browser_episode import _PolicyAction
from .browser_policy import (
    _MAX_CALLS,
    _MAX_REQUEST_BYTES,
    BrowserPolicyProvider,
    BrowserPolicyRequest,
    RecordedBrowserPolicyProvider,
    _PolicyCall,
    _provider_labels,
    _response,
    _version,
)
from .browser_policy_usage import (
    BrowserPolicyPrices,
    _TokenUsage,
    _totals,
    _UsageLedger,
    _UsageRecord,
)
from .browser_policy_visual import BrowserPolicyImage, BrowserPolicyViewport
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    BrowserGymTrace,
    _archive_document,
    _restore_bundle,
    _run_bound_suite,
    _scripted_suite,
    _validated_evidence,
    _write_archive,
)
from .browsergym_model_budget import (
    BrowserGymCostBudget,
    BrowserGymTokenBudget,
    _CostMeter,
    _TokenMeter,
)
from .browsergym_model_checkpoint import _DecisionCheckpoint
from .browsergym_runtime import _HEIGHT, _WIDTH
from .browsergym_suite import _MAX_STEPS, BrowserGymSuite, _bounded_int, _read_json
from .model import _fields, fingerprint, json_text

_FORMAT = "webagentbench.browsergym-model.v1"
_ARCHIVE_LIMIT = _MAX_ARCHIVE_BYTES + (4 << 20)


@dataclass(frozen=True)
class _ModelSettings:
    max_calls: int
    max_case_calls: int
    visual: bool
    token_budget: BrowserGymTokenBudget | None = None
    cost_budget: BrowserGymCostBudget | None = None

    def __post_init__(self):
        _bounded_int(self.max_calls, 1, _MAX_CALLS, "BrowserGym model call budget")
        _bounded_int(self.max_case_calls, 1, _MAX_STEPS, "BrowserGym case model call budget")
        if type(self.visual) is not bool:
            raise ValueError("BrowserGym model visual mode must be a boolean")
        if self.token_budget is not None and not isinstance(
            self.token_budget, BrowserGymTokenBudget
        ):
            raise ValueError("BrowserGym model requires a valid token budget")
        if self.cost_budget is not None and not isinstance(self.cost_budget, BrowserGymCostBudget):
            raise ValueError("BrowserGym model requires a valid cost budget")

    @classmethod
    def from_dict(cls, data):
        optional = (
            {"token_budget", "cost_budget"} & data.keys() if isinstance(data, dict) else set()
        )
        _fields(
            data, {"max_calls", "max_case_calls", "visual", *optional}, "BrowserGym model settings"
        )
        return cls(
            data["max_calls"],
            data["max_case_calls"],
            data["visual"],
            (
                BrowserGymTokenBudget.from_dict(data["token_budget"])
                if "token_budget" in optional
                else None
            ),
            (
                BrowserGymCostBudget.from_dict(data["cost_budget"])
                if "cost_budget" in optional
                else None
            ),
        )

    def to_dict(self):
        settings = {
            "max_calls": self.max_calls,
            "max_case_calls": self.max_case_calls,
            "visual": self.visual,
        }
        if self.token_budget is not None:
            settings["token_budget"] = self.token_budget.to_dict()
        if self.cost_budget is not None:
            settings["cost_budget"] = self.cost_budget.to_dict()
        return settings


def _policy_id(suite, settings):
    return fingerprint({"suite_id": suite.id, "settings": settings.to_dict()})


def _stop(settings, index, used, observation):
    if observation["status"] != "in_progress":
        return "reset_terminal"
    if index >= settings.max_case_calls:
        return "case_call_budget"
    if used >= settings.max_calls:
        return "total_call_budget"
    return None


def _request(dataset_id, plan_id, policy_id, case, fixture, index, call_index, observation, image):
    signals = (
        ("browsergym.goal", "text", case.goal),
        ("browsergym.seed", "number", case.seed),
        ("browsergym.observation_id", "text", fingerprint(observation)),
        ("browsergym.accessibility", "text", json_text(observation["accessibility"])),
    )
    values = observation["values"]
    request = BrowserPolicyRequest(
        dataset_id,
        plan_id,
        policy_id,
        case.case_id,
        observation["page"],
        index,
        call_index,
        (
            *signals,
            *(
                (f"dom.{spec.name}", spec.observation.kind, values[spec.name])
                for spec in fixture.observations
            ),
        ),
        tuple((name, _PolicyAction(action)) for name, action in case.actions),
        image,
    )
    if len(json_text(request.to_dict())) > _MAX_REQUEST_BYTES:
        raise ValueError("BrowserGym typed model request exceeds its byte budget")
    return request


def _action(request, response):
    _version(response, {"request_id", "action_id"}, "BrowserGym model decision")
    if response["request_id"] != request.id:
        raise ValueError("BrowserGym model response does not match its observed request")
    selected = response["action_id"]
    if selected is not None and (
        not isinstance(selected, str) or selected not in {name for name, _ in request.actions}
    ):
        raise ValueError("BrowserGym model response must choose a declared action ID or null")
    return selected


class _Controller:
    def __init__(self, dataset, suite, provider, settings, *, capture, checkpoint):
        self.dataset_id = dataset.id
        self.plan_id = suite.plan_id
        self.policy_id = _policy_id(suite, settings)
        self.provider = provider
        self.settings = settings
        self.checkpoint = checkpoint
        self.viewport = BrowserPolicyViewport(_WIDTH, _HEIGHT) if settings.visual else None
        self.predict_before = getattr(provider, "predict_before", None)
        self.measured_predict = (
            getattr(provider, "predict_with_usage_before", None) if capture else None
        )
        if capture and not callable(self.measured_predict):
            raise ValueError(
                "BrowserGym model usage requires a usage-aware browser policy provider"
            )
        self.calls = []
        self.records = []
        self.tokens = _TokenMeter(settings.token_budget)
        self.costs = _CostMeter(settings.cost_budget)

    def _predict(self, request, deadline):
        _remaining(deadline)
        details = None
        if self.measured_predict is not None:
            response, reported = self.measured_predict(request, deadline)
            details = _TokenUsage.from_dict(reported)
        elif callable(self.predict_before):
            response = self.predict_before(request, deadline)
        else:
            response = self.provider.predict(request)
        _remaining(deadline)
        return _action(request, response), details

    def choose(self, case, fixture, index, observation, png, deadline):
        if (
            _stop(self.settings, index, len(self.calls), observation)
            or self.tokens.stop(case.case_id)
            or self.costs.stop(case.case_id)
        ):
            return None
        image = None if self.viewport is None else BrowserPolicyImage(self.viewport, png)
        request = _request(
            self.dataset_id,
            self.plan_id,
            self.policy_id,
            case,
            fixture,
            index,
            len(self.calls),
            observation,
            image,
        )
        if self.checkpoint is None:
            selected, details = self._predict(request, deadline)
        else:
            selected, details = self.checkpoint.resolve(request, deadline, self._predict)
            _remaining(deadline)
            _action(request, _response(request.id, selected))
        if self.measured_predict is not None:
            self.records.append(
                _UsageRecord(request.id, fingerprint(_response(request.id, selected)), details)
            )
        self.calls.append(_PolicyCall(request, selected))
        self.tokens.observe(case.case_id, details)
        self.costs.observe(case.case_id, details)
        return selected


def _exchange_count(settings, exchanges):
    if not isinstance(exchanges, list) or len(exchanges) > settings.max_calls:
        raise ValueError("BrowserGym model archive exceeds its inference record budget")
    return len(exchanges)


def _reconstruct(source, trace, settings, exchanges, usage=None):
    _exchange_count(settings, exchanges)
    if settings.token_budget is not None and usage is None:
        raise ValueError("BrowserGym token thresholds require an archived usage ledger")
    if settings.cost_budget is not None and (
        usage is None or usage.prices != settings.cost_budget.prices
    ):
        raise ValueError("BrowserGym cost thresholds require their archived rate card and usage")
    source.require_plan(trace.plan)
    outcomes = trace.to_dict()["cases"]
    if _scripted_suite(source, outcomes).to_dict() != trace.suite.to_dict():
        raise ValueError("BrowserGym model source changes its compiled native case contracts")
    fixtures = {task.case_id: task for task in trace.plan.tasks}
    policy_id = _policy_id(source, settings)
    viewport = BrowserPolicyViewport(_WIDTH, _HEIGHT) if settings.visual else None
    records, stops = [], []
    tokens = _TokenMeter(settings.token_budget)
    costs = _CostMeter(settings.cost_budget)

    def expect(case, index, observation):
        call_index = len(records)
        image = (
            None
            if viewport is None
            else BrowserPolicyImage(viewport, trace.png(observation["image_id"]))
        )
        request = _request(
            trace.dataset.id,
            source.plan_id,
            policy_id,
            case,
            fixtures[case.task_id],
            index,
            call_index,
            observation,
            image,
        )
        raw = exchanges[call_index] if call_index < len(exchanges) else None
        _fields(raw, {"request", "response"}, "BrowserGym model inference record")
        if json_text(raw["request"]) != json_text(request.to_dict()):
            raise ValueError(
                "BrowserGym model request differs from the verified native observation"
            )
        selected = _action(request, raw["response"])
        records.append(_PolicyCall(request, selected))
        if usage is not None:
            measured = usage.records[call_index].usage
            tokens.observe(case.case_id, measured)
            costs.observe(case.case_id, measured)
        return selected

    for case, row in zip(source.cases, outcomes, strict=True):
        previous = row["reset"]
        for index, step in enumerate(row["steps"]):
            if (
                _stop(settings, index, len(records), previous)
                or tokens.stop(case.case_id)
                or costs.stop(case.case_id)
            ):
                raise ValueError(
                    "BrowserGym model trace continues beyond a decision or stop boundary"
                )
            if expect(case, index, previous) != step["action"]:
                raise ValueError("BrowserGym model response differs from the executed action")
            previous = step["observation"]
        end = row["end"]
        if end == "script_exhausted":
            index = len(row["steps"])
            end = (
                _stop(settings, index, len(records), previous)
                or tokens.stop(case.case_id)
                or costs.stop(case.case_id)
            )
            if end is None:
                if expect(case, index, previous) is not None:
                    raise ValueError(
                        "BrowserGym model stopped although its response selected an action"
                    )
                end = "model_abstained"
        stops.append((case.case_id, end))
    if len(records) != len(exchanges):
        raise ValueError("BrowserGym model archive contains unused inference records")
    return tuple(records), tuple(stops)


@dataclass(frozen=True)
class BrowserGymModelRun:
    """A portable native BrowserGym trace and its verified model inference exchanges."""

    source_suite: BrowserGymSuite
    trace: BrowserGymTrace
    provider_id: str
    model_id: str
    _settings: _ModelSettings
    calls: tuple[_PolicyCall, ...]
    stops: tuple[tuple[str, str], ...]
    usage: _UsageLedger | None = None

    def _report(self):
        report = {
            "format": _FORMAT,
            "source_suite_id": self.source_suite.id,
            "trace_id": self.trace.id,
            "provider": {"id": self.provider_id, "model": self.model_id},
            "settings": self._settings.to_dict(),
            "calls": [exchange.to_dict() for exchange in self.calls],
            "stops": dict(self.stops),
        }
        if self.usage is not None:
            report["usage"] = self.usage.to_dict()
        return report

    @cached_property
    def id(self):
        return fingerprint(self._report())

    def to_dict(self):
        """Return the model ledger without duplicated plan fixtures or screenshot bytes."""
        report = self._report()
        return {**report, "model_run_id": fingerprint(report)}

    def response_provider(self) -> RecordedBrowserPolicyProvider:
        """Build an exact offline response table for the archived native observations."""
        return RecordedBrowserPolicyProvider.from_dict(
            {
                "schema_version": 1,
                "provider": self.provider_id,
                "model": self.model_id,
                "records": [
                    {"request_id": call.request.id, "action_id": call.action_id}
                    for call in self.calls
                ],
            }
        )

    def summary(self):
        """Grade each seeded case and total the reported model usage."""
        cases = {case.id: case for case in self.trace.dataset.cases}
        rows = []
        for case, outcome, (_, stopped) in zip(
            self.source_suite.cases, self.trace.to_dict()["cases"], self.stops, strict=True
        ):
            steps = outcome["steps"]
            final = steps[-1]["observation"] if steps else outcome["reset"]
            grade = (
                cases[case.task_id].score(final["answer"])
                if final["status"] == "success"
                else "abstained"
            )
            rows.append(
                {
                    "id": case.case_id,
                    "task_id": case.task_id,
                    "seed": case.seed,
                    "actions": len(steps),
                    "stop": stopped,
                    "status": final["status"],
                    "grade": grade,
                }
            )
        summary = {
            "model_run_id": self.id,
            "trace_id": self.trace.id,
            "model_calls": len(self.calls),
            "grades": dict(sorted(Counter(row["grade"] for row in rows).items())),
            "cases": rows,
            "usage": None if self.usage is None else _totals(self.usage.records, self.usage.prices),
        }
        if self._settings.token_budget is not None or self._settings.cost_budget is not None:
            tokens = _TokenMeter(self._settings.token_budget)
            costs = _CostMeter(self._settings.cost_budget)
            for call, record in zip(self.calls, self.usage.records, strict=True):
                tokens.observe(call.request.case_id, record.usage)
                costs.observe(call.request.case_id, record.usage)
            case_ids = tuple(case.case_id for case in self.source_suite.cases)
            if self._settings.token_budget is not None:
                summary["token_budget"] = tokens.summary(case_ids)
            if self._settings.cost_budget is not None:
                summary["cost_budget"] = costs.summary(case_ids)
        return summary

    @classmethod
    def load(cls, path: Path):
        """Load and check both native observations and model lineage offline."""
        archive = _read_json(path, _ARCHIVE_LIMIT)
        _fields(archive, {"source_suite", "browsergym", "model"}, "BrowserGym model archive")
        source = BrowserGymSuite.from_dict(archive["source_suite"])
        trace = _restore_bundle(archive["browsergym"])
        return _verify(source, trace, archive["model"])

    def save(self, path: Path):
        """Verify and atomically save the model and native archive together."""
        verified = _validated_model_evidence(self)
        _write_archive(
            Path(path),
            {
                "source_suite": verified.source_suite.to_dict(),
                "browsergym": _archive_document(verified.trace),
                "model": verified.to_dict(),
            },
            _ARCHIVE_LIMIT,
            "BrowserGym model archive",
        )


def _verify(source, trace, report):
    usage_fields = {"usage"} if isinstance(report, dict) and "usage" in report else set()
    _fields(
        report,
        {
            "format",
            "source_suite_id",
            "trace_id",
            "provider",
            "settings",
            "calls",
            "stops",
            "model_run_id",
            *usage_fields,
        },
        "BrowserGym model report",
    )
    if (
        report["format"] != _FORMAT
        or report["source_suite_id"] != source.id
        or report["trace_id"] != trace.id
    ):
        raise ValueError(
            "BrowserGym model evidence does not match its source suite or native trace"
        )
    settings = _ModelSettings.from_dict(report["settings"])
    provider = report["provider"]
    _fields(provider, {"id", "model"}, "BrowserGym model provider identity")
    identity = _provider_labels(provider["id"], provider["model"])
    call_count = _exchange_count(settings, report["calls"])
    usage = _UsageLedger.read_records(report["usage"], call_count) if usage_fields else None
    calls, stops = _reconstruct(source, trace, settings, report["calls"], usage)
    if usage is not None:
        usage.require_calls(calls)
    verified = BrowserGymModelRun(source, trace, *identity, settings, calls, stops, usage)
    if json_text(report) != json_text(verified.to_dict()):
        raise ValueError("BrowserGym model evidence differs from the recomputed inference record")
    return verified


def _validated_model_evidence(run):
    trace = _validated_evidence(run.trace)
    source = BrowserGymSuite.from_dict(run.source_suite.to_dict())
    return _verify(source, trace, run.to_dict())


def run_browsergym_model(
    dataset: BenchmarkDataset,
    plan: BrowserPlan,
    suite: BrowserGymSuite,
    provider: BrowserPolicyProvider,
    *,
    max_calls: int = _MAX_CALLS,
    max_case_calls: int = _MAX_STEPS,
    visual: bool = False,
    record_usage: bool = False,
    prices: BrowserPolicyPrices | None = None,
    checkpoint: Path | None = None,
    token_budget: BrowserGymTokenBudget | None = None,
    cost_budget: BrowserGymCostBudget | None = None,
) -> BrowserGymModelRun:
    """Select declared BrowserGym actions from native DOM and accessibility observations."""
    settings = _ModelSettings(max_calls, max_case_calls, visual, token_budget, cost_budget)
    if type(record_usage) is not bool:
        raise ValueError("BrowserGym model usage capture requires a boolean flag")
    if prices is not None and not isinstance(prices, BrowserPolicyPrices):
        raise ValueError("BrowserGym model pricing requires a BrowserPolicyPrices rate card")
    if cost_budget is not None:
        if prices is not None and prices != cost_budget.prices:
            raise ValueError("BrowserGym cost threshold and run pricing require the same rate card")
        prices = cost_budget.prices
    source = BrowserGymSuite.from_dict(suite.to_dict())
    identity = _provider_labels(provider.provider_id, provider.model_id)
    capture = record_usage or prices is not None or token_budget is not None
    store = nullcontext() if checkpoint is None else _DecisionCheckpoint(checkpoint)
    with store as decisions:
        controller = _Controller(
            dataset, source, provider, settings, capture=capture, checkpoint=decisions
        )

        def bind_runtime(runtime):
            binding = fingerprint(
                {
                    "dataset_id": dataset.id,
                    "policy_id": controller.policy_id,
                    "provider": identity,
                    "provider_scope": getattr(provider, "_checkpoint_scope", None),
                    "record_usage": capture,
                    "prices": None if prices is None else prices.to_dict(),
                    "runtime": runtime,
                }
            )
            decisions.initialize(binding, settings.max_calls)

        trace = _run_bound_suite(
            dataset,
            plan,
            source,
            choose_action=controller.choose,
            on_runtime=bind_runtime if decisions is not None else None,
        )
        if decisions is not None:
            decisions.finish(len(controller.calls))
    usage = _UsageLedger(tuple(controller.records), prices) if capture else None
    calls, stops = _reconstruct(
        source, trace, settings, [call.to_dict() for call in controller.calls], usage
    )
    return BrowserGymModelRun(source, trace, *identity, settings, calls, stops, usage)


@dataclass(frozen=True)
class _MeasuredRecordedProvider(RecordedBrowserPolicyProvider):
    usage_by_request: dict[str, _TokenUsage | None]

    def predict_with_usage_before(self, request, deadline):
        _remaining(deadline)
        response = self.predict(request)
        usage = self.usage_by_request[request.id]
        return response, None if usage is None else usage.to_dict()


def replay_browsergym_model(run: BrowserGymModelRun, *, rerun=False):
    """Verify an archived model run and optionally apply its recorded decisions offline."""
    verified = _validated_model_evidence(run)
    trace = verified.trace
    receipt = {**verified.summary(), "verified_calls": len(verified.calls), "rerun": None}
    if rerun:
        recorded = verified.response_provider()
        if verified.usage is not None:
            recorded = _MeasuredRecordedProvider(
                recorded.provider_id,
                recorded.model_id,
                recorded.records,
                {record.request_id: record.usage for record in verified.usage.records},
            )
        settings = verified._settings
        actual = run_browsergym_model(
            trace.dataset,
            trace.plan,
            verified.source_suite,
            recorded,
            max_calls=settings.max_calls,
            max_case_calls=settings.max_case_calls,
            visual=settings.visual,
            token_budget=settings.token_budget,
            cost_budget=settings.cost_budget,
            record_usage=verified.usage is not None,
            prices=None if verified.usage is None else verified.usage.prices,
        )
        receipt["rerun"] = {
            "model_run_id": actual.id,
            "trace_id": actual.trace.id,
            "equal": actual.id == verified.id,
        }
    return receipt
