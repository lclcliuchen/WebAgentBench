"""Run deterministic plans against content-addressed local browser fixtures."""

import math
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from time import monotonic

from .benchmark import Answer, BenchmarkDataset, RecordedPredictions, _answer
from .browser_episode import (
    _EPISODE_ERRORS,
    _MAX_CASE_TRACE_BYTES,
    EPISODE_SCHEMA_VERSION,
    EpisodeStep,
    EpisodeTask,
    EpisodeTrace,
    _verify_episode,
)
from .browser_types import _MAX_ACTIONS, _MAX_TEXT, _Action, _Observation
from .model import _fields, _label, fingerprint, json_text, load_json

BROWSER_SCHEMA_VERSION = 1
DEFAULT_TIMEOUT_MS = 10_000
_MAX_CASES = 256
_MAX_FILES = 128
_MAX_FILE_BYTES = 2 << 20
_MAX_TOTAL_BYTES = 16 << 20
_MAX_TRACE_BYTES = 72 << 20
_ORIGIN = "https://webagentbench-fixtures.invalid"
_PATH = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)*[A-Za-z0-9][A-Za-z0-9_.-]*")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PLAN_FIELDS = frozenset({"schema_version", "dataset_id", "fixtures", "tasks"})
_FIXTURE_FIELDS = frozenset({"path", "sha256"})
_TASK_FIELDS = frozenset({"id", "page", "actions", "observation"})
_OUTCOME_FIELDS = frozenset(
    {"id", "page", "completed_actions", "value", "status"}
)
_OUTCOME_EPISODE_FIELDS = _OUTCOME_FIELDS | {"episode"}
_OUTCOME_ABSTAINED_FIELDS = _OUTCOME_FIELDS | {"error", "stage"}
_OUTCOME_ABSTAINED_EPISODE_FIELDS = _OUTCOME_EPISODE_FIELDS | {"error", "stage"}
_OUTCOME_STAGES = ("navigation", "action", "observation")
_OUTCOME_STAGES_POLICY = (*_OUTCOME_STAGES, "policy")
_OUTCOME_ERRORS = (
    "timeout",
    "browser_error",
    "outside_fixture",
    "observation_too_long",
    "invalid_number",
)
_OUTCOME_ERRORS_EPISODE = tuple(_EPISODE_ERRORS - {"success"})
_RESOURCES = {
    ".html": ("text/html; charset=utf-8", "document"),
    ".htm": ("text/html; charset=utf-8", "document"),
    ".css": ("text/css; charset=utf-8", "stylesheet"),
    ".js": ("text/javascript; charset=utf-8", "script"),
    ".png": ("image/png", "image"),
    ".svg": ("image/svg+xml", "image"),
    ".jpg": ("image/jpeg", "image"),
    ".jpeg": ("image/jpeg", "image"),
    ".webp": ("image/webp", "image"),
}
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
        "sandbox allow-scripts allow-same-origin allow-forms"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _bounded_read(path: Path, limit: int) -> bytes:
    with path.open("rb") as handle:
        payload = handle.read(limit + 1)
    if len(payload) > limit:
        raise ValueError(f"{path.name} exceeds the {limit}-byte limit")
    return payload


def _local_fixture_root(path: Path) -> Path:
    root = Path(path).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Fixture root must be a directory")
    return root


def _read_local_fixture(root: Path, path: str) -> bytes:
    source = (root / path).resolve(strict=True)
    if not source.is_relative_to(root) or not source.is_file():
        raise ValueError(f"Fixture must be a regular file inside the fixture directory: {path!r}")
    return _bounded_read(source, _MAX_FILE_BYTES)


def _digest(value, field_name):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 digest")
    return value


def _fixture_suffix(value):
    name = value.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


def _fixture_path(value):
    if not isinstance(value, str) or len(value) > 256 or not _PATH.fullmatch(value):
        raise ValueError("Fixture path must be a relative path with plain filename segments")
    if _fixture_suffix(value) not in _RESOURCES:
        raise ValueError(f"Unsupported fixture file type {value!r}")
    return value


