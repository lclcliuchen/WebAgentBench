"""Run allowlisted BrowserGym tasks against pinned local MiniWoB assets."""

import re
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from time import monotonic

from ._miniwob_tasks import (
    BROWSERGYM_VERSION,
    COMMON_ASSETS,
    MINIWOB_REVISION,
    PLAYWRIGHT_VERSION,
    TASKS,
    WIDGET_ASSETS,
)
from .browser import (
    _RESOURCES,
    _bounded_read,
    _read_local_fixture,
    _remaining,
    _TaskError,
    _validate_timeout,
)
from .model import _fields, _label, fingerprint, json_text, load_json

_ORIGIN = "https://agentlab-miniwob.invalid"
_SCHEMA = 1
_MAX_CASES = 256
_MAX_ACTIONS = 32
_MAX_TEXT = 4096
_MAX_CONTROLS = 32
_MANIFEST_BYTES = 2 << 20
_RUN_BYTES = 80 << 20
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'none'; form-action 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; sandbox allow-scripts allow-same-origin"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_TARGET_ACTIONS = {"click", "check", "uncheck"}
_REASONS = {
    "terminated",
    "step_limit",
    "actions_exhausted",
    "timeout",
    "browser_error",
    "invalid_target",
    "changed_controls",
    "outside_fixture",
}
_FIXED_DEPENDENCIES = {
    "browsergym-core": BROWSERGYM_VERSION,
    "browsergym-miniwob": BROWSERGYM_VERSION,
    "gymnasium": "1.2.0",
    "playwright": PLAYWRIGHT_VERSION,
}


def _text(value, context, *, empty=False):
    if not isinstance(value, str) or len(value) > _MAX_TEXT or (not empty and not value.strip()):
        raise ValueError(f"{context} must be text of at most {_MAX_TEXT} characters")
    return value


@dataclass(frozen=True)
class MiniWoBAction:
    """A typed interaction with a label, fixed text field, or submit button."""

    kind: str
    value: str | None = None

    @classmethod
    def from_dict(cls, data):
        """Parse a semantic action."""
        kind = data.get("type") if isinstance(data, dict) else None
        if kind in tuple(_TARGET_ACTIONS):
            _fields(data, {"type", "label"}, "MiniWoB target action")
            return cls(kind, _text(data["label"], "MiniWoB target label"))
        if kind == "fill":
            _fields(data, {"type", "text"}, "MiniWoB fill action")
            return cls(kind, _text(data["text"], "MiniWoB input", empty=True))
        if kind == "submit":
            _fields(data, {"type"}, "MiniWoB submit action")
            return cls(kind)
        raise ValueError("Unknown MiniWoB action")

    def to_dict(self):
        """Serialize the typed interaction."""
        result = {"type": self.kind}
        if self.kind in _TARGET_ACTIONS:
            result["label"] = self.value
        if self.kind == "fill":
            result["text"] = self.value
        return result


@dataclass(frozen=True)
class _Case:
    identifier: str
    task: str
    seed: int
    max_actions: int
    timeout_ms: int
    actions: tuple[MiniWoBAction, ...] | None

    @classmethod
    def from_dict(cls, data):
        _fields(data, {"id", "task", "seed", "max_actions", "timeout_ms", "policy"}, "MiniWoB case")
        identifier = _label(data["id"], "MiniWoB case ID")
        if len(identifier) > 256:
            raise ValueError("MiniWoB case ID exceeds 256 characters")
        task = data["task"]
        if not isinstance(task, str) or task not in TASKS:
            raise ValueError(f"Unsupported local MiniWoB task {task!r}")
        seed, budget = data["seed"], data["max_actions"]
        if type(seed) is not int or not 0 <= seed < 2**32:
            raise ValueError("MiniWoB seed must be an unsigned 32-bit integer")
        if type(budget) is not int or not 1 <= budget <= _MAX_ACTIONS:
            raise ValueError(f"MiniWoB max_actions must be from 1 to {_MAX_ACTIONS}")
        _validate_timeout(data["timeout_ms"])
        policy = data["policy"]
        kind = policy.get("type") if isinstance(policy, dict) else None
        if kind == "reference":
            _fields(policy, {"type"}, "MiniWoB reference policy")
            actions = None
        elif kind == "script":
            _fields(policy, {"type", "actions"}, "MiniWoB script policy")
            sequence = policy["actions"]
            if not isinstance(sequence, list) or len(sequence) > _MAX_ACTIONS:
                raise ValueError(f"MiniWoB script must contain at most {_MAX_ACTIONS} actions")
            actions = tuple(MiniWoBAction.from_dict(item) for item in sequence)
            if any(action.kind not in TASKS[task].actions for action in actions):
                raise ValueError(f"MiniWoB script contains an action unsupported by {task!r}")
        else:
            raise ValueError("MiniWoB policy must be reference or script")
        return cls(identifier, task, seed, budget, data["timeout_ms"], actions)

    def to_dict(self):
        policy = {"type": "reference"}
        if self.actions is not None:
            policy = {"type": "script", "actions": [action.to_dict() for action in self.actions]}
        return {
            "id": self.identifier,
            "task": self.task,
            "seed": self.seed,
            "max_actions": self.max_actions,
            "timeout_ms": self.timeout_ms,
            "policy": policy,
        }


