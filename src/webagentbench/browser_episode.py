"""Typed, replayable policies and episode traces for browser fixtures."""

import re
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cached_property, lru_cache
from operator import eq, ge, gt, le, lt, ne

from .benchmark import Answer, _answer
from .browser_types import (
    _ACTION_VALUES,
    _MAX_ACTIONS,
    _MAX_TEXT,
    _Action,
    _Observation,
    _observation,
)
from .model import _fields, _label, json_text

EPISODE_SCHEMA_VERSION = 2
_MAX_OBSERVATIONS = 16
_MAX_STATES = 32
_MAX_RULES = 32
_MAX_CONDITIONS = 16
_MAX_CASE_TRACE_BYTES = 256 << 10
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_COMPARISONS = {"eq": eq, "ne": ne, "lt": lt, "le": le, "gt": gt, "ge": ge}
_ORDERED = {"lt", "le", "gt", "ge"}
_TERMINALS = {"success", "terminal_failure"}
_POLICY_ERRORS = {
    "step_limit",
    "no_matching_rule",
    "missing_action_value",
    "missing_result",
}
_TRANSPORT_ERRORS = {"timeout", "browser_error", "outside_fixture"}
_RUNTIME_ERRORS = _TRANSPORT_ERRORS | {
    "observation_too_long",
    "invalid_number",
    "ambiguous_observation",
    "observation_page_changed",
    "trace_limit",
}
_EPISODE_ERRORS = _TERMINALS | _POLICY_ERRORS | _RUNTIME_ERRORS
_CONDITION_OPS = frozenset((*_COMPARISONS, "contains", "present", "missing"))
_OBSERVATION_FIELDS = frozenset({"name", "type", "target"})
_OBSERVATION_OPTIONAL_FIELDS = _OBSERVATION_FIELDS | {"optional"}
_CONDITION_FIELDS = frozenset({"observation", "op"})
_CONDITION_VALUE_FIELDS = _CONDITION_FIELDS | {"value"}
_ACTION_SOURCE_FIELDS = frozenset({"type", "target", "value_from"})
_RULE_FIELDS = frozenset({"when", "action", "next_state"})
_TRANSITION_FIELDS = frozenset({"rule", "action", "next_state"})
_POLICY_FIELDS = frozenset({"initial_state", "states"})
_POLICY_STATE_FIELDS = frozenset({"name", "rules"})
_EPISODE_REQUIRED_FIELDS = frozenset(
    {"id", "page", "observations", "result", "success", "max_steps", "policy"}
)
_EPISODE_FIELDS = _EPISODE_REQUIRED_FIELDS | {"failure"}
_STEP_FIELDS = frozenset({"page", "state", "observations", "decision"})
_TRACE_FIELDS = frozenset({"reason", "steps", "terminated", "truncated", "reward"})


@lru_cache(maxsize=4096)
def _fraction(value):
    return Fraction(str(value))


@lru_cache(maxsize=8192)
def _name(value, context):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError(f"{context} must be a letter-led identifier of up to 64 characters")
    return value


def _list(data, minimum, maximum, context):
    if not isinstance(data, list) or not minimum <= len(data) <= maximum:
        raise ValueError(f"{context} must be a list with {minimum} to {maximum} items")
    return data


def _typed_answer(value, kind, context):
    value = _answer(value, context)
    if kind == "checked":
        if type(value) is not int or value not in (0, 1):
            raise ValueError(f"{context} must be 0 or 1")
    elif kind == "number":
        if isinstance(value, str):
            raise ValueError(f"{context} must be a finite number")
    elif not isinstance(value, str) or len(value) > _MAX_TEXT:
        raise ValueError(f"{context} must be text of up to {_MAX_TEXT} characters")
    return value