@dataclass(frozen=True)
class _Fixture:
    path: str
    digest: str
    body: bytes = field(repr=False)

    @cached_property
    def resource(self):
        return _RESOURCES[_fixture_suffix(self.path)]

    @classmethod
    def load(cls, data, read_fixture):
        _fields(data, _FIXTURE_FIELDS, "Browser fixture")
        path = _fixture_path(data["path"])
        digest = _digest(data["sha256"], f"Digest of fixture {path!r}")
        body = read_fixture(path)
        if not isinstance(body, bytes) or len(body) > _MAX_FILE_BYTES:
            raise ValueError(f"Fixture exceeds the {_MAX_FILE_BYTES}-byte limit: {path!r}")
        if sha256(body).hexdigest() != digest:
            raise ValueError(f"Fixture checksum mismatch: {path!r}")
        return cls(path, digest, body)

    def to_dict(self):
        return {"path": self.path, "sha256": self.digest}


@dataclass(frozen=True, slots=True)
class _Task:
    case_id: str
    page: str
    actions: tuple[_Action, ...]
    observation: _Observation

    @classmethod
    def from_dict(cls, data):
        _fields(data, _TASK_FIELDS, "Browser task")
        case_id = _label(data["id"], "Browser task ID")
        actions = data["actions"]
        if len(case_id) > 256:
            raise ValueError("Browser task ID exceeds 256 characters")
        if not isinstance(actions, list) or len(actions) > _MAX_ACTIONS:
            raise ValueError(f"Browser task actions must be a list of up to {_MAX_ACTIONS} actions")
        return cls(
            case_id,
            _fixture_path(data["page"]),
            tuple(map(_Action.from_dict, actions)),
            _Observation.from_dict(data["observation"]),
        )

    def to_dict(self):
        return {
            "id": self.case_id,
            "page": self.page,
            "actions": [action.to_dict() for action in self.actions],
            "observation": self.observation.to_dict(),
        }