@dataclass(frozen=True)
class MiniWoBSuite:
    """An immutable, seeded collection of allowlisted MiniWoB cases."""

    name: str
    cases: tuple[_Case, ...]

    @classmethod
    def load(cls, path: Path):
        """Load a local suite manifest."""
        return cls.from_dict(load_json(_bounded_read(Path(path), _MANIFEST_BYTES).decode("utf-8")))

    @classmethod
    def from_dict(cls, data):
        """Validate the suite manifest before any browser opens."""
        _fields(data, {"schema_version", "name", "cases"}, "MiniWoB suite")
        if type(data["schema_version"]) is not int or data["schema_version"] != _SCHEMA:
            raise ValueError(f"MiniWoB suite schema_version must be {_SCHEMA}")
        name = _label(data["name"], "MiniWoB suite name")
        if len(name) > 256:
            raise ValueError("MiniWoB suite name exceeds 256 characters")
        if not isinstance(data["cases"], list) or not 1 <= len(data["cases"]) <= _MAX_CASES:
            raise ValueError(f"MiniWoB suite requires 1 to {_MAX_CASES} cases")
        cases = {}
        for item in data["cases"]:
            case = _Case.from_dict(item)
            if case.identifier in cases:
                raise ValueError(f"Duplicate MiniWoB case ID {case.identifier!r}")
            cases[case.identifier] = case
        return cls(name, tuple(cases[key] for key in sorted(cases)))

    def to_dict(self):
        """Serialize cases in their canonical order."""
        return {
            "schema_version": _SCHEMA,
            "name": self.name,
            "cases": [case.to_dict() for case in self.cases],
        }

    @property
    def id(self):
        """Identify the seeds, action budgets, and policies."""
        return fingerprint(self.to_dict())

    @property
    def assets(self):
        """List the official file hashes required by this suite."""
        files = dict(COMMON_ASSETS)
        for case in self.cases:
            task = TASKS[case.task]
            files[f"miniwob/{case.task}.html"] = task.digest
            if task.widget_assets:
                files.update(WIDGET_ASSETS)
        return dict(sorted(files.items()))


@dataclass(frozen=True)
class _Frame:
    labels: tuple[str, ...]
    checked: tuple[bool, ...]
    value: str | None
    reward: float
    raw_reward: float
    terminated: bool

    @classmethod
    def from_dict(cls, data, spec):
        _fields(
            data,
            {"labels", "checked", "value", "reward", "raw_reward", "terminated"},
            "MiniWoB frame",
        )
        labels, checked, value = data["labels"], data["checked"], data["value"]
        if (
            not isinstance(labels, list)
            or len(labels) > _MAX_CONTROLS
            or bool(spec.labels) != bool(labels)
        ):
            raise ValueError("Invalid MiniWoB control labels")
        labels = tuple(_text(label, "MiniWoB control label") for label in labels)
        if not isinstance(checked, list) or any(type(item) is not bool for item in checked):
            raise ValueError("Invalid MiniWoB check states")
        if len(checked) != (len(labels) if spec.checks else 0):
            raise ValueError("MiniWoB check states do not match the controls")
        if spec.field:
            value = _text(value, "MiniWoB field value", empty=True)
        elif value is not None:
            raise ValueError("MiniWoB frame has an undeclared field")
        reward, raw, done = data["reward"], data["raw_reward"], data["terminated"]
        if type(raw) not in (int, float) or not -1 <= raw <= 1:
            raise ValueError("MiniWoB raw reward is outside the task reward range")
        if type(reward) not in (int, float) or reward != int(raw > 0) or type(done) is not bool:
            raise ValueError("MiniWoB task reward or termination is invalid")
        return cls(labels, tuple(checked), value, float(reward), float(raw), done)

    def to_dict(self):
        return {
            "labels": list(self.labels),
            "checked": list(self.checked),
            "value": self.value,
            "reward": self.reward,
            "raw_reward": self.raw_reward,
            "terminated": self.terminated,
        }