@dataclass(frozen=True, slots=True)
class _NamedObservation:
    name: str
    observation: _Observation
    optional: bool = False

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Episode observation must be an object")
        optional = data.get("optional", False)
        expected = (
            _OBSERVATION_OPTIONAL_FIELDS if "optional" in data else _OBSERVATION_FIELDS
        )
        if data.keys() != expected:
            _fields(data, expected, "Episode observation")
        if type(optional) is not bool:
            raise ValueError("Episode observation optional must be boolean")
        return cls(
            _name(data["name"], "Observation name"),
            _observation(data["type"], data["target"]),
            optional,
        )

    def to_dict(self):
        return {
            "name": self.name,
            **self.observation.to_dict(),
            "optional": self.optional,
        }


@dataclass(frozen=True)
class _Condition:
    observation: str
    op: str
    value: Answer | None = None

    @classmethod
    def from_dict(cls, data, observations):
        if not isinstance(data, dict):
            raise ValueError("Episode condition must be an object")
        op = data.get("op")
        if not isinstance(op, str) or op not in _CONDITION_OPS:
            raise ValueError("Episode condition has an unknown comparison")
        compares = op != "present" and op != "missing"
        expected = _CONDITION_VALUE_FIELDS if compares else _CONDITION_FIELDS
        if data.keys() != expected:
            _fields(data, expected, "Episode condition")
        name = _name(data["observation"], "Condition observation")
        if name not in observations:
            raise ValueError(f"Condition refers to undeclared observation {name!r}")
        kind = observations[name].observation.kind
        if op in _ORDERED and kind != "number":
            raise ValueError("Ordering requires a numeric observation")
        if op == "contains" and kind not in ("text", "value"):
            raise ValueError("Contains requires a text or value observation")
        value = _typed_answer(data["value"], kind, "Comparison value") if compares else None
        return cls(name, op, value)

    @cached_property
    def _value_fraction(self):
        return _fraction(self.value)

    @cached_property
    def _comparison(self):
        return _COMPARISONS[self.op]

    def matches(self, values):
        observed = values[self.observation]
        if self.op == "present":
            return observed is not None
        if self.op == "missing":
            return observed is None
        if observed is None:
            return False
        if self.op == "contains":
            return self.value in observed
        compare = self._comparison
        if isinstance(observed, str):
            return compare(observed, self.value)
        return compare(_fraction(observed), self._value_fraction)

    def to_dict(self):
        result = {"observation": self.observation, "op": self.op}
        if self.value is not None:
            result["value"] = self.value
        return result


def _conditions(data, observations, context, *, minimum=0):
    return tuple(
        _Condition.from_dict(item, observations)
        for item in _list(data, minimum, _MAX_CONDITIONS, context)
    )


@dataclass(frozen=True, slots=True)
class _PolicyAction:
    action: _Action
    source: str | None = None

    @classmethod
    def from_dict(cls, data, observations):
        if not isinstance(data, dict) or "value_from" not in data:
            return cls(_Action.from_dict(data))
        if data.keys() != _ACTION_SOURCE_FIELDS:
            _fields(data, _ACTION_SOURCE_FIELDS, "Observation-based action")
        if not isinstance(data["type"], str) or data["type"] not in _ACTION_VALUES:
            raise ValueError("Only fill or select may read a value from an observation")
        source = _name(data["value_from"], "Action source")
        if source not in observations:
            raise ValueError(f"Action refers to undeclared observation {source!r}")
        return cls(
            _Action.from_dict({"type": data["type"], "target": data["target"], "value": ""}),
            source,
        )

    def resolve(self, values):
        if self.source is None:
            return self.action
        observed = values[self.source]
        if observed is None:
            return None
        return replace(
            self.action,
            value=observed if isinstance(observed, str) else json_text(observed),
        )

    def to_dict(self):
        if self.source is None:
            return self.action.to_dict()
        return {
            "type": self.action.kind,
            "target": self.action.target,
            "value_from": self.source,
        }