@dataclass(frozen=True)
class BrowserPlan:
    """A validated browser plan with an immutable snapshot of its fixture files."""

    dataset_id: str
    fixtures: tuple[_Fixture, ...]
    tasks: tuple[_Task | EpisodeTask, ...]
    schema_version: int = BROWSER_SCHEMA_VERSION

    @classmethod
    def load(cls, path: Path, *, fixture_root: Path | None = None):
        path = Path(path)
        root = _local_fixture_root(path.parent if fixture_root is None else fixture_root)
        data = load_json(_bounded_read(path, _MAX_FILE_BYTES).decode("utf-8"))
        return cls._from_manifest(data, lambda filename: _read_local_fixture(root, filename))

    @classmethod
    def from_fixtures(
        cls,
        dataset: BenchmarkDataset,
        fixture_root: Path,
        fixture_paths: list[str] | tuple[str, ...],
        tasks: list[dict],
        *,
        schema_version: int = EPISODE_SCHEMA_VERSION,
    ) -> "BrowserPlan":
        """Seal local fixtures and typed tasks into an ordinary browser plan.

        Args:
            dataset: Scoring dataset whose case IDs the tasks use.
            fixture_root: Directory that contains every declared fixture file.
            fixture_paths: Relative paths to the files to snapshot.
            tasks: Task declarations in the selected plan schema.
            schema_version: Episode plan version by default, or fixed-action version 1.

        Returns:
            An immutable plan whose manifest contains the captured file hashes.

        Raises:
            ValueError: The fixture list, size, schema, or dataset binding is invalid.
        """
        if not isinstance(dataset, BenchmarkDataset):
            raise ValueError("Browser plan authoring requires a BenchmarkDataset")
        if (
            not isinstance(fixture_paths, (list, tuple))
            or not 1 <= len(fixture_paths) <= _MAX_FILES
        ):
            raise ValueError(f"Browser plan requires 1 to {_MAX_FILES} fixture paths")
        root = _local_fixture_root(fixture_root)
        contents = {}
        total_bytes = 0
        for candidate in fixture_paths:
            path = _fixture_path(candidate)
            if path in contents:
                raise ValueError(f"Duplicate fixture path {path!r}")
            body = _read_local_fixture(root, path)
            total_bytes += len(body)
            if total_bytes > _MAX_TOTAL_BYTES:
                raise ValueError(f"Plan fixtures exceed the {_MAX_TOTAL_BYTES}-byte limit")
            contents[path] = body
        manifest = {
            "schema_version": schema_version,
            "dataset_id": dataset.id,
            "fixtures": [
                {"path": path, "sha256": sha256(body).hexdigest()}
                for path, body in contents.items()
            ],
            "tasks": tasks,
        }
        plan = cls._from_manifest(manifest, contents.__getitem__)
        plan.require_dataset(dataset)
        return plan

    @classmethod
    def _from_manifest(cls, data, read_fixture):
        _fields(data, _PLAN_FIELDS, "Browser plan")
        version = data["schema_version"]
        if type(version) is not int or version not in (
            BROWSER_SCHEMA_VERSION,
            EPISODE_SCHEMA_VERSION,
        ):
            raise ValueError(
                f"Browser plan schema_version must be {BROWSER_SCHEMA_VERSION} or {EPISODE_SCHEMA_VERSION}"
            )
        dataset_id = _digest(data["dataset_id"], "Browser plan dataset_id")
        if not isinstance(data["fixtures"], list) or not 1 <= len(data["fixtures"]) <= _MAX_FILES:
            raise ValueError(f"Browser plan requires 1 to {_MAX_FILES} fixture files")
        if not isinstance(data["tasks"], list) or not 1 <= len(data["tasks"]) <= _MAX_CASES:
            raise ValueError(f"Browser plan requires 1 to {_MAX_CASES} tasks")

        fixtures = {}
        total_bytes = 0
        for item in data["fixtures"]:
            fixture = _Fixture.load(item, read_fixture)
            if fixture.path in fixtures:
                raise ValueError(f"Duplicate fixture path {fixture.path!r}")
            total_bytes += len(fixture.body)
            if total_bytes > _MAX_TOTAL_BYTES:
                raise ValueError(f"Plan fixtures exceed the {_MAX_TOTAL_BYTES}-byte limit")
            fixtures[fixture.path] = fixture
        documents = {
            path for path, fixture in fixtures.items() if fixture.resource[1] == "document"
        }
        tasks = {}
        task_type = _Task if version == BROWSER_SCHEMA_VERSION else EpisodeTask
        for item in data["tasks"]:
            task = task_type.from_dict(item)
            if task.case_id in tasks:
                raise ValueError(f"Duplicate browser task ID {task.case_id!r}")
            if task.page not in documents:
                raise ValueError(
                    f"Browser task page must reference a declared HTML fixture: {task.page!r}"
                )
            tasks[task.case_id] = task
        plan = cls(
            dataset_id,
            tuple(fixtures[path] for path in sorted(fixtures)),
            tuple(tasks[key] for key in sorted(tasks)),
            version,
        )
        if type(plan) is BrowserPlan:
            # The manifest parser has already checked every nested field.
            plan.__dict__["_manifest_validated"] = True
        return plan

    def to_dict(self):
        return {
            "schema_version": self.schema_version,
            "dataset_id": self.dataset_id,
            "fixtures": [fixture.to_dict() for fixture in self.fixtures],
            "tasks": [task.to_dict() for task in self.tasks],
        }

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    @cached_property
    def _task_ids(self):
        return frozenset(task.case_id for task in self.tasks)

    def require_dataset(self, dataset: BenchmarkDataset) -> None:
        dataset_id = dataset.id
        if self.dataset_id != dataset_id:
            raise ValueError(
                f"Browser plan dataset_id does not match benchmark dataset {dataset_id}"
            )
        unknown = self._task_ids - dataset._case_ids
        if unknown:
            raise ValueError(f"Browser task refers to unknown case {min(unknown)!r}")