def _reference_actions(task, goal, frame):
    if task == "click-button-sequence" and goal == "Click button ONE, then click button TWO.":
        return (MiniWoBAction("click", "ONE"), MiniWoBAction("click", "TWO"))
    if task in ("click-button", "click-link"):
        pattern = (
            r'Click on the "(.+)" button\.'
            if task == "click-button"
            else r'Click on the link "(.+)"\.'
        )
        match = re.fullmatch(pattern, goal)
        if match is not None:
            return (MiniWoBAction("click", match[1]),)
    if task == "enter-text":
        match = re.fullmatch(r'Enter "(.+)" into the text field and press Submit\.', goal)
        if match is not None:
            return (MiniWoBAction("fill", match[1]), MiniWoBAction("submit"))
    if task in ("click-checkboxes", "click-option"):
        match = re.fullmatch(r"Select (.+) and click Submit\.", goal)
        if match is not None:
            if task == "click-option":
                labels = [match[1]]
            else:
                names = [] if match[1] == "nothing" else match[1].split(", ")
                selected = set(names)
                if not selected <= set(frame.labels):
                    raise ValueError("MiniWoB goal names undeclared checkboxes")
                labels = [label for label in frame.labels if label in selected]
            return tuple(MiniWoBAction("check", label) for label in labels) + (
                MiniWoBAction("submit"),
            )
    raise ValueError(f"Unrecognized goal for pinned MiniWoB task {task!r}")


def _load_fixtures(suite, assets):
    root = Path(assets).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("MiniWoB asset root must be a directory")
    fixtures = {}
    for name, expected in suite.assets.items():
        body = _read_local_fixture(root, name)
        if sha256(body).hexdigest() != expected:
            raise ValueError(f"Pinned MiniWoB asset checksum differs for {name!r}")
        content_type, resource_type = _RESOURCES[PurePosixPath(name).suffix]
        fixtures[f"{_ORIGIN}/{name}"] = (body, content_type, resource_type)
    return fixtures


def _route_fixtures(context, fixtures):
    def serve(route):
        request = route.request
        entry = fixtures.get(request.url)
        if entry is None or request.method != "GET" or request.resource_type != entry[2]:
            route.abort()
        else:
            route.fulfill(status=200, body=entry[0], content_type=entry[1], headers=_HEADERS)

    context.route("**/*", serve)


def _labels(page, spec):
    if spec.labels is None:
        return []
    return [label.strip() for label in page.locator(spec.labels).all_inner_texts()]


def _frame(page, instance, spec, deadline):
    if page.url != instance.url:
        raise _TaskError("outside_fixture")
    page.set_default_timeout(_remaining(deadline))
    reward, done, _, info = instance.validate(page, [])
    if info.get("error") is not None or "RAW_REWARD_GLOBAL" not in info:
        raise _TaskError("browser_error")
    labels = _labels(page, spec)
    checked = (
        [
            locator.is_checked(timeout=_remaining(deadline))
            for locator in page.locator(spec.checks).all()
        ]
        if spec.checks
        else []
    )
    value = (
        page.locator(spec.field).input_value(timeout=_remaining(deadline)) if spec.field else None
    )
    return _Frame.from_dict(
        {
            "labels": labels,
            "checked": checked,
            "value": value,
            "reward": reward,
            "raw_reward": info["RAW_REWARD_GLOBAL"],
            "terminated": done,
        },
        spec,
    )


