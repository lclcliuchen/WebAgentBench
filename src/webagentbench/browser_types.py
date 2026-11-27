"""Declarative actions and observations for local browser fixtures."""

import re
from dataclasses import dataclass
from functools import lru_cache

from .model import _fields

_MAX_ACTIONS = 32
_MAX_TEXT = 4096
_TEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_ACTIONS = {"click", "fill", "select", "check", "uncheck", "press"}
_ACTION_VALUES = {"fill", "select", "press"}
_ELEMENT_KEYS = {
    "Enter",
    "Escape",
    "Tab",
    "Space",
    "Backspace",
    "Delete",
    "Home",
    "End",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
}
_OBSERVATIONS = {"text", "value", "number", "checked"}
_ACTION_FIELDS = frozenset({"type", "target"})
_ACTION_VALUE_FIELDS = frozenset({"type", "target", "value"})
_OBSERVATION_FIELDS = frozenset({"type", "target"})


@lru_cache(maxsize=8192)
def _target(value):
    if not isinstance(value, str) or not _TEST_ID.fullmatch(value):
        raise ValueError("Target must be a plain data-testid of up to 128 characters")
    return value


@dataclass(frozen=True, slots=True)
class _Action:
    kind: str
    target: str
    value: str | None = None

    @classmethod
    def from_dict(cls, data):
        kind = data.get("type") if isinstance(data, dict) else None
        if not isinstance(kind, str) or kind not in _ACTIONS:
            raise ValueError("Browser action must be click, fill, select, check, uncheck or press")
        has_value = kind in _ACTION_VALUES
        _fields(data, _ACTION_VALUE_FIELDS if has_value else _ACTION_FIELDS, "Browser action")
        value = None
        if has_value:
            value = data["value"]
            if not isinstance(value, str) or len(value) > _MAX_TEXT:
                raise ValueError(
                    f"Browser action value must be a string of up to {_MAX_TEXT} characters"
                )
        if kind == "press" and value not in _ELEMENT_KEYS:
            raise ValueError("Browser key action requires a supported single element key")
        return cls(kind, _target(data["target"]), value)

    def to_dict(self):
        result = {"type": self.kind, "target": self.target}
        if self.value is not None:
            result["value"] = self.value
        return result


def _observation(kind, target):
    if not isinstance(kind, str) or kind not in _OBSERVATIONS:
        raise ValueError("Browser observation must be text, value, number or checked")
    return _Observation(kind, _target(target))


@dataclass(frozen=True, slots=True)
class _Observation:
    kind: str
    target: str

    @classmethod
    def from_dict(cls, data):
        _fields(data, _OBSERVATION_FIELDS, "Browser observation")
        return _observation(data["type"], data["target"])

    def to_dict(self):
        return {"type": self.kind, "target": self.target}