@dataclass(frozen=True, slots=True)
class BrowserOutcome:
    """One observed value or an abstention with the stage and reason for failure."""

    case_id: str
    value: Answer | None
    completed_actions: int
    page: str
    error: str | None = None
    stage: str | None = None
    episode: EpisodeTrace | None = None

    @classmethod
    def _from_dict(cls, data):
        status = data.get("status") if isinstance(data, dict) else None
        episode = None
        if isinstance(data, dict) and "episode" in data:
            episode = EpisodeTrace._from_dict(data["episode"])
        if status == "recorded":
            _fields(
                data,
                _OUTCOME_EPISODE_FIELDS
                if episode is not None
                else _OUTCOME_FIELDS,
                "Recorded browser outcome",
            )
            value = _answer(data["value"], "Observed browser value")
            error = stage = None
        elif status == "abstained":
            _fields(
                data,
                _OUTCOME_ABSTAINED_EPISODE_FIELDS
                if episode is not None
                else _OUTCOME_ABSTAINED_FIELDS,
                "Abstained browser outcome",
            )
            error, stage = data["error"], data["stage"]
            stages = (
                _OUTCOME_STAGES_POLICY
                if episode is not None
                else _OUTCOME_STAGES
            )
            errors = (
                _OUTCOME_ERRORS_EPISODE
                if episode is not None
                else _OUTCOME_ERRORS
            )
            if data["value"] is not None or stage not in stages or error not in errors:
                raise ValueError("Invalid abstained browser outcome")
            value = None
        else:
            raise ValueError("Invalid browser outcome status")
        completed_actions = data["completed_actions"]
        if type(completed_actions) is not int or not 0 <= completed_actions <= _MAX_ACTIONS:
            raise ValueError("Invalid completed browser action count")
        return cls(
            _label(data["id"], "Browser outcome case ID"),
            value,
            completed_actions,
            _fixture_path(data["page"]),
            error,
            stage,
            episode,
        )

    def to_dict(self):
        result = {
            "id": self.case_id,
            "page": self.page,
            "completed_actions": self.completed_actions,
            "value": self.value,
            "status": "abstained" if self.error else "recorded",
        }
        if self.error:
            result.update(error=self.error, stage=self.stage)
        if self.episode is not None:
            result["episode"] = self.episode.to_dict()
        return result


@dataclass(frozen=True, slots=True)
class BrowserRun:
    """A set of browser outcomes that can be scored with the standard benchmark."""

    dataset_id: str
    plan_id: str
    browser_version: str
    timeout_ms: int
    outcomes: tuple[BrowserOutcome, ...]
    schema_version: int = BROWSER_SCHEMA_VERSION
    _validated_plan_id: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _run_id: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _prediction_id: str | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _outcomes_map: dict | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def _mark_validated(self, plan_id):
        object.__setattr__(self, "_validated_plan_id", plan_id)
        return self

    def _outcome_map(self):
        cached = self._outcomes_map
        if cached is None:
            cached = {item.case_id: item for item in self.outcomes}
            object.__setattr__(self, "_outcomes_map", cached)
        return cached

    def _prediction_id_value(self):
        cached = self._prediction_id
        if cached is None:
            cached = fingerprint(self.predictions.to_dict())
            object.__setattr__(self, "_prediction_id", cached)
        return cached

    def _run_id_value(self):
        cached = self._run_id
        if cached is None:
            self.to_dict()
            cached = self._run_id
        return cached

    @property
    def predictions(self):
        return RecordedPredictions(
            self.dataset_id,
            "webagentbench-browser-chromium",
            self.browser_version,
            tuple((row.case_id, row.value) for row in self.outcomes),
        )

    def to_dict(self):
        predictions = self.predictions
        prediction_data = predictions.to_dict()
        prediction_id = self._prediction_id
        if prediction_id is None:
            prediction_id = fingerprint(prediction_data)
            object.__setattr__(self, "_prediction_id", prediction_id)
        report = {
            "schema_version": self.schema_version,
            "plan_id": self.plan_id,
            "browser": {"engine": "chromium", "version": self.browser_version},
            "timeout_ms": self.timeout_ms,
            "prediction_id": prediction_id,
            "predictions": prediction_data,
            "outcomes": [outcome.to_dict() for outcome in self.outcomes],
        }
        run_id = self._run_id
        if run_id is None:
            run_id = fingerprint(report)
            object.__setattr__(self, "_run_id", run_id)
        return {**report, "run_id": run_id}