def _label_index(frame, action):
    matches = [index for index, label in enumerate(frame.labels) if label == action.value]
    return matches[0] if matches and (action.kind == "click" or len(matches) == 1) else None


def _click_visible(target, deadline, timeout_error):
    box = target.bounding_box(timeout=_remaining(deadline))
    options = [{}]
    if box is not None:
        options.extend(
            {"position": {"x": box["width"] * x, "y": box["height"] * y}}
            for x, y in ((0.15, 0.15), (0.85, 0.15), (0.15, 0.85), (0.85, 0.85))
        )
    for candidate in options:
        try:
            target.click(trial=True, timeout=min(200, _remaining(deadline)), **candidate)
        except timeout_error:
            continue
        target.click(timeout=_remaining(deadline), **candidate)
        return
    target.click(timeout=_remaining(deadline))


def _act(page, instance, spec, action, frame, deadline, timeout_error):
    if page.url != instance.url:
        raise _TaskError("outside_fixture")
    timeout = _remaining(deadline)
    if action.kind == "fill":
        page.locator(spec.field).fill(action.value, timeout=timeout)
    elif action.kind == "submit":
        page.locator("#subbtn").click(timeout=timeout)
    else:
        if tuple(_labels(page, spec)) != frame.labels:
            raise _TaskError("changed_controls")
        index = _label_index(frame, action)
        if index is None:
            raise _TaskError("invalid_target")
        controls = page.locator(spec.labels if action.kind == "click" else spec.checks)
        if controls.count() != len(frame.labels):
            raise _TaskError("changed_controls")
        target = controls.nth(index)
        if action.kind == "click":
            _click_visible(target, deadline, timeout_error)
        else:
            operation = target.check if action.kind == "check" else target.uncheck
            operation(timeout=_remaining(deadline))


def _case_actions(case, goal, frame):
    return case.actions if case.actions is not None else _reference_actions(case.task, goal, frame)


def _episode_summary(case, goal, initial, steps, reason):
    final = steps[-1]["after"] if steps else initial
    return {
        "id": case.identifier,
        "task": case.task,
        "seed": case.seed,
        "max_actions": case.max_actions,
        "timeout_ms": case.timeout_ms,
        "goal": goal,
        "initial": initial,
        "steps": steps,
        "reason": reason,
        "terminated": reason == "terminated",
        "truncated": reason != "terminated",
        "reward": final["reward"] if final is not None else 0.0,
        "raw_reward": final["raw_reward"] if final is not None else None,
    }


def _execute_case(page, case, task_class, browser_error, timeout_error):
    spec = TASKS[case.task]
    instance = task_class(
        seed=case.seed, base_url=f"{_ORIGIN}/miniwob/", episode_max_time=case.timeout_ms
    )
    initial = goal = None
    steps = []
    deadline = monotonic() + case.timeout_ms / 1000
    try:
        page.set_default_timeout(_remaining(deadline))
        page.set_default_navigation_timeout(_remaining(deadline))
        goal_text, _ = instance.setup(page)
        goal = _text(goal_text, "MiniWoB goal")
        frame = _frame(page, instance, spec, deadline)
        initial = frame.to_dict()
        actions = _case_actions(case, goal, frame) if not frame.terminated else ()
        for action in actions[: case.max_actions]:
            if frame.terminated:
                break
            _act(page, instance, spec, action, frame, deadline, timeout_error)
            frame = _frame(page, instance, spec, deadline)
            steps.append({"action": action.to_dict(), "after": frame.to_dict()})
        if frame.terminated:
            reason = "terminated"
        elif len(steps) == case.max_actions:
            reason = "step_limit"
        else:
            reason = "actions_exhausted"
    except _TaskError as error:
        reason = str(error)
    except timeout_error:
        reason = "timeout"
    except browser_error:
        reason = "browser_error"
    finally:
        instance.teardown()
    return _episode_summary(case, goal, initial, steps, reason)


def _runtime_versions():
    try:
        runtime = {package: version(package) for package in (*_FIXED_DEPENDENCIES, "numpy")}
    except PackageNotFoundError as error:
        raise ValueError("Install AgentLab's miniwob extra in a dedicated environment") from error
    if any(runtime[package] != expected for package, expected in _FIXED_DEPENDENCIES.items()):
        raise ValueError(
            "MiniWoB requires the pinned BrowserGym, Gymnasium and Playwright versions"
        )
    return runtime


