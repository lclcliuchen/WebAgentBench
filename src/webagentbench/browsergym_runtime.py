"""Typed, offline integration with BrowserGym Core and Gymnasium TimeLimit."""

from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from numbers import Integral
from pathlib import Path
from threading import Lock
from time import monotonic, time

from .browser import (
    _ORIGIN,
    _act,
    _current_page,
    _episode_frame,
    _local_routes,
    _remaining,
    _TaskError,
)
from .browsergym_policy import _AX_ROLES
from .browsergym_suite import _grade
from .model import json_text

_VERSIONS = {"browsergym-core": "0.14.2", "gymnasium": "1.2.0", "playwright": "1.44.0"}
_OBSERVATION_PACKAGES = ("numpy", "pillow")
_WIDTH, _HEIGHT = 320, 200
_MAX_DOM_ELEMENTS = 2_048
_MAX_AX_ROWS = 64
_REGISTRY_LOCK = Lock()
_BLOCK_PEER_TRANSPORT = """
for (const name of ["RTCPeerConnection", "webkitRTCPeerConnection", "WebTransport"]) {
    if (name in window) Object.defineProperty(window, name, {value: undefined});
}
"""
_HIDE_CARET = """
(() => {
    const caret = new CSSStyleSheet();
    caret.replaceSync("* { caret-color: transparent !important }");
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, caret];
})();
"""
BROWSERGYM_CASE_FAILURES = ("fixture", "deadline", "browser", "disconnected")


class _BrowserGymCaseError(ValueError):
    """A single case could not produce a complete browser observation."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _check_dependencies():
    try:
        found = {package: version(package) for package in _VERSIONS}
        observations = {package: version(package) for package in _OBSERVATION_PACKAGES}
    except PackageNotFoundError:
        raise ValueError("Install the WebAgentBench browsergym extra to run BrowserGym suites") from None
    if found != _VERSIONS:
        required = ", ".join(f"{package}=={release}" for package, release in _VERSIONS.items())
        raise ValueError(f"BrowserGym replay requires {required}")
    return {**found, **observations}


class _LocalMessages:
    """The minimal in-context message log used by BrowserGym's observation pipeline."""

    def __init__(self, goal):
        self.messages = [{"role": "user", "timestamp": 0.0, "message": goal}]

    def close(self):
        self.messages.clear()


def _accessibility(raw):
    rows = set()
    for node in raw["nodes"]:
        if node.get("ignored"):
            continue
        role = node.get("role", {}).get("value", "")
        name = node.get("name", {}).get("value", "")
        if role in _AX_ROLES and isinstance(name, str) and name.strip():
            if len(name) > 128:
                raise ValueError("BrowserGym accessible names exceed their length budget")
            rows.add((role, name))
            if len(rows) > _MAX_AX_ROWS:
                raise ValueError("BrowserGym accessibility observation exceeds its row budget")
    return [{"role": role, "name": name} for role, name in sorted(rows)]