class _TaskError(ValueError):
    pass


def _local_routes(context, fixtures, *, route_websockets=True):
    def serve(route):
        request = route.request
        fixture = fixtures.get(request.url)
        if (
            fixture is None
            or request.method != "GET"
            or request.resource_type != fixture.resource[1]
        ):
            route.abort()
        else:
            route.fulfill(
                status=200,
                headers=_HEADERS,
                content_type=fixture.resource[0],
                body=fixture.body,
            )

    context.route("**/*", serve)
    if route_websockets:
        context.route_web_socket("**/*", lambda route: route.close())


def _remaining(deadline):
    time_ms = math.ceil(1000 * (deadline - monotonic()))
    if time_ms <= 0:
        raise _TaskError("timeout")
    return time_ms


def _current_page(page, fixtures):
    fixture = fixtures.get(page.url.partition("#")[0])
    if fixture is None or fixture.resource[1] != "document":
        raise _TaskError("outside_fixture")
    return fixture.path


def _act(page, action, deadline):
    locator = page.get_by_test_id(action.target)
    timeout = _remaining(deadline)
    if action.kind == "fill":
        locator.fill(action.value, timeout=timeout)
    elif action.kind == "select":
        locator.select_option(value=action.value, timeout=timeout)
    elif action.kind == "press":
        locator.press(action.value, timeout=timeout)
    else:
        commands = {
            "click": locator.click,
            "check": locator.check,
            "uncheck": locator.uncheck,
        }
        commands[action.kind](timeout=timeout)


def _observe(page, observation, deadline):
    locator = page.get_by_test_id(observation.target)
    locator.wait_for(state="visible", timeout=_remaining(deadline))
    timeout = _remaining(deadline)
    if observation.kind == "checked":
        return int(locator.is_checked(timeout=timeout))
    if observation.kind == "value":
        value = locator.input_value(timeout=timeout)
    else:
        value = locator.inner_text(timeout=timeout)
    if len(value) > _MAX_TEXT:
        raise _TaskError("observation_too_long")
    if observation.kind == "number":
        try:
            number = load_json(value.strip())
            if type(number) not in (int, float):
                raise ValueError()
            return _answer(number, "Browser observation")
        except ValueError as error:
            raise _TaskError("invalid_number") from error
    return value


def _run_task(context, task, fixtures, timeout_ms, browser_error, timeout_error):
    page = context.new_page()
    deadline = monotonic() + timeout_ms / 1000
    stage, current, completed = "navigation", task.page, 0
    try:
        page.goto(f"{_ORIGIN}/{task.page}", wait_until="load", timeout=_remaining(deadline))
        current = _current_page(page, fixtures)
        stage = "action"
        for action in task.actions:
            _act(page, action, deadline)
            current = _current_page(page, fixtures)
            completed += 1
        stage = "observation"
        value = _observe(page, task.observation, deadline)
        current = _current_page(page, fixtures)
        return BrowserOutcome(task.case_id, value, completed, current)
    except _TaskError as error:
        reason = str(error)
    except timeout_error:
        reason = "timeout"
    except browser_error:
        reason = "browser_error"
    return BrowserOutcome(task.case_id, None, completed, current, reason, stage)


def _episode_frame(page, task, deadline):
    values = []
    for signal in task.observations:
        if signal.optional:
            _remaining(deadline)
            locator = page.get_by_test_id(signal.observation.target)
            count = locator.count()
            if count > 1:
                raise _TaskError("ambiguous_observation")
            if count == 0 or not locator.is_visible():
                values.append((signal.name, None))
                continue
        values.append((signal.name, _observe(page, signal.observation, deadline)))
    return tuple(values)


