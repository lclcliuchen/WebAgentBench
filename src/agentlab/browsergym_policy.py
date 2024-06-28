"""Declarative decisions over sealed BrowserGym DOM and accessibility observations."""

from dataclasses import dataclass, replace

from .benchmark import Answer, _answer
from .browser_episode import _COMPARISONS, _Condition, _list, _name
from .browser_types import _MAX_TEXT
from .model import _fields, _label, fingerprint

_MAX_POLICY_RULES = 24
_MAX_PREDICATES = 12
_POLICY_VERSION = 1
_AX_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "heading",
        "link",
        "listbox",
        "option",
        "radio",
        "status",
        "textbox",
    }
)


@dataclass(frozen=True)
class _DOMPredicate:
    observation: str
    op: str
    value: Answer | None = None
    value_from: str | None = None

    @classmethod
    def from_dict(cls, data):
        op = data.get("op")
        if not isinstance(op, str) or op not in {*_COMPARISONS, "contains", "present", "missing"}:
            raise ValueError("BrowserGym DOM predicate has an unknown comparison")
        fields = {"source", "observation", "op"}
        literal = "value" in data
        reference = "value_from" in data
        if op not in ("present", "missing"):
            if literal == reference:
                raise ValueError(
                    "BrowserGym DOM comparisons require exactly one value or value_from"
                )
            fields.add("value" if literal else "value_from")
        _fields(data, fields, "BrowserGym DOM predicate")
        name = _name(data["observation"], "BrowserGym observation name")
        if reference:
            return cls(name, op, value_from=_name(data["value_from"], "Comparison observation"))
        value = _answer(data["value"], "BrowserGym comparison value") if literal else None
        if isinstance(value, str) and len(value) > _MAX_TEXT:
            raise ValueError("BrowserGym comparison value exceeds its text budget")
        return cls(name, op, value=value)

    def bind(self, signals):
        body = {"observation": self.observation, "op": self.op}
        if self.value_from is not None:
            names = (self.observation, self.value_from)
            if any(name not in signals for name in names):
                raise ValueError("BrowserGym value_from refers to an undeclared observation")
            kinds = tuple(
                (
                    "text"
                    if signals[name].observation.kind == "value"
                    else signals[name].observation.kind
                )
                for name in names
            )
            if kinds[0] != kinds[1]:
                raise ValueError("BrowserGym value_from requires observations of the same type")
            body["value"] = "" if kinds[0] == "text" else 0
        elif self.value is not None:
            body["value"] = self.value
        return _BoundDOM(_Condition.from_dict(body, signals), self.value_from)

    def to_dict(self):
        result = {"source": "dom", "observation": self.observation, "op": self.op}
        if self.value_from is not None:
            result["value_from"] = self.value_from
        elif self.value is not None:
            result["value"] = self.value
        return result


@dataclass(frozen=True)
class _BoundDOM:
    condition: _Condition
    value_from: str | None

    def matches(self, observation):
        values = observation["values"]
        condition = self.condition
        if self.value_from is not None:
            value = values[self.value_from]
            if value is None:
                return False
            condition = replace(condition, value=value)
        return condition.matches(values)


@dataclass(frozen=True)
class _AXPredicate:
    role: str
    name: str
    op: str

    @classmethod
    def from_dict(cls, data):
        _fields(data, {"source", "role", "name", "op"}, "BrowserGym accessibility predicate")
        role = _label(data["role"], "BrowserGym policy accessibility role")
        name = _label(data["name"], "BrowserGym policy accessible name")
        if role not in _AX_ROLES or len(name) > 128 or not name.isprintable():
            raise ValueError("BrowserGym accessibility predicate exceeds the recorded scope")
        if data["op"] not in ("present", "missing"):
            raise ValueError("BrowserGym accessibility predicates allow present or missing")
        return cls(role, name, data["op"])

    def matches(self, observation):
        present = {"role": self.role, "name": self.name} in observation["accessibility"]
        return present == (self.op == "present")

    def to_dict(self):
        return {"source": "accessibility", "role": self.role, "name": self.name, "op": self.op}


def _predicate(data):
    source = data.get("source") if isinstance(data, dict) else None
    if source == "dom":
        return _DOMPredicate.from_dict(data)
    if source == "accessibility":
        return _AXPredicate.from_dict(data)
    raise ValueError("BrowserGym predicate source must be dom or accessibility")


@dataclass(frozen=True)
class _Rule:
    when: tuple[_DOMPredicate | _AXPredicate, ...]
    action: str

    @classmethod
    def from_dict(cls, data):
        _fields(data, {"when", "action"}, "BrowserGym policy rule")
        return cls(
            tuple(
                _predicate(item)
                for item in _list(data["when"], 0, _MAX_PREDICATES, "BrowserGym rule conditions")
            ),
            _name(data["action"], "BrowserGym policy action ID"),
        )

    def to_dict(self):
        return {"when": [test.to_dict() for test in self.when], "action": self.action}


@dataclass(frozen=True)
class _Decision:
    action: str
    rule: int
    observation_id: str

    def record(self):
        return {"rule": self.rule, "observation_id": self.observation_id}


@dataclass(frozen=True)
class _BoundPolicy:
    rules: tuple[tuple[tuple[_BoundDOM | _AXPredicate, ...], str], ...]

    def choose(self, observation):
        for index, (predicates, action) in enumerate(self.rules):
            if all(predicate.matches(observation) for predicate in predicates):
                return _Decision(action, index, fingerprint(observation))
        return None


@dataclass(frozen=True)
class BrowserGymPolicy:
    """A finite, ordered collection of observation conditions and typed action IDs."""

    rules: tuple[_Rule, ...]

    @classmethod
    def from_dict(cls, data):
        """Validate the policy grammar and its first-match rule ordering."""
        _fields(data, {"schema_version", "rules"}, "BrowserGym observation policy")
        if type(data["schema_version"]) is not int or data["schema_version"] != _POLICY_VERSION:
            raise ValueError("Unsupported BrowserGym observation policy schema version")
        rules = tuple(
            _Rule.from_dict(row)
            for row in _list(data["rules"], 1, _MAX_POLICY_RULES, "BrowserGym policy rules")
        )
        if any(not rule.when for rule in rules[:-1]):
            raise ValueError("An unconditional BrowserGym rule must be the final rule")
        return cls(rules)

    def require_actions(self, actions):
        """Require every rule to select an action declared for this case."""
        if any(rule.action not in actions for rule in self.rules):
            raise ValueError("BrowserGym policy contains an undeclared action ID")

    def bind(self, task):
        """Bind DOM conditions to the fixture task's typed observation declarations."""
        signals = {item.name: item for item in task.observations}
        return _BoundPolicy(
            tuple(
                (
                    tuple(
                        test.bind(signals) if isinstance(test, _DOMPredicate) else test
                        for test in rule.when
                    ),
                    rule.action,
                )
                for rule in self.rules
            )
        )

    def to_dict(self):
        return {"schema_version": _POLICY_VERSION, "rules": [rule.to_dict() for rule in self.rules]}