@dataclass(frozen=True, slots=True)
class _Rule:
    when: tuple[_Condition, ...]
    action: _PolicyAction
    next_state: str

    @classmethod
    def from_dict(cls, data, observations):
        if data.keys() != _RULE_FIELDS:
            _fields(data, _RULE_FIELDS, "Policy rule")
        return cls(
            _conditions(data["when"], observations, "Policy rule conditions"),
            _PolicyAction.from_dict(data["action"], observations),
            _name(data["next_state"], "Next policy state"),
        )

    def to_dict(self):
        return {
            "when": [condition.to_dict() for condition in self.when],
            "action": self.action.to_dict(),
            "next_state": self.next_state,
        }


@dataclass(frozen=True, slots=True)
class _Transition:
    rule: int
    action: _Action
    next_state: str

    @classmethod
    def from_dict(cls, data):
        if data.keys() != _TRANSITION_FIELDS:
            _fields(data, _TRANSITION_FIELDS, "Episode decision")
        index = data["rule"]
        if type(index) is not int or not 0 <= index < _MAX_RULES:
            raise ValueError("Episode decision has an invalid rule index")
        return cls(
            index,
            _Action.from_dict(data["action"]),
            _name(data["next_state"], "Next policy state"),
        )

    def to_dict(self):
        return {
            "rule": self.rule,
            "action": self.action.to_dict(),
            "next_state": self.next_state,
        }


@dataclass(frozen=True)
class EpisodePolicy:
    """A finite-state policy that selects the first matching declarative rule."""

    initial_state: str
    states: tuple[tuple[str, tuple[_Rule, ...]], ...]

    @classmethod
    def _from_dict(cls, data, observations):
        if data.keys() != _POLICY_FIELDS:
            _fields(data, _POLICY_FIELDS, "Browser episode policy")
        initial = _name(data["initial_state"], "Initial policy state")
        states = {}
        for entry in _list(data["states"], 1, _MAX_STATES, "Policy states"):
            if entry.keys() != _POLICY_STATE_FIELDS:
                _fields(entry, _POLICY_STATE_FIELDS, "Policy state")
            name = _name(entry["name"], "Policy state name")
            if name in states:
                raise ValueError(f"Duplicate policy state {name!r}")
            rules = []
            for rule_data in _list(entry["rules"], 0, _MAX_RULES, "Policy rules"):
                if rules and not rules[-1].when:
                    raise ValueError(f"Unconditional rule must be last in policy state {name!r}")
                rules.append(_Rule.from_dict(rule_data, observations))
            states[name] = tuple(rules)
        if initial not in states:
            raise ValueError(f"Initial policy state {initial!r} is undeclared")
        for rules in states.values():
            for rule in rules:
                if rule.next_state not in states:
                    raise ValueError(
                        f"Policy transition refers to undeclared state {rule.next_state!r}"
                    )
        return cls(initial, tuple(sorted(states.items())))

    @cached_property
    def _state_map(self):
        return dict(self.states)

    def _choose(self, state, values):
        for index, rule in enumerate(self._state_map[state]):
            if all(condition.matches(values) for condition in rule.when):
                action = rule.action.resolve(values)
                if action is None:
                    return None, "missing_action_value"
                return _Transition(index, action, rule.next_state), None
        return None, "no_matching_rule"

    def to_dict(self):
        return {
            "initial_state": self.initial_state,
            "states": [
                {"name": name, "rules": [rule.to_dict() for rule in rules]}
                for name, rules in self.states
            ],
        }