@lru_cache(maxsize=1)
def _environment_type():
    from browsergym.core.env import BrowserEnv
    from browsergym.core.task import AbstractBrowserTask
    from gymnasium import Env, spaces
    from PIL import Image

    class LocalTask(AbstractBrowserTask):
        def __init__(self, seed, fixture, case, deadline):
            super().__init__(seed=seed)
            self.fixture = fixture
            self.case = case
            self.seed = seed
            self.deadline = deadline

        def setup(self, page):
            page.goto(
                f"{_ORIGIN}/{self.fixture.page}#seed={self.seed}",
                wait_until="domcontentloaded",
                timeout=_remaining(self.deadline),
            )
            return self.case.goal, {"seed": self.seed}

        def assess(self, page):
            observations = dict(_episode_frame(page, self.fixture, self.deadline))
            return observations, _grade(self.fixture, observations)

        def validate(self, page, _chat_messages):
            _, result = self.assess(page)
            return (
                float(result["status"] == "success"),
                result["status"] != "in_progress",
                "",
                result,
            )

    class TypedEnvironment(BrowserEnv):
        """BrowserGym observations and reward transitions around typed local actions."""

        def __init__(self, *, case, fixture, fixtures, browser):
            super().__init__(
                task_entrypoint=LocalTask,
                viewport={"width": _WIDTH, "height": _HEIGHT},
                locale="en-US",
                timezone_id="UTC",
                headless=True,
                action_mapping=None,
                pre_observation_delay=0,
            )
            self.browser = browser
            self.case = case
            self.fixture = fixture
            self.fixtures = fixtures
            self.action_space = spaces.Discrete(len(case.actions))

        def reset(self, *, seed=None, options=None):
            if type(seed) is not int or seed != self.case.seed or options:
                raise ValueError("BrowserGym reset must use the declared seed and fixture options")
            Env.reset(self, seed=seed)
            self.close()
            self.deadline = monotonic() + self.case.timeout_ms / 1000
            self.task = self.task_entrypoint(seed, self.fixture, self.case, self.deadline)
            self.context = self.browser.new_context(
                offline=True,
                accept_downloads=False,
                service_workers="block",
                locale="en-US",
                timezone_id="UTC",
                viewport={"width": _WIDTH, "height": _HEIGHT},
            )
            self.context.set_default_timeout(_remaining(self.deadline))
            self.context.add_init_script(_BLOCK_PEER_TRANSPORT)
            if self.case.screenshot_caret == "hide":
                self.context.add_init_script(_HIDE_CARET)
            _local_routes(
                self.context,
                self.fixtures,
                route_websockets=hasattr(self.context, "route_web_socket"),
            )
            self.page = self.context.new_page()
            self.page_history = {self.page: None}
            goal, info = self.task.setup(self.page)
            self.chat = _LocalMessages(goal)
            self.goal_object = [{"type": "text", "text": goal}]
            self.last_action = self.last_action_error = ""
            self.infeasible_message_received = False
            self.action_count = 0
            self.finished = False
            # The core observation includes elapsed_time. This volatile field is omitted from evidence.
            self.start_time = time()
            return self._get_obs(), {"task_info": info}

        def _scope(self):
            _remaining(self.deadline)
            if len(self.context.pages) != 1 or len(self.page.frames) != 1:
                raise ValueError(
                    "BrowserGym local fixtures require one page and one document frame"
                )
            return _current_page(self.page, self.fixtures)

        def _wait_dom_loaded(self):
            self._scope()
            self.page.wait_for_load_state("domcontentloaded", timeout=_remaining(self.deadline))

        def _get_obs(self):
            self._scope()
            self.context.set_default_timeout(_remaining(self.deadline))
            if self.page.locator("*").count() > _MAX_DOM_ELEMENTS:
                raise ValueError("BrowserGym fixture DOM exceeds its element budget")
            return super()._get_obs()

        def step(self, action):
            if self.task is None or self.finished:
                raise ValueError("BrowserGym environment must reset before another action")
            if (
                isinstance(action, bool)
                or not isinstance(action, Integral)
                or not self.action_space.contains(action)
            ):
                raise ValueError("BrowserGym action must be a declared discrete action")
            self._scope()
            self.context.set_default_timeout(_remaining(self.deadline))
            self.last_action, selected = self.case.actions[int(action)]
            info, _, _ = self.pre_step()
            _act(self.page, selected, self.deadline)
            self._scope()
            transition = self.post_step(info)
            self.action_count += 1
            self.finished = transition[2] or self.action_count >= self.case.max_steps
            return transition

        def observation(self, raw):
            path = self._scope()
            values, grade = self.task.assess(self.page)
            if raw["url"].partition("#")[0] != f"{_ORIGIN}/{path}" or raw["goal"] != self.case.goal:
                raise ValueError("BrowserGym native observation changed fixture identity")
            array = raw["screenshot"]
            if array.shape != (_HEIGHT, _WIDTH, 3) or array.dtype.name != "uint8":
                raise ValueError("BrowserGym native screenshot does not match the capture viewport")
            stream = BytesIO()
            Image.fromarray(array).save(stream, "PNG")
            image = stream.getvalue()
            obs = {
                "page": path,
                "values": values,
                "status": grade["status"],
                "answer": grade["answer"],
                "accessibility": _accessibility(raw["axtree_object"]),
                "image_id": sha256(image).hexdigest(),
            }
            _remaining(self.deadline)
            return obs, image

        def close(self):
            if self.task is not None:
                self.task.teardown()
                self.task = None
            if self.context is not None:
                self.context.close()
                self.context = None
            if self.chat is not None:
                self.chat.close()
                self.chat = None

    return TypedEnvironment


def _entry(**kwargs):
    return _environment_type()(**kwargs)


def _registered_environment(case, fixture, fixtures, browser):
    import gymnasium as gym

    with _REGISTRY_LOCK:
        current = gym.registry.get(case.registration)
        if current is None:
            gym.register(case.registration, entry_point=_entry, disable_env_checker=True)
        elif current.entry_point is not _entry or current.kwargs or current.additional_wrappers:
            raise ValueError("BrowserGym registration collides with an unrelated environment")
        return gym.make(
            case.registration,
            max_episode_steps=case.max_steps,
            case=case,
            fixture=fixture,
            fixtures=fixtures,
            browser=browser,
        )


