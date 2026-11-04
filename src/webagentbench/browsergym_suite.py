"""Sealed registrations, scripts, and observation policies for BrowserGym Core."""

import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .browser import _MAX_FILE_BYTES, BrowserPlan, _bounded_read, _digest
from .browser_episode import EPISODE_SCHEMA_VERSION, _list, _name
from .browser_types import _Action
from .browsergym_policy import BrowserGymPolicy
from .model import _fields, _label, fingerprint, load_json

_REGISTRATION = re.compile(r"browsergym/webagentbench-[a-z][a-z0-9-]{0,63}-v0")
_MAX_CASES = 32
_MAX_STEPS = 16
_MAX_ACTIONS = 24
_VERSION = 1


def _bounded_int(value, low, high, context):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{context} must be an integer from {low} to {high}")
    return value


def _read_json(path, maximum=_MAX_FILE_BYTES):
    try:
        return load_json(_bounded_read(Path(path), maximum).decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError("BrowserGym input is not valid JSON") from error


@dataclass(frozen=True)
class _GymCase:
    case_id: str
    task_id: str
    registration: str
    seed: int
    max_steps: int
    timeout_ms: int
    goal: str
    actions: tuple[tuple[str, _Action], ...]
    script: tuple[str, ...]
    policy: BrowserGymPolicy | None = None
    screenshot_caret: str | None = None

    @classmethod
    def from_dict(cls, data):
        modes = {"script", "policy"} & data.keys() if isinstance(data, dict) else set()
        if len(modes) != 1:
            raise ValueError(
                "Each BrowserGym case requires exactly one script or observation policy"
            )
        optional = {"screenshot_caret"} & data.keys()
        _fields(
            data,
            {
                "id",
                "task_id",
                "registration",
                "seed",
                "max_steps",
                "timeout_ms",
                "goal",
                "actions",
                *modes,
                *optional,
            },
            "BrowserGym case",
        )
        case_id = _name(data["id"], "BrowserGym case ID")
        task_id = _label(data["task_id"], "BrowserGym task ID")
        if len(task_id) > 256:
            raise ValueError("BrowserGym task ID exceeds its length limit")
        registration = data["registration"]
        if not isinstance(registration, str) or not _REGISTRATION.fullmatch(registration):
            raise ValueError(
                "BrowserGym registration must be a declared WebAgentBench local registration ending in -v0"
            )
        seed = _bounded_int(data["seed"], 0, 2**32 - 1, "BrowserGym seed")
        max_steps = _bounded_int(data["max_steps"], 1, _MAX_STEPS, "BrowserGym step budget")
        timeout = _bounded_int(data["timeout_ms"], 100, 20_000, "BrowserGym timeout")
        goal = _label(data["goal"], "BrowserGym goal")
        if len(goal) > 256 or not goal.isprintable():
            raise ValueError("BrowserGym goal must be printable text of up to 256 characters")
        screenshot_caret = data.get("screenshot_caret")
        if optional and screenshot_caret != "hide":
            raise ValueError("BrowserGym screenshot_caret must be 'hide' when declared")
        actions = {}
        for option in _list(data["actions"], 1, _MAX_ACTIONS, "BrowserGym allowed actions"):
            _fields(option, {"id", "action"}, "BrowserGym allowed action")
            name = _name(option["id"], "BrowserGym action ID")
            if name in actions:
                raise ValueError(f"Duplicate BrowserGym action ID {name!r}")
            actions[name] = _Action.from_dict(option["action"])
        policy, script = None, ()
        if "policy" in modes:
            policy = BrowserGymPolicy.from_dict(data["policy"])
            policy.require_actions(actions)
        else:
            script = tuple(
                _name(name, "BrowserGym script action")
                for name in _list(data["script"], 0, max_steps, "BrowserGym script")
            )
            if any(name not in actions for name in script):
                raise ValueError("BrowserGym script contains an undeclared action ID")
        return cls(
            case_id,
            task_id,
            registration,
            seed,
            max_steps,
            timeout,
            goal,
            tuple(sorted(actions.items())),
            script,
            policy,
            screenshot_caret,
        )

    def to_dict(self):
        result = {
            "id": self.case_id,
            "task_id": self.task_id,
            "registration": self.registration,
            "seed": self.seed,
            "max_steps": self.max_steps,
            "timeout_ms": self.timeout_ms,
            "goal": self.goal,
            "actions": [{"id": name, "action": action.to_dict()} for name, action in self.actions],
        }
        if self.policy is None:
            result["script"] = list(self.script)
        else:
            result["policy"] = self.policy.to_dict()
        if self.screenshot_caret is not None:
            result["screenshot_caret"] = self.screenshot_caret
        return result

    @property
    def policy_id(self):
        if self.policy is None:
            return None
        case = self.to_dict()
        return fingerprint(
            {name: case[name] for name in ("task_id", "registration", "actions", "policy")}
        )


@dataclass(frozen=True)
class BrowserGymSuite:
    """An ordered set of local BrowserGym registrations bound to a fixture plan."""

    plan_id: str
    cases: tuple[_GymCase, ...]

    @classmethod
    def load(cls, path: Path):
        """Load a WebAgentBench BrowserGym suite from local JSON."""
        return cls.from_dict(_read_json(path))

    @classmethod
    def from_dict(cls, data):
        """Validate versioned registration IDs, seeds, budgets and action inventories."""
        _fields(data, {"schema_version", "plan_id", "cases"}, "BrowserGym suite")
        if type(data["schema_version"]) is not int or data["schema_version"] != _VERSION:
            raise ValueError("Unsupported BrowserGym suite schema version")
        plan_id = _digest(data["plan_id"], "BrowserGym plan checksum")
        cases = tuple(
            _GymCase.from_dict(row)
            for row in _list(data["cases"], 1, _MAX_CASES, "BrowserGym cases")
        )
        if len({case.case_id for case in cases}) != len(cases):
            raise ValueError("BrowserGym case IDs must be unique")
        if sum(case.max_steps + 1 for case in cases) > 192:
            raise ValueError("BrowserGym suite exceeds its total observation budget")
        return cls(plan_id, cases)

    def require_plan(self, plan: BrowserPlan):
        """Ensure each declared registration refers to a sealed episode task."""
        if plan.schema_version != EPISODE_SCHEMA_VERSION or plan.id != self.plan_id:
            raise ValueError("BrowserGym suite must match a version-2 fixture plan")
        tasks = {task.case_id: task for task in plan.tasks}
        registrations = {}
        for case in self.cases:
            task = tasks.get(case.task_id)
            if task is None or case.max_steps > task.max_steps:
                raise ValueError(
                    f"BrowserGym case {case.case_id!r} does not match a planned task and budget"
                )
            if registrations.setdefault(case.registration, case.task_id) != case.task_id:
                raise ValueError("A BrowserGym registration cannot bind multiple fixture tasks")
            if case.policy is not None:
                case.policy.bind(task)

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    def to_dict(self):
        return {
            "schema_version": _VERSION,
            "plan_id": self.plan_id,
            "cases": [case.to_dict() for case in self.cases],
        }


def _grade(task, values):
    if task.failure and all(condition.matches(values) for condition in task.failure):
        return {"status": "wrong_action", "answer": None}
    if all(condition.matches(values) for condition in task.success):
        answer = values[task.result]
        if answer is None:
            return {"status": "missing_result", "answer": None}
        return {"status": "success", "answer": answer}
    return {"status": "in_progress", "answer": None}