def _run_episode(
    context,
    task,
    fixtures,
    timeout_ms,
    browser_error,
    timeout_error,
    *,
    observer=None,
    episode_policy=None,
):
    page = context.new_page()
    deadline = monotonic() + timeout_ms / 1000
    state = task.policy.initial_state
    stage, current, completed = "navigation", task.page, 0
    steps, trace_bytes = [], 0
    try:
        page.goto(f"{_ORIGIN}/{task.page}", wait_until="load", timeout=_remaining(deadline))
        current = _current_page(page, fixtures)
        while True:
            stage = "observation"
            frame = _episode_frame(page, task, deadline)
            if _current_page(page, fixtures) != current:
                raise _TaskError("observation_page_changed")
            if episode_policy is None:
                decision, reason, result = task._evaluate(state, frame, completed)
            else:
                decision, reason, result = episode_policy(
                    task, current, state, frame, completed, deadline=deadline, browser_page=page
                )
            step = EpisodeStep(current, state, frame, decision)
            trace_bytes += len(json_text(step.to_dict()))
            if trace_bytes > _MAX_CASE_TRACE_BYTES:
                raise _TaskError("trace_limit")
            steps.append(step)
            if observer is not None:
                paused = monotonic()
                observer(page, task, len(steps) - 1, step)
                deadline += monotonic() - paused
            if reason is not None:
                trace = EpisodeTrace(reason, tuple(steps))
                if reason == "success":
                    return BrowserOutcome(task.case_id, result, completed, current, episode=trace)
                return BrowserOutcome(
                    task.case_id, None, completed, current, reason, "policy", trace
                )
            stage = "action"
            _act(page, decision.action, deadline)
            current = _current_page(page, fixtures)
            completed += 1
            state = decision.next_state
    except _TaskError as error:
        reason = str(error)
    except timeout_error:
        reason = "timeout"
    except browser_error:
        reason = "browser_error"
    return BrowserOutcome(
        task.case_id,
        None,
        completed,
        current,
        reason,
        stage,
        EpisodeTrace(reason, tuple(steps)),
    )


def _verify_outcome(task, outcome, documents):
    if outcome.case_id != task.case_id or outcome.page not in documents:
        raise ValueError(f"Browser outcome for {task.case_id!r} does not match its task or fixture")
    if isinstance(task, EpisodeTask):
        _verify_episode(task, outcome, documents)
    elif (
        outcome.episode is not None
        or outcome.completed_actions > len(task.actions)
        or (outcome.error is None and outcome.completed_actions != len(task.actions))
    ):
        raise ValueError(
            f"Browser outcome for {task.case_id!r} does not match its original action plan"
        )


def _validate_timeout(timeout_ms):
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 60_000:
        raise ValueError("Browser timeout must be between 1 and 60000 milliseconds per case")


@contextmanager
def _open_chromium(
    plan, *, viewport=None, episode_observer=None, episode_policy=None, single_renderer=False
):
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright
    except ImportError as error:
        raise ValueError("Install the WebAgentBench browser extra to run browser benchmarks") from error
    fixtures = {f"{_ORIGIN}/{fixture.path}": fixture for fixture in plan.fixtures}
    with sync_playwright() as playwright:
        try:
            options = {"headless": True, "timeout": 30_000}
            if single_renderer or episode_observer is not None or episode_policy is not None:
                options["args"] = ["--disable-gpu", "--renderer-process-limit=1"]
            browser = playwright.chromium.launch(**options)
        except Error as error:
            raise ValueError(
                "Unable to launch Chromium. Install it with python -m playwright install --only-shell chromium."
            ) from error

        def execute(task, timeout_ms):
            try:
                context = browser.new_context(
                    accept_downloads=False,
                    offline=True,
                    service_workers="block",
                    viewport={"width": 1280, "height": 720} if viewport is None else viewport,
                    locale="en-US",
                    timezone_id="UTC",
                )
                try:
                    _local_routes(context, fixtures)
                    if isinstance(task, EpisodeTask):
                        outcome = _run_episode(
                            context,
                            task,
                            fixtures,
                            timeout_ms,
                            Error,
                            TimeoutError,
                            observer=episode_observer,
                            episode_policy=episode_policy,
                        )
                    else:
                        outcome = _run_task(
                            context, task, fixtures, timeout_ms, Error, TimeoutError
                        )
                finally:
                    context.close()
            except Error as error:
                raise ValueError(
                    "Chromium stopped before the browser benchmark could finish"
                ) from error
            if not browser.is_connected():
                raise ValueError("Chromium disconnected during the browser case")
            return outcome

        try:
            yield browser.version, execute
        finally:
            browser.close()