@dataclass(frozen=True)
class EpisodeTask:
    """A browser case with typed observations, a policy, and terminal conditions."""

    case_id: str
    page: str
    observations: tuple[_NamedObservation, ...]
    result: str
    success: tuple[_Condition, ...]
    failure: tuple[_Condition, ...]
    max_steps: int
    policy: EpisodePolicy

    @classmethod
    def from_dict(cls, data):
        fields = (
            _EPISODE_FIELDS
            if isinstance(data, dict) and "failure" in data
            else _EPISODE_REQUIRED_FIELDS
        )
        if not isinstance(data, dict) or data.keys() != fields:
            _fields(data, fields, "Browser episode")
        case_id = _label(data["id"], "Browser task ID")
        max_steps = data["max_steps"]
        if len(case_id) > 256:
            raise ValueError("Browser task ID exceeds 256 characters")
        if type(max_steps) is not int or not 1 <= max_steps <= _MAX_ACTIONS:
            raise ValueError(f"Browser episode max_steps must be between 1 and {_MAX_ACTIONS}")
        observations = {}
        for item in _list(data["observations"], 1, _MAX_OBSERVATIONS, "Episode observations"):
            observation = _NamedObservation.from_dict(item)
            if observation.name in observations:
                raise ValueError(f"Duplicate observation {observation.name!r}")
            observations[observation.name] = observation
        result = _name(data["result"], "Result observation")
        if result not in observations:
            raise ValueError(f"Result refers to undeclared observation {result!r}")
        return cls(
            case_id,
            _label(data["page"], "Browser task page"),
            tuple(observations[name] for name in sorted(observations)),
            result,
            _conditions(data["success"], observations, "Episode success conditions", minimum=1),
            _conditions(data.get("failure", []), observations, "Episode failure conditions"),
            max_steps,
            EpisodePolicy._from_dict(data["policy"], observations),
        )

    def to_dict(self):
        return {
            "id": self.case_id,
            "page": self.page,
            "observations": [item.to_dict() for item in self.observations],
            "result": self.result,
            "success": [condition.to_dict() for condition in self.success],
            "failure": [condition.to_dict() for condition in self.failure],
            "max_steps": self.max_steps,
            "policy": self.policy.to_dict(),
        }

    def _evaluate_values(self, state, values, completed_actions):
        if self.failure and all(condition.matches(values) for condition in self.failure):
            return None, "terminal_failure", None
        if all(condition.matches(values) for condition in self.success):
            value = values[self.result]
            return (None, "success", value) if value is not None else (None, "missing_result", None)
        if completed_actions == self.max_steps:
            return None, "step_limit", None
        decision, reason = self.policy._choose(state, values)
        return decision, reason, None

    def _evaluate(self, state, frame, completed_actions):
        return self._evaluate_values(state, dict(frame), completed_actions)

    def _evaluate_checked(self, state, frame, completed_actions):
        if tuple(name for name, _ in frame) != self._observation_names:
            raise ValueError("Episode observed values do not match its declared signals")
        values = {}
        for (name, value), item in zip(frame, self.observations):
            if value is None and item.optional:
                values[name] = None
                continue
            _typed_answer(value, item.observation.kind, f"Observation {item.name!r}")
            values[name] = value
        return self._evaluate_values(state, values, completed_actions)

    @cached_property
    def _observation_names(self):
        return tuple(item.name for item in self.observations)

    def _validate_frame(self, frame):
        if tuple(name for name, _ in frame) != self._observation_names:
            raise ValueError("Episode observed values do not match its declared signals")
        for (_, value), item in zip(frame, self.observations):
            if value is None and item.optional:
                continue
            _typed_answer(value, item.observation.kind, f"Observation {item.name!r}")


@dataclass(frozen=True, slots=True)
class EpisodeStep:
    """A snapshot of the declared observations and the decision they produced."""

    page: str
    state: str
    observations: tuple[tuple[str, Answer | None], ...]
    decision: _Transition | None

    @classmethod
    def _from_dict(cls, data):
        if data.keys() != _STEP_FIELDS:
            _fields(data, _STEP_FIELDS, "Episode step")
        values = data["observations"]
        if (
            not isinstance(values, dict)
            or not 1 <= len(values) <= _MAX_OBSERVATIONS
            or any(not isinstance(name, str) for name in values)
        ):
            raise ValueError("Episode step has an invalid set of observations")
        frame = tuple(
            (
                _name(name, "Trace observation"),
                None if value is None else _answer(value, "Trace observation value"),
            )
            for name, value in sorted(values.items())
        )
        decision = _Transition.from_dict(data["decision"]) if data["decision"] is not None else None
        return cls(
            _label(data["page"], "Episode page"),
            _name(data["state"], "Episode state"),
            frame,
            decision,
        )

    def to_dict(self):
        return {
            "page": self.page,
            "state": self.state,
            "observations": dict(self.observations),
            "decision": self.decision.to_dict() if self.decision else None,
        }