def _metrics(episodes):
    size = len(episodes)
    successes = sum(episode["terminated"] and episode["reward"] == 1 for episode in episodes)
    return {
        "episodes": size,
        "terminated": sum(episode["terminated"] for episode in episodes),
        "truncated": sum(episode["truncated"] for episode in episodes),
        "successes": successes,
        "success_rate": successes / size if size else 0.0,
    }


def _report(suite, runtime, episodes):
    groups = defaultdict(list)
    for episode in episodes:
        groups[episode["task"]].append(episode)
    data = {
        "schema_version": _SCHEMA,
        "suite_id": suite.id,
        "suite_name": suite.name,
        "miniwob_revision": MINIWOB_REVISION,
        "assets": suite.assets,
        "runtime": runtime,
        "episodes": episodes,
        "metrics": _metrics(episodes),
        "tasks": {task: _metrics(items) for task, items in sorted(groups.items())},
    }
    return {**data, "run_id": fingerprint(data)}


def run_miniwob(suite: MiniWoBSuite, assets: Path):
    """Run official seeded MiniWoB cases and capture the task validator's results.

    Args:
        suite: Validated cases and policies.
        assets: Path to the pinned MiniWoB HTML root.

    Returns:
        A content-addressed trace and overall and per-task metrics.

    Raises:
        ValueError: A fixture, dependency or browser runtime is invalid.
    """
    runtime = _runtime_versions()
    fixtures = _load_fixtures(suite, assets)
    from browsergym.miniwob import all as upstream
    from playwright.sync_api import Error, TimeoutError, sync_playwright

    episodes = []
    with sync_playwright() as playwright:
        try:
            executable = Path(playwright.chromium.executable_path).resolve(strict=True)
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=str(executable),
                timeout=30_000,
                args=["--disable-gpu", "--renderer-process-limit=1"],
            )
        except (Error, FileNotFoundError) as error:
            raise ValueError(
                "Unable to open Chromium. Run python -m playwright install chromium."
            ) from error
        try:
            runtime["chromium"] = browser.version
            for case in suite.cases:
                context = browser.new_context(
                    accept_downloads=False,
                    offline=True,
                    service_workers="block",
                    viewport={"width": 332, "height": 214},
                    locale="en-US",
                    timezone_id="UTC",
                )
                try:
                    _route_fixtures(context, fixtures)
                    page = context.new_page()
                    task_class = getattr(upstream, TASKS[case.task].class_name)
                    episodes.append(_execute_case(page, case, task_class, Error, TimeoutError))
                finally:
                    context.close()
            if not browser.is_connected():
                raise ValueError("Chromium disconnected during the MiniWoB run")
        except Error as error:
            raise ValueError("Chromium stopped during the MiniWoB run") from error
        finally:
            browser.close()
    return _report(suite, runtime, episodes)