def run_browser_benchmark(
    dataset: BenchmarkDataset, plan: BrowserPlan, *, timeout_ms=DEFAULT_TIMEOUT_MS
) -> BrowserRun:
    """Execute a dataset-bound plan in isolated headless Chromium contexts."""
    plan.require_dataset(dataset)
    _validate_timeout(timeout_ms)
    with _open_chromium(plan) as (version, execute):
        outcomes = tuple(execute(task, timeout_ms) for task in plan.tasks)
    return BrowserRun(plan.dataset_id, plan.id, version, timeout_ms, outcomes, plan.schema_version)


def replay_browser_trace(dataset: BenchmarkDataset, plan: BrowserPlan, trace, *, rerun=False):
    """Recompute an exported trace's decisions and optionally rerun its browser cases."""
    plan.require_dataset(dataset)
    _fields(
        trace,
        {
            "schema_version",
            "plan_id",
            "browser",
            "timeout_ms",
            "prediction_id",
            "predictions",
            "outcomes",
            "run_id",
        },
        "Browser run trace",
    )
    if (
        type(trace["schema_version"]) is not int
        or trace["schema_version"] != plan.schema_version
        or trace["plan_id"] != plan.id
    ):
        raise ValueError("Browser trace does not match the plan version or checksum")
    _validate_timeout(trace["timeout_ms"])
    browser = trace["browser"]
    _fields(browser, {"engine", "version"}, "Trace browser")
    if browser["engine"] != "chromium":
        raise ValueError("Browser trace uses an unknown engine")
    version = _label(browser["version"], "Trace Chromium version")
    outcomes = trace["outcomes"]
    if not isinstance(outcomes, list) or len(outcomes) != len(plan.tasks):
        raise ValueError("Replay requires a complete browser run trace")
    outcomes = tuple(BrowserOutcome._from_dict(item) for item in outcomes)
    documents = {fixture.path for fixture in plan.fixtures if fixture.resource[1] == "document"}
    for task, outcome in zip(plan.tasks, outcomes):
        _verify_outcome(task, outcome, documents)
    run = BrowserRun(
        plan.dataset_id,
        plan.id,
        version,
        trace["timeout_ms"],
        outcomes,
        plan.schema_version,
    )
    if json_text(run.to_dict()) != json_text(trace):
        raise ValueError("Browser trace predictions or checksums differ from its outcomes")
    if rerun:
        with _open_chromium(plan) as (actual_version, execute):
            if actual_version != version:
                raise ValueError(
                    f"Trace uses Chromium {version} but the browser uses {actual_version}"
                )
            for task, saved in zip(plan.tasks, outcomes):
                actual = execute(task, run.timeout_ms)
                if actual != saved:
                    raise ValueError(f"Browser replay differs for case {task.case_id!r}")
    episodes = tuple(item.episode for item in outcomes if item.episode is not None)
    return {
        "run_id": trace["run_id"],
        "plan_id": plan.id,
        "cases": len(outcomes),
        "rerun": rerun,
        "steps": sum(len(episode.steps) for episode in episodes),
        "reward": sum(episode.reward for episode in episodes),
    }


def load_browser_trace(path: Path):
    return load_json(_bounded_read(Path(path), _MAX_TRACE_BYTES).decode("utf-8"))