@dataclass(frozen=True, slots=True)
class EpisodeTrace:
    """The ordered steps, terminal reason, and reward of a browser episode."""

    reason: str
    steps: tuple[EpisodeStep, ...]

    @property
    def terminated(self):
        return self.reason in _TERMINALS

    @property
    def truncated(self):
        return not self.terminated

    @property
    def reward(self):
        return int(self.reason == "success")

    @classmethod
    def _from_dict(cls, data):
        if not isinstance(data, dict) or data.keys() != _TRACE_FIELDS:
            _fields(data, _TRACE_FIELDS, "Episode trace")
        reason = data["reason"]
        if not isinstance(reason, str) or reason not in _EPISODE_ERRORS:
            raise ValueError("Episode trace has an unknown terminal reason")
        trace = cls(
            reason,
            tuple(
                EpisodeStep._from_dict(step)
                for step in _list(data["steps"], 0, _MAX_ACTIONS + 1, "Episode steps")
            ),
        )
        if (
            data["terminated"] is not trace.terminated
            or data["truncated"] is not trace.truncated
            or type(data["reward"]) is not int
            or data["reward"] != trace.reward
        ):
            raise ValueError("Episode trace terminal flags or reward disagree with its reason")
        return trace

    def to_dict(self):
        return {
            "reason": self.reason,
            "steps": [step.to_dict() for step in self.steps],
            "terminated": self.terminated,
            "truncated": self.truncated,
            "reward": self.reward,
        }


def _verify_episode(task, outcome, documents):
    trace = outcome.episode
    if (
        trace is None
        or len(trace.steps) > task.max_steps + 1
        or outcome.completed_actions > task.max_steps
    ):
        raise ValueError("Episode trace does not match its action budget")
    state = task.policy.initial_state
    terminal = final_value = None
    trace_bytes = 0
    for index, step in enumerate(trace.steps):
        if terminal is not None or state != step.state or step.page not in documents:
            raise ValueError("Episode trace has an invalid step state or fixture")
        decision, terminal, final_value = task._evaluate_checked(
            state, step.observations, index
        )
        if decision != step.decision:
            raise ValueError(f"Episode policy decision differs at step {index}")
        trace_bytes += len(json_text(step.to_dict()))
        if trace_bytes > _MAX_CASE_TRACE_BYTES:
            raise ValueError("Episode trace exceeds the per-case byte budget")
        if decision is not None:
            state = decision.next_state
    if trace.reason in _RUNTIME_ERRORS:
        expected_frames = outcome.completed_actions + int(outcome.stage == "action")
        valid = (
            terminal is None
            and len(trace.steps) == expected_frames
            and outcome.error == trace.reason
            and outcome.value is None
            and outcome.stage in ("navigation", "action", "observation")
            and (outcome.stage == "observation" or trace.reason in _TRANSPORT_ERRORS)
            and (outcome.stage != "navigation" or (not trace.steps and outcome.page == task.page))
            and (outcome.stage != "action" or outcome.page == trace.steps[-1].page)
        )
    else:
        success = trace.reason == "success"
        valid = (
            terminal == trace.reason
            and len(trace.steps) == outcome.completed_actions + 1
            and outcome.page == trace.steps[-1].page
            and outcome.value == final_value
            and outcome.error == (None if success else trace.reason)
            and outcome.stage == (None if success else "policy")
        )
    if not valid:
        raise ValueError("Episode terminal result does not follow from its trace")
