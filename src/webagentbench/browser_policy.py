"""Typed model decisions and portable evidence for local browser fixtures."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol

from .benchmark import Answer, BenchmarkDataset
from .browser import (
    _MAX_CASES,
    _MAX_FILE_BYTES,
    _MAX_FILES,
    _MAX_TOTAL_BYTES,
    DEFAULT_TIMEOUT_MS,
    BrowserOutcome,
    BrowserPlan,
    BrowserRun,
    _bounded_read,
    _digest,
    _fixture_path,
    _open_chromium,
    _validate_timeout,
)
from .browser_episode import (
    EPISODE_SCHEMA_VERSION,
    EpisodePolicy,
    _list,
    _name,
    _PolicyAction,
    _Rule,
    _Transition,
)
from .browser_policy_usage import (
    BrowserPolicyPrices,
    _TokenUsage,
    _UsageLedger,
    _UsageRecord,
)
from .browser_policy_visual import (
    BrowserPolicyImage,
    BrowserPolicyViewport,
    _policy_screenshot,
    _PolicyImages,
)
from .browser_report import _read_run, _validated_plan
from .model import _fields, _label, fingerprint, json_text, load_json

_VERSION = 1
_FORMAT = "webagentbench.browser-policy.v1"
_MAX_CASE_CALLS = 16
_MAX_CALLS = 128
_MAX_OPTIONS = 32
_MAX_PROVIDER_BYTES = 128 << 10
_MAX_REQUEST_BYTES = 16 << 10
_MAX_BUNDLE_BYTES = 40 << 20


def _version(data, fields, label):
    _fields(data, {"schema_version", *fields}, label)
    if type(data["schema_version"]) is not int or data["schema_version"] != _VERSION:
        raise ValueError(f"Unsupported {label} schema version")


def _limit(value, high, label):
    if type(value) is not int or not 1 <= value <= high:
        raise ValueError(f"{label} must be an integer between 1 and {high}")
    return value


def _read_json(path, maximum):
    try:
        return load_json(_bounded_read(Path(path), maximum).decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError("Browser policy input is not valid JSON") from error


def _provider_labels(provider, model):
    labels = (_label(provider, "Browser policy provider"), _label(model, "Browser policy model"))
    if any(
        len(label) > 128 or not label.isprintable() or label.strip() != label for label in labels
    ):
        raise ValueError(
            "Browser policy provider and model must be printable labels of at most 128 characters"
        )
    return labels


@dataclass(frozen=True)
class _CasePolicy:
    case_id: str
    max_calls: int
    actions: tuple[tuple[str, _PolicyAction], ...]

    def to_dict(self):
        return {
            "case_id": self.case_id,
            "max_calls": self.max_calls,
            "actions": [{"id": name, "action": action.to_dict()} for name, action in self.actions],
        }


@dataclass(frozen=True)
class BrowserPolicySpec:
    """A plan-bound budget and finite set of typed action options for every case."""

    plan_id: str
    max_calls: int
    cases: tuple[_CasePolicy, ...]

    @classmethod
    def load(cls, path: Path, *, plan=None):
        """Read a local model policy specification, optionally binding it to a plan."""
        return cls.from_dict(_read_json(path, _MAX_FILE_BYTES), plan=plan)

    @classmethod
    def from_dict(cls, data, *, plan=None):
        """Validate a versioned browser model policy specification."""
        _version(data, {"plan_id", "max_calls", "cases"}, "Browser policy specification")
        plan_id = _digest(data["plan_id"], "Browser policy plan checksum")
        maximum = _limit(data["max_calls"], _MAX_CALLS, "Total model calls")
        cases = {}
        for raw in _list(data["cases"], 1, _MAX_CASES, "Browser policy cases"):
            _fields(raw, {"case_id", "max_calls", "actions"}, "Model policy case")
            case_id = _label(raw["case_id"], "Browser policy case ID")
            if len(case_id) > 256 or case_id in cases:
                raise ValueError("Browser policy case IDs must be unique and up to 256 characters")
            case_maximum = _limit(raw["max_calls"], _MAX_CASE_CALLS, "Per-case model calls")
            actions = {}
            for option in _list(raw["actions"], 1, _MAX_OPTIONS, "Allowed model actions"):
                _fields(option, {"id", "action"}, "Allowed model action")
                name = _name(option["id"], "Allowed action ID")
                if name in actions:
                    raise ValueError(f"Duplicate model action ID {name!r}")
                body = option["action"]
                provisional = (
                    {body["value_from"]}
                    if isinstance(body, dict) and isinstance(body.get("value_from"), str)
                    else set()
                )
                actions[name] = _PolicyAction.from_dict(body, provisional)
            cases[case_id] = _CasePolicy(case_id, case_maximum, tuple(sorted(actions.items())))
        spec = cls(plan_id, maximum, tuple(cases[key] for key in sorted(cases)))
        if plan is not None:
            spec.require_plan(plan)
        return spec

    def require_plan(self, plan: BrowserPlan):
        """Bind the request and action sources to a verified episode plan."""
        if plan.schema_version != EPISODE_SCHEMA_VERSION or self.plan_id != plan.id:
            raise ValueError("Browser policy specification must match an episode plan")
        if tuple(case.case_id for case in self.cases) != tuple(task.case_id for task in plan.tasks):
            raise ValueError(
                "Browser policy specification must cover each planned case exactly once"
            )
        for case, task in zip(self.cases, plan.tasks, strict=True):
            names = {signal.name for signal in task.observations}
            if any(
                action.source is not None and action.source not in names
                for _, action in case.actions
            ):
                raise ValueError(
                    f"Browser policy case {case.case_id!r} has an undeclared action source"
                )

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    def to_dict(self):
        return {
            "schema_version": _VERSION,
            "plan_id": self.plan_id,
            "max_calls": self.max_calls,
            "cases": [case.to_dict() for case in self.cases],
        }


@dataclass(frozen=True)
class BrowserPolicyRequest:
    """The declared observation values and allowed actions supplied to local inference."""

    dataset_id: str
    plan_id: str
    policy_id: str
    case_id: str
    page: str
    step: int
    call_index: int
    observations: tuple[tuple[str, str, Answer | None], ...]
    actions: tuple[tuple[str, _PolicyAction], ...]
    image: BrowserPolicyImage | None = None

    def _payload(self):
        payload = {
            "schema_version": _VERSION,
            "dataset_id": self.dataset_id,
            "plan_id": self.plan_id,
            "policy_id": self.policy_id,
            "case_id": self.case_id,
            "page": self.page,
            "step": self.step,
            "call_index": self.call_index,
            "observations": [
                {"name": name, "type": kind, "value": value}
                for name, kind, value in self.observations
            ],
            "actions": [{"id": name, "action": action.to_dict()} for name, action in self.actions],
        }
        if self.image is not None:
            payload["image"] = self.image.to_dict()
        return payload

    @cached_property
    def id(self):
        return fingerprint(self._payload())

    def to_dict(self):
        payload = self._payload()
        return {**payload, "request_id": fingerprint(payload)}


def _response(request_id, action_id):
    return {"schema_version": _VERSION, "request_id": request_id, "action_id": action_id}


class BrowserPolicyProvider(Protocol):
    """Protocol for trusted, synchronous model inference over fixture observations."""

    provider_id: str
    model_id: str

    def predict(self, request: BrowserPolicyRequest) -> dict:
        """Return the versioned request checksum and an allowed action ID or null."""
        ...


@dataclass(frozen=True)
class RecordedBrowserPolicyProvider:
    """Deterministic local inference by exact lookup of a recorded request checksum."""

    provider_id: str
    model_id: str
    records: tuple[tuple[str, str | None], ...]

    @classmethod
    def load(cls, path: Path):
        """Read an offline response table from local JSON."""
        return cls.from_dict(_read_json(path, _MAX_PROVIDER_BYTES))

    @classmethod
    def from_dict(cls, data):
        """Validate a versioned provider response table."""
        _version(data, {"provider", "model", "records"}, "Browser policy responses")
        provider, model = _provider_labels(data["provider"], data["model"])
        records = {}
        for item in _list(data["records"], 0, _MAX_CALLS, "Recorded model responses"):
            _fields(item, {"request_id", "action_id"}, "Recorded model response")
            request_id = _digest(item["request_id"], "Recorded model request checksum")
            if request_id in records:
                raise ValueError("Recorded model responses contain duplicate request IDs")
            name = item["action_id"]
            records[request_id] = None if name is None else _name(name, "Recorded action ID")
        return cls(provider, model, tuple(sorted(records.items())))

    def to_dict(self):
        return {
            "schema_version": _VERSION,
            "provider": self.provider_id,
            "model": self.model_id,
            "records": [
                {"request_id": request_id, "action_id": action_id}
                for request_id, action_id in self.records
            ],
        }

    def predict(self, request: BrowserPolicyRequest) -> dict:
        """Return a stored response only when all typed request fields match."""
        request_id = request.id
        responses = dict(self.records)
        if request_id not in responses:
            raise ValueError(f"Recorded model response is missing for request {request_id}")
        return _response(request_id, responses[request_id])


@dataclass(frozen=True)
class _PolicyCall:
    request: BrowserPolicyRequest
    action_id: str | None

    def to_dict(self):
        request = self.request.to_dict()
        return {"request": request, "response": _response(request["request_id"], self.action_id)}


def _state(index):
    return f"model-{index:02d}"


def _working_plan(plan, spec):
    tasks = []
    for task, case in zip(plan.tasks, spec.cases, strict=True):
        states = tuple(
            (_state(index), ()) for index in range(min(case.max_calls, task.max_steps) + 1)
        )
        tasks.append(replace(task, policy=EpisodePolicy(_state(0), states)))
    return replace(plan, tasks=tuple(tasks))


class _Decisions:
    def __init__(
        self, source_plan, spec, predict, *, predict_before=None, viewport=None, recorded_image=None
    ):
        self.source_plan = source_plan
        self.spec = spec
        self.spec_id = spec.id
        self.plan_id = source_plan.id
        self.predict = predict
        self.predict_before = predict_before
        self.images = None if viewport is None else _PolicyImages(viewport)
        self.recorded_image = recorded_image
        self.calls = []
        self.stops = {}
        self.selected = {case.case_id: {} for case in spec.cases}
        self.cases = {case.case_id: case for case in spec.cases}

    def decide(self, task, page, state, frame, index, *, deadline=None, browser_page=None):
        task._validate_frame(frame)
        decision, reason, result = task._evaluate(state, frame, index)
        if reason != "no_matching_rule":
            return decision, reason, result

        case = self.cases[task.case_id]
        call_index = len(self.calls)
        if index >= case.max_calls or call_index >= self.spec.max_calls:
            self.stops[task.case_id] = (
                "case_call_budget" if index >= case.max_calls else "total_call_budget"
            )
            return None, "no_matching_rule", None
        image = None
        if self.images is not None:
            if self.recorded_image is not None:
                image = self.recorded_image(call_index)
            elif browser_page is not None and deadline is not None:
                png = _policy_screenshot(browser_page, page, task, frame, deadline)
                image = BrowserPolicyImage(self.images.viewport, png)
            else:
                raise ValueError("Visual policy decisions require a verified browser capture")
            image = self.images.add(image)
        request = BrowserPolicyRequest(
            self.source_plan.dataset_id,
            self.plan_id,
            self.spec_id,
            task.case_id,
            page,
            index,
            call_index,
            tuple(
                (name, signal.observation.kind, value)
                for (name, value), signal in zip(frame, task.observations, strict=True)
            ),
            case.actions,
            image,
        )
        if len(json_text(request.to_dict())) > _MAX_REQUEST_BYTES:
            raise ValueError("Typed model request exceeds the per-call byte budget")
        if self.predict_before is None or deadline is None:
            response = self.predict(request)
        else:
            response = self.predict_before(request, deadline)
        _version(response, {"request_id", "action_id"}, "Browser policy decision")
        if response["request_id"] != request.id:
            raise ValueError("Browser policy response does not match its typed request")
        action_id = response["action_id"]
        options = dict(case.actions)
        if action_id is not None and (not isinstance(action_id, str) or action_id not in options):
            raise ValueError("Browser policy response must select a declared action ID or null")
        if image is not None and action_id is not None and browser_page is not None:
            if _policy_screenshot(browser_page, page, task, frame, deadline) != image.png:
                raise ValueError(
                    "Browser policy screenshot changed while waiting for the model decision"
                )
        self.calls.append(_PolicyCall(request, action_id))
        if action_id is None:
            self.stops[task.case_id] = "model_abstained"
            return None, "no_matching_rule", None
        choice = options[action_id]
        next_state = _state(index + 1)
        self.selected[task.case_id][state] = (_Rule((), choice, next_state),)
        action = choice.resolve(dict(frame))
        if action is None:
            self.stops[task.case_id] = "missing_action_value"
            return None, "missing_action_value", None
        return _Transition(0, action, next_state), None, None

    def compile(self, working_plan):
        tasks = []
        for task in working_plan.tasks:
            selected = self.selected[task.case_id]
            policy = EpisodePolicy(
                _state(0),
                tuple((state, selected.get(state, ())) for state, _ in task.policy.states),
            )
            tasks.append(replace(task, policy=policy))
        return replace(working_plan, tasks=tuple(tasks))


@dataclass(frozen=True)
class BrowserPolicyEvidence:
    """Verified browser outcomes, the exact inference exchange, and portable fixture inputs."""

    dataset: BenchmarkDataset
    plan: BrowserPlan
    spec: BrowserPolicySpec
    provider_id: str
    model_id: str
    calls: tuple[_PolicyCall, ...]
    stops: tuple[tuple[str, str], ...]
    compiled_plan: BrowserPlan
    run: BrowserRun
    viewport: BrowserPolicyViewport | None = None
    usage: _UsageLedger | None = None

    def _report(self):
        report = {
            "format": _FORMAT,
            "dataset_id": self.dataset.id,
            "plan_id": self.plan.id,
            "compiled_plan_id": self.compiled_plan.id,
            "spec": self.spec.to_dict(),
            "provider": {"id": self.provider_id, "model": self.model_id},
            "calls": [call.to_dict() for call in self.calls],
            "stops": dict(self.stops),
            "run": self.run.to_dict(),
        }
        if self.viewport is not None:
            report["visual"] = self.viewport.to_dict()
        if self.usage is not None:
            report["usage"] = self.usage.to_dict()
        return report

    @cached_property
    def id(self):
        return fingerprint(self._report())

    def to_dict(self):
        """Return all verified decisions and outcomes without the bundled fixture bytes."""
        report = self._report()
        return {**report, "evidence_id": fingerprint(report)}

    def screenshot(self, case_id: str, step: int) -> bytes:
        """Return the exact PNG used for the selected model decision."""
        if type(step) is not int:
            raise ValueError("Policy screenshot steps require a zero-based integer")
        for call in self.calls:
            request = call.request
            if request.case_id == case_id and request.step == step and request.image is not None:
                return request.image.png
        raise ValueError("No policy screenshot for the requested case and step")

    def response_provider(self):
        """Build an exact offline lookup provider from the captured exchanges."""
        return RecordedBrowserPolicyProvider.from_dict(
            {
                "schema_version": _VERSION,
                "provider": self.provider_id,
                "model": self.model_id,
                "records": [
                    {"request_id": call.request.id, "action_id": call.action_id}
                    for call in self.calls
                ],
            }
        )

    def save(self, path: Path):
        """Verify this evidence and atomically write a portable file."""
        _save(self, Path(path))

    @classmethod
    def load(cls, path: Path):
        """Read portable evidence and verify every recorded request, decision, and outcome."""
        return _load(Path(path))


def _evidence(dataset, plan, spec, identity, controller, compiled, run):
    return BrowserPolicyEvidence(
        dataset,
        plan,
        spec,
        *identity,
        tuple(controller.calls),
        tuple(sorted(controller.stops.items())),
        compiled,
        run,
        None if controller.images is None else controller.images.viewport,
    )


def run_browser_policy(
    dataset: BenchmarkDataset,
    plan: BrowserPlan,
    spec: BrowserPolicySpec,
    provider: BrowserPolicyProvider,
    *,
    timeout_ms=DEFAULT_TIMEOUT_MS,
    viewport: BrowserPolicyViewport | None = None,
    record_usage: bool = False,
    prices: BrowserPolicyPrices | None = None,
) -> BrowserPolicyEvidence:
    """Run bounded model decisions inside the existing local Chromium fixture sandbox."""
    _validate_timeout(timeout_ms)
    dataset = BenchmarkDataset.from_dict(dataset.to_dict())
    plan = _validated_plan(dataset, plan)
    spec = BrowserPolicySpec.from_dict(spec.to_dict(), plan=plan)
    if viewport is not None and not isinstance(viewport, BrowserPolicyViewport):
        raise ValueError("Visual policies require a BrowserPolicyViewport")
    if type(record_usage) is not bool:
        raise ValueError("Model usage capture requires a boolean flag")
    if prices is not None and not isinstance(prices, BrowserPolicyPrices):
        raise ValueError("Model usage pricing requires a BrowserPolicyPrices rate card")
    if isinstance(provider, RecordedBrowserPolicyProvider):
        provider = RecordedBrowserPolicyProvider.from_dict(provider.to_dict())
    identity = _provider_labels(provider.provider_id, provider.model_id)
    capture = record_usage or prices is not None
    records = []
    predict_before = getattr(provider, "predict_before", None)
    if capture:
        measured_predict = getattr(provider, "predict_with_usage_before", None)
        if not callable(measured_predict):
            raise ValueError("Model usage capture requires a usage-aware browser policy provider")

        def predict_with_usage(request, deadline):
            response, usage = measured_predict(request, deadline)
            records.append(
                _UsageRecord(request.id, fingerprint(response), _TokenUsage.from_dict(usage))
            )
            return response

        predict_before = predict_with_usage
    working = _working_plan(plan, spec)
    controller = _Decisions(
        plan,
        spec,
        provider.predict,
        predict_before=predict_before,
        viewport=viewport,
    )
    options = {} if viewport is None else {"viewport": viewport.size}
    with _open_chromium(working, episode_policy=controller.decide, **options) as (
        chromium,
        execute,
    ):
        outcomes = tuple(execute(task, timeout_ms) for task in working.tasks)
    compiled = _validated_plan(dataset, controller.compile(working))
    result = BrowserRun(
        dataset.id, compiled.id, chromium, timeout_ms, outcomes, compiled.schema_version
    )
    evidence = _evidence(dataset, plan, spec, identity, controller, compiled, result)
    if capture:
        evidence = replace(evidence, usage=_UsageLedger(tuple(records), prices))
    return _verify(dataset, plan, evidence.to_dict(), images=controller.images)


def _verify(dataset, plan, report, *, images=None):
    visual_fields = {"visual"} if isinstance(report, dict) and "visual" in report else set()
    usage_fields = {"usage"} if isinstance(report, dict) and "usage" in report else set()
    _fields(
        report,
        {
            "format",
            "dataset_id",
            "plan_id",
            "compiled_plan_id",
            "spec",
            "provider",
            "calls",
            "stops",
            "run",
            "evidence_id",
            *visual_fields,
            *usage_fields,
        },
        "Browser policy evidence",
    )
    if (
        report["format"] != _FORMAT
        or report["dataset_id"] != dataset.id
        or report["plan_id"] != plan.id
    ):
        raise ValueError("Browser policy evidence does not match its dataset and episode plan")
    spec = BrowserPolicySpec.from_dict(report["spec"], plan=plan)
    viewport = BrowserPolicyViewport.from_dict(report["visual"]) if visual_fields else None
    if viewport != (None if images is None else images.viewport):
        raise ValueError(
            "Browser policy screenshot inventory does not match its visual configuration"
        )
    identity_record = report["provider"]
    _fields(identity_record, {"id", "model"}, "Browser policy provider identity")
    identity = _provider_labels(identity_record["id"], identity_record["model"])
    raw_calls = _list(report["calls"], 0, spec.max_calls, "Browser policy inference records")
    calls = iter(raw_calls)

    def recorded(request):
        call = next(calls, None)
        _fields(call, {"request", "response"}, "Recorded browser policy call")
        if json_text(call["request"]) != json_text(request.to_dict()):
            raise ValueError("Recorded model request differs from the verified episode observation")
        return call["response"]

    def recorded_image(index):
        record = raw_calls[index] if index < len(raw_calls) else None
        _fields(record, {"request", "response"}, "Recorded visual policy call")
        request = record["request"]
        identity = request.get("image") if isinstance(request, dict) else None
        return images.resolve(identity)

    working = _working_plan(plan, spec)
    run_report = report["run"]
    raw_outcomes = run_report.get("outcomes") if isinstance(run_report, dict) else None
    outcomes = _list(raw_outcomes, len(working.tasks), len(working.tasks), "Model policy outcomes")
    documents = {fixture.path for fixture in plan.fixtures if fixture.resource[1] == "document"}
    controller = _Decisions(plan, spec, recorded, viewport=viewport, recorded_image=recorded_image)
    for task, raw in zip(working.tasks, outcomes, strict=True):
        outcome = BrowserOutcome._from_dict(raw)
        if outcome.case_id != task.case_id or outcome.episode is None:
            raise ValueError("Model policy outcome does not match its planned case")
        for index, step in enumerate(outcome.episode.steps):
            if step.state != _state(index) or step.page not in documents or index > task.max_steps:
                raise ValueError("Model policy step has an invalid state, fixture, or action index")
            if index >= len(task.policy.states):
                raise ValueError("Model policy step exceeds its case call budget")
            expected, _, _ = controller.decide(
                task, step.page, step.state, step.observations, index
            )
            if expected != step.decision:
                raise ValueError("Recorded response does not produce the verified browser decision")
    if next(calls, None) is not None:
        raise ValueError("Browser policy evidence has calls outside the verified episode trace")
    if images is not None and controller.images.images.keys() != images.images.keys():
        raise ValueError("Browser policy screenshot inventory contains unreferenced PNGs")
    compiled = _validated_plan(dataset, controller.compile(working))
    run, _, _ = _read_run(compiled, run_report, role="Model policy", allow_partial=False)
    result = _evidence(dataset, plan, spec, identity, controller, compiled, run)
    if usage_fields:
        result = replace(result, usage=_UsageLedger.from_dict(report["usage"], result.calls))
    if json_text(result.to_dict()) != json_text(report):
        raise ValueError("Browser policy evidence identity differs from its verified contents")
    return result


def _load(path):
    bundle = _read_json(path, _MAX_BUNDLE_BYTES)
    image_fields = {"images"} if isinstance(bundle, dict) and "images" in bundle else set()
    _fields(
        bundle,
        {"dataset", "plan", "assets", "evidence", *image_fields},
        "Portable browser policy evidence",
    )
    dataset = BenchmarkDataset.from_dict(bundle["dataset"])
    plan_doc = bundle["plan"]
    _fields(plan_doc, {"schema_version", "dataset_id", "fixtures", "tasks"}, "Portable policy plan")
    fixtures = _list(plan_doc["fixtures"], 1, _MAX_FILES, "Portable policy fixtures")
    paths = {}
    for item in fixtures:
        _fields(item, {"path", "sha256"}, "Portable policy fixture")
        path = _fixture_path(item["path"])
        if path in paths:
            raise ValueError("Portable policy plan has duplicate fixture paths")
        paths[path] = _digest(item["sha256"], "Portable policy fixture digest")
    assets = bundle["assets"]
    _fields(assets, set(paths.values()), "Portable policy asset inventory")
    bodies = {}
    size = 0
    for digest, encoded in assets.items():
        if not isinstance(encoded, str) or len(encoded) > 4 * ((_MAX_FILE_BYTES + 2) // 3):
            raise ValueError("Portable policy fixture exceeds its encoded byte budget")
        try:
            body = b64decode(encoded, validate=True)
        except (Base64Error, ValueError) as error:
            raise ValueError("Portable policy fixture is not valid base64") from error
        size += len(body)
        if size > _MAX_TOTAL_BYTES or len(body) > _MAX_FILE_BYTES:
            raise ValueError("Portable policy fixtures exceed their decoded byte budget")
        if b64encode(body).decode("ascii") != encoded:
            raise ValueError("Portable policy fixture is not canonical base64")
        bodies[digest] = body
    plan = BrowserPlan._from_manifest(plan_doc, lambda path: bodies[paths[path]])
    plan.require_dataset(dataset)
    if json_text(plan_doc) != json_text(plan.to_dict()) or json_text(
        bundle["dataset"]
    ) != json_text(dataset.to_dict()):
        raise ValueError("Portable browser policy plan or dataset is not canonical")
    report = bundle["evidence"]
    visual = isinstance(report, dict) and "visual" in report
    if visual != bool(image_fields):
        raise ValueError("Portable policy screenshot inventory must match its visual configuration")
    images = (
        _PolicyImages.decode(BrowserPolicyViewport.from_dict(report["visual"]), bundle["images"])
        if visual
        else None
    )
    return _verify(dataset, plan, report, images=images)


def _evidence_images(evidence):
    images = None if evidence.viewport is None else _PolicyImages(evidence.viewport)
    for call in evidence.calls:
        image = call.request.image
        if image is not None:
            if images is None:
                raise ValueError("Browser policy screenshot requires a declared capture viewport")
            images.add(image)
    return images


def _save(evidence, path):
    images = _evidence_images(evidence)
    verified = _verified_evidence(evidence, images=images)
    bundle = {
        "dataset": verified.dataset.to_dict(),
        "plan": verified.plan.to_dict(),
        "assets": {
            fixture.digest: b64encode(fixture.body).decode("ascii")
            for fixture in verified.plan.fixtures
        },
        "evidence": verified.to_dict(),
    }
    if images is not None:
        bundle["images"] = images.encode()
    data = json_text(bundle).encode("ascii") + b"\n"
    if len(data) > _MAX_BUNDLE_BYTES:
        raise ValueError("Portable browser policy evidence exceeds its byte budget")
    temporary = None
    try:
        with NamedTemporaryFile(
            "wb", dir=path.parent, prefix=".browser-policy-", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _verified_evidence(evidence, *, images=None):
    if not isinstance(evidence, BrowserPolicyEvidence):
        raise ValueError("Browser policy verification requires BrowserPolicyEvidence")
    dataset = BenchmarkDataset.from_dict(evidence.dataset.to_dict())
    plan = _validated_plan(dataset, evidence.plan)
    if images is None and evidence.viewport is not None:
        images = _evidence_images(evidence)
    return _verify(dataset, plan, evidence.to_dict(), images=images)


def replay_browser_policy(evidence: BrowserPolicyEvidence, *, rerun=False):
    """Verify recorded decisions and optionally reproduce them in a fresh Chromium run."""
    images = _evidence_images(evidence)
    verified = _verified_evidence(evidence, images=images)
    receipt = {
        "evidence_id": verified.id,
        "compiled_plan_id": verified.compiled_plan.id,
        "run_id": verified.run.to_dict()["run_id"],
        "verified_calls": len(verified.calls),
        "rerun": None,
    }
    if images is not None:
        receipt["verified_images"] = len(images.images)
    if verified.usage is not None:
        receipt["verified_usage_records"] = len(verified.usage.records)
    if rerun:
        actual = run_browser_policy(
            verified.dataset,
            verified.plan,
            verified.spec,
            verified.response_provider(),
            timeout_ms=verified.run.timeout_ms,
            viewport=verified.viewport,
        )
        if verified.usage is not None and actual.calls == verified.calls:
            actual = replace(actual, usage=verified.usage)
        receipt["rerun"] = {
            "evidence_id": actual.id,
            "run_id": actual.run.to_dict()["run_id"],
            "equal": actual.id == verified.id,
            "same_browser_version": actual.run.browser_version == verified.run.browser_version,
        }
    return receipt