def _run_case(
    case, fixture, fixtures, browser, add_image, *, before_action=None, choose_action=None
):
    env = _registered_environment(case, fixture, fixtures, browser)
    try:
        raw, info = env.reset(seed=case.seed)
        if info["task_info"] != {"seed": case.seed}:
            raise ValueError("BrowserGym reset did not return the declared seed")
        initial, data = env.unwrapped.observation(raw)
        add_image(initial["image_id"], data)
        transitions = []
        indices = {name: index for index, (name, _) in enumerate(case.actions)}
        policy = case.policy.bind(fixture) if case.policy is not None else None
        current = initial
        for index in range(case.max_steps):
            decision = None
            if choose_action is not None:
                name = choose_action(case, fixture, index, current, data, env.unwrapped.deadline)
                if name is None:
                    break
                if not isinstance(name, str) or name not in indices:
                    raise ValueError("BrowserGym model must choose a declared action ID")
                observed, _ = env.unwrapped.observation(env.unwrapped._get_obs())
                if json_text(observed) != json_text(current):
                    raise ValueError(
                        "BrowserGym observation changed while awaiting a model decision"
                    )
            elif policy is not None:
                decision = policy.choose(current)
                if decision is None:
                    break
                name = decision.action
            elif index < len(case.script):
                name = case.script[index]
            else:
                break
            if before_action is not None:
                before_action(case.case_id, index, current, name)
            raw, reward, terminated, truncated, info = env.step(indices[name])
            current, data = env.unwrapped.observation(raw)
            add_image(current["image_id"], data)
            if info["task_info"] != {key: current[key] for key in ("status", "answer")}:
                raise ValueError("BrowserGym reward validation and observed task state diverged")
            step = {
                "action": name,
                "observation": current,
                "reward": reward,
                "terminated": terminated,
                "truncated": truncated,
            }
            if decision is not None:
                step["decision"] = decision.record()
            transitions.append(step)
            if terminated or truncated:
                break
        return {"id": case.case_id, "reset": initial, "steps": transitions}
    finally:
        env.close()


@contextmanager
def _open_browsergym(plan):
    from playwright.sync_api import Error, sync_playwright
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    fixtures = {f"{_ORIGIN}/{fixture.path}": fixture for fixture in plan.fixtures}
    tasks = {task.case_id: task for task in plan.tasks}
    try:
        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path).resolve(strict=True)
            browser = playwright.chromium.launch(
                headless=True,
                timeout=15_000,
                executable_path=str(executable),
                args=[
                    "--disable-gpu",
                    "--renderer-process-limit=1",
                    "--disable-background-networking",
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                ],
            )
            try:

                def execute(case, add_image, *, before_action=None, choose_action=None):
                    try:
                        result = _run_case(
                            case,
                            tasks[case.task_id],
                            fixtures,
                            browser,
                            add_image,
                            before_action=before_action,
                            choose_action=choose_action,
                        )
                    except _TaskError as error:
                        if str(error) == "timeout":
                            raise _BrowserGymCaseError(
                                "deadline", "BrowserGym fixture reached its browser deadline"
                            ) from None
                        raise _BrowserGymCaseError(
                            "fixture", f"BrowserGym fixture stopped: {error}"
                        ) from None
                    except PlaywrightTimeout:
                        raise _BrowserGymCaseError(
                            "deadline", "BrowserGym fixture reached its browser deadline"
                        ) from None
                    except Error:
                        if not browser.is_connected():
                            raise _BrowserGymCaseError(
                                "disconnected",
                                "BrowserGym browser disconnected during the sealed fixture",
                            ) from None
                        raise _BrowserGymCaseError(
                            "browser", "BrowserGym browser could not execute the sealed fixture"
                        ) from None
                    if not browser.is_connected():
                        raise _BrowserGymCaseError(
                            "disconnected",
                            "BrowserGym browser disconnected during the sealed fixture",
                        )
                    return result

                yield browser.version, execute
            finally:
                if browser.is_connected():
                    browser.close()
    except PlaywrightTimeout:
        raise ValueError("BrowserGym fixture reached its browser deadline") from None
    except FileNotFoundError:
        raise ValueError("Install Chromium for the WebAgentBench browsergym extra") from None
    except Error:
        raise ValueError("BrowserGym browser could not execute the sealed fixture") from None


def _run_browsergym(
    plan, suite, add_image, *, before_action=None, choose_action=None, on_start=None
):
    with _open_browsergym(plan) as (version, execute):
        if on_start is not None:
            on_start(version)
        outcomes = [
            execute(case, add_image, before_action=before_action, choose_action=choose_action)
            for case in suite.cases
        ]
    return version, outcomes