def _verify_episode(case, episode):
    shape = {
        "id",
        "task",
        "seed",
        "max_actions",
        "timeout_ms",
        "goal",
        "initial",
        "steps",
        "reason",
        "terminated",
        "truncated",
        "reward",
        "raw_reward",
    }
    _fields(episode, shape, "MiniWoB episode")
    goal, initial, steps, reason = (episode[key] for key in ("goal", "initial", "steps", "reason"))
    if (
        not isinstance(reason, str)
        or reason not in _REASONS
        or not isinstance(steps, list)
        or len(steps) > case.max_actions
    ):
        raise ValueError("MiniWoB episode reason or action count is invalid")
    if goal is not None:
        _text(goal, "MiniWoB goal")
    spec = TASKS[case.task]
    frame = _Frame.from_dict(initial, spec) if initial is not None else None
    if frame is not None and goal is None:
        raise ValueError("MiniWoB initial observation lacks its task goal")
    actions = _case_actions(case, goal, frame) if frame and not frame.terminated else ()
    for index, step in enumerate(steps):
        _fields(step, {"action", "after"}, "MiniWoB completed step")
        action = MiniWoBAction.from_dict(step["action"])
        if frame is None or frame.terminated or index >= len(actions) or action != actions[index]:
            raise ValueError("MiniWoB trace action differs from the policy")
        target = _label_index(frame, action) if action.kind in _TARGET_ACTIONS else None
        if action.kind in _TARGET_ACTIONS and target is None:
            raise ValueError("MiniWoB trace acted on an absent or ambiguous control")
        observed = _Frame.from_dict(step["after"], spec)
        if observed.labels != frame.labels:
            raise ValueError("MiniWoB trace controls changed during a completed action")
        if action.kind == "fill" and observed.value != action.value:
            raise ValueError("MiniWoB trace did not record the requested field value")
        if action.kind in ("check", "uncheck") and observed.checked[target] != (
            action.kind == "check"
        ):
            raise ValueError("MiniWoB trace did not record the requested check state")
        frame = observed
    if reason == "terminated":
        valid = frame is not None and frame.terminated
    elif reason == "step_limit":
        valid = frame is not None and not frame.terminated and len(steps) == case.max_actions
    elif reason == "actions_exhausted":
        valid = (
            frame is not None
            and not frame.terminated
            and len(steps) == len(actions) < case.max_actions
        )
    elif reason == "invalid_target":
        valid = (
            frame is not None
            and not frame.terminated
            and len(steps) < min(len(actions), case.max_actions)
            and actions[len(steps)].kind in _TARGET_ACTIONS
            and _label_index(frame, actions[len(steps)]) is None
        )
    else:
        valid = (frame is None or not frame.terminated) and len(steps) < case.max_actions
    if not valid or json_text(_episode_summary(case, goal, initial, steps, reason)) != json_text(
        episode
    ):
        raise ValueError("MiniWoB terminal record or case identity does not follow from its trace")


def load_miniwob_trace(path: Path):
    """Read a bounded JSON trace from disk."""
    return load_json(_bounded_read(Path(path), _RUN_BYTES).decode("utf-8"))


def replay_miniwob(suite: MiniWoBSuite, trace, *, assets: Path | None = None, rerun=False):
    """Verify a recorded MiniWoB trace and optionally reproduce it in Chromium.

    Args:
        suite: The original case manifest.
        trace: A decoded MiniWoB run record.
        assets: Pinned HTML root, required for live replay.
        rerun: Reexecute the cases in the recorded browser runtime.

    Returns:
        Run identity and verified episode and reward counts.

    Raises:
        ValueError: A recorded task, reward, checksum, or rerun differs.
    """
    _fields(
        trace,
        {
            "schema_version",
            "suite_id",
            "suite_name",
            "miniwob_revision",
            "assets",
            "runtime",
            "episodes",
            "metrics",
            "tasks",
            "run_id",
        },
        "MiniWoB run",
    )
    runtime = trace["runtime"]
    _fields(runtime, {*_FIXED_DEPENDENCIES, "numpy", "chromium"}, "MiniWoB runtime")
    if any(runtime[key] != expected for key, expected in _FIXED_DEPENDENCIES.items()):
        raise ValueError("MiniWoB trace runtime does not match the pinned packages")
    for name in ("numpy", "chromium"):
        _label(runtime[name], f"MiniWoB {name} version")
    episodes = trace["episodes"]
    if not isinstance(episodes, list) or len(episodes) != len(suite.cases):
        raise ValueError("MiniWoB replay requires one result per suite case")
    for case, episode in zip(suite.cases, episodes):
        _verify_episode(case, episode)
    if json_text(_report(suite, runtime, episodes)) != json_text(trace):
        raise ValueError("MiniWoB run checksum or asset identities differ")
    if rerun:
        if assets is None:
            raise ValueError("Live MiniWoB replay requires the pinned asset root")
        current = run_miniwob(suite, assets)
        if current["runtime"] != runtime:
            raise ValueError("MiniWoB replay requires the recorded runtime versions")
        if current["run_id"] != trace["run_id"]:
            raise ValueError("Live MiniWoB replay differs from the saved trace")
    return {
        "run_id": trace["run_id"],
        "suite_id": suite.id,
        "episodes": len(episodes),
        "successes": trace["metrics"]["successes"],
        "rerun": rerun,
    }
