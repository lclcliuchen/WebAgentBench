"""Run allowlisted BrowserGym tasks against pinned local MiniWoB assets."""

import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cached_property
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from math import isfinite
from operator import add, mul, sub
from pathlib import Path, PurePosixPath
from time import monotonic

from ._miniwob_credentials import (
    _credential_input,
    _credential_position,
    _credential_reference,
    _validate_credential_frame,
    _verify_credential_transition,
)
from ._miniwob_directory import (
    _agreement_reference,
    _directory_reference,
    _validate_directory_frame,
    _verify_directory_transition,
)
from ._miniwob_editor import (
    _FORMATS,
    _apply_format,
    _editor_reference,
    _editor_runs,
    _editor_span,
    _verify_editor_transition,
)
from ._miniwob_exploration import EXPLORATION_REFERENCES
from ._miniwob_feed import (
    _POST_CONTROLS,
    _feed_control,
    _feed_controls,
    _feed_position,
    _feed_reference,
    _validate_feed_frame,
    _verify_feed_transition,
)
from ._miniwob_flights import (
    _apply_flight_query,
    _choose_flight_suggestion,
    _flight_query,
    _flight_reference,
    _validate_flight_frame,
    _verify_flight_transition,
    _wait_flight_click,
)
from ._miniwob_food import (
    _food_reference,
    _validate_food_frame,
    _verify_food_transition,
)
from ._miniwob_forms import (
    FORM_REFERENCES,
    _validate_form_frame,
    _verify_form_transition,
)
from ._miniwob_gestures import _perform_gesture, _place_shape, _pointer_drag
from ._miniwob_inbox import (
    _inbox_reference,
    _validate_inbox_frame,
    _verify_inbox_transition,
)
from ._miniwob_market import (
    _buy_below,
    _market_cents,
    _market_reference,
    _verify_market_transition,
)
from ._miniwob_pointer import (
    _HEAT_LIMITS,
    POINTER_REFERENCES,
    _slot_range,
    _validate_pointer_frame,
    _verify_pointer_transition,
)
from ._miniwob_selection import (
    SELECTION_REFERENCES,
    _hex_color,
    _validate_selection_frame,
    _verify_selection_transition,
)
from ._miniwob_spatial import (
    _ANGLE_ANCHORS,
    _TRANSFER_LIMIT,
    SPATIAL_REFERENCES,
    _local_point,
    _stroke_points,
    _validate_spatial_frame,
    _verify_spatial_transition,
)
from ._miniwob_tasks import (
    BROWSERGYM_VERSION,
    COMMON_ASSETS,
    MINIWOB_REVISION,
    PLAYWRIGHT_VERSION,
    SCENE_ASSETS,
    TASKS,
    WIDGET_ASSETS,
    WIDGET_HACKS,
)
from ._miniwob_terminal import (
    _apply_terminal_input,
    _terminal_position,
    _terminal_reference,
    _validate_mock_file,
    _validate_terminal_frame,
    _verify_terminal_transition,
)
from ._miniwob_tickets import (
    _ticket_reference,
    _validate_ticket_frame,
    _verify_ticket_transition,
)
from ._miniwob_views import _read_context, _read_labels, _read_tiles
from ._miniwob_widgets import WIDGET_REFERENCES
from .browser import (
    _RESOURCES,
    _bounded_read,
    _read_local_fixture,
    _remaining,
    _TaskError,
    _validate_timeout,
)
from .model import _fields, _label, fingerprint, json_text, load_json

_ORIGIN = "https://webagentbench-miniwob.invalid"
_SCHEMA = 1
_MAX_CASES = 256
_MAX_ACTIONS = 32
_MAX_TEXT = 4096
_MAX_CONTROLS = 32
_MAX_RULES = 32
_MAX_PREDICATES = 8
_MAX_SLIDER_VALUE = 200
_MAX_SLIDER_MOVEMENT = 100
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
_TARGET_ACTIONS = ("click", "check", "uncheck", "select", "focus", "hover", "highlight")
_LABELED_ACTIONS = (
    *_TARGET_ACTIONS,
    "adjust",
    "fill-field",
    "place",
    "format-text",
    "flight-query",
)
_GESTURE_ACTIONS = (
    "mark",
    "drag",
    "resize",
    "scroll-edge",
    "stroke",
    "probe",
    "point-click",
    "slot-range",
    "orient",
)
_DIRECTIONS = {
    "drag": ("left", "right", "up", "down", "inside"),
    "resize": ("smaller", "larger"),
    "scroll-edge": ("top", "bottom"),
}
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
_SHAPE_OBSERVATION = re.compile(
    r"(?:large|small) (?:red|green|blue|aqua|black|magenta|yellow) "
    r"(?:circle|rectangle|triangle|digit [0-9]|letter [A-Za-z])"
)


def _text(value, context, *, empty=False):
    if not isinstance(value, str) or len(value) > _MAX_TEXT or (not empty and not value.strip()):
        raise ValueError(f"{context} must be text of at most {_MAX_TEXT} characters")
    return value


@dataclass(frozen=True)
class MiniWoBAction:
    """A typed interaction with an observed control or fixed form field."""

    kind: str
    value: str | None = None
    number: int | None = None
    selection: tuple[str, ...] = ()
    order: tuple[int, int] | None = None
    field_text: str | None = None
    point: tuple[int, int] | None = None
    axis: str | None = None
    stroke: tuple[tuple[int, int], ...] = ()

    @classmethod
    def from_dict(cls, data):
        """Parse a semantic action."""
        kind = data.get("type") if isinstance(data, dict) else None
        if kind in _TARGET_ACTIONS:
            _fields(data, {"type", "label"}, "MiniWoB target action")
            return cls(kind, _text(data["label"], "MiniWoB target label"))
        if kind == "fill":
            _fields(data, {"type", "text"}, "MiniWoB fill action")
            return cls(kind, _text(data["text"], "MiniWoB input", empty=True))
        if kind == "fill-field":
            _fields(data, {"type", "label", "text"}, "MiniWoB labeled input")
            return cls(
                kind,
                _text(data["label"], "MiniWoB field label"),
                field_text=_text(data["text"], "MiniWoB field input", empty=True),
            )
        if kind == "flight-query":
            _fields(data, {"type", "label", "text"}, "MiniWoB airport query")
            label = _text(data["label"], "MiniWoB airport field")
            return cls(kind, label, field_text=_flight_query(label, data["text"]))
        if kind == "buy-below":
            _fields(data, {"type", "cents"}, "MiniWoB market fixture quote limit")
            return cls(kind, number=_market_cents(data["cents"]))
        if kind == "list-mock-files":
            _fields(data, {"type"}, "MiniWoB terminal fixture file listing")
            return cls(kind)
        if kind == "remove-mock-file":
            _fields(data, {"type", "name"}, "MiniWoB terminal fixture file removal")
            return cls(kind, _validate_mock_file(data["name"]))
        if kind == "format-text":
            _fields(data, {"type", "label", "text"}, "MiniWoB editor formatting")
            if data["label"] not in _FORMATS:
                raise ValueError("Unknown MiniWoB editor style")
            return cls(
                kind, data["label"], field_text=_text(data["text"], "MiniWoB formatted text")
            )
        if kind == "submit":
            _fields(data, {"type"}, "MiniWoB submit action")
            return cls(kind)
        if kind == "select-many":
            _fields(data, {"type", "labels"}, "MiniWoB multiple selection")
            labels = data["labels"]
            if not isinstance(labels, list) or len(labels) > _MAX_CONTROLS:
                raise ValueError("MiniWoB selection has too many labels or uses an invalid list")
            names = tuple(_text(label, "MiniWoB option label") for label in labels)
            if len(set(names)) != len(names):
                raise ValueError("MiniWoB selection labels must be distinct")
            return cls(kind, selection=names)
        if kind == "reorder":
            _fields(data, {"type", "source", "destination"}, "MiniWoB list reorder")
            source, destination = data["source"], data["destination"]
            if any(
                type(index) is not int or not 0 <= index < _MAX_CONTROLS
                for index in (source, destination)
            ):
                raise ValueError("MiniWoB reorder positions must be valid zero-based indices")
            if source == destination:
                raise ValueError("MiniWoB reorder positions must differ")
            return cls(kind, order=(source, destination))
        if kind == "adjust":
            _fields(data, {"type", "label", "number"}, "MiniWoB slider adjustment")
            number = data["number"]
            if type(number) is not int or not -_MAX_SLIDER_VALUE <= number <= _MAX_SLIDER_VALUE:
                raise ValueError("MiniWoB slider adjustment needs a bounded integer")
            return cls(kind, _text(data["label"], "MiniWoB slider label"), number=number)
        if kind == "mark":
            _fields(data, {"type", "x", "y"}, "MiniWoB plot point")
            x, y = data["x"], data["y"]
            if type(x) is not int or type(y) is not int or not 2 <= x <= 149 or not 2 <= y <= 129:
                raise ValueError("MiniWoB marks must lie inside the bounded local plot")
            return cls(kind, point=(x, y))
        if kind == "stroke":
            _fields(data, {"type", "points"}, "MiniWoB plot stroke")
            return cls(kind, stroke=_stroke_points(data["points"]))
        if kind == "place":
            _fields(data, {"type", "label", "x", "y"}, "MiniWoB shape placement")
            label = _text(data["label"], "MiniWoB shape label")
            return cls(kind, label, point=_local_point([data["x"], data["y"]], _TRANSFER_LIMIT))
        if kind in ("probe", "point-click"):
            _fields(data, {"type", "x", "y"}, "MiniWoB heat-map point")
            return cls(kind, point=_local_point([data["x"], data["y"]], _HEAT_LIMITS))
        if kind == "slot-range":
            _fields(data, {"type", "start", "end"}, "MiniWoB calendar range")
            return cls(kind, order=_slot_range(data["start"], data["end"]))
        if kind == "orient":
            _fields(data, {"type", "face"}, "MiniWoB cube orientation")
            face = data["face"]
            if type(face) is not int or not 1 <= face <= 6:
                raise ValueError("MiniWoB cube face must be an integer from 1 to 6")
            return cls(kind, number=face)
        if kind == "post-control":
            _fields(data, {"type", "post", "label"}, "MiniWoB feed control")
            post, label = data["post"], data["label"]
            if type(post) is not int or not 0 <= post < 12 or label not in _POST_CONTROLS:
                raise ValueError("Invalid MiniWoB post position or control")
            return cls(kind, label, number=post)
        if kind in tuple(_DIRECTIONS):
            _fields(
                data,
                {"type", "direction", "axis"} if kind == "resize" else {"type", "direction"},
                "MiniWoB directional gesture",
            )
            direction, axis = data["direction"], data.get("axis")
            if direction not in _DIRECTIONS[kind] or (
                kind == "resize" and axis not in ("width", "height")
            ):
                raise ValueError("Invalid MiniWoB gesture direction or resize axis")
            return cls(kind, direction, axis=axis)
        raise ValueError("Unknown MiniWoB action")

    def to_dict(self):
        """Serialize the typed interaction."""
        result = {"type": self.kind}
        if self.kind in _LABELED_ACTIONS:
            result["label"] = self.value
        if self.kind == "fill":
            result["text"] = self.value
        if self.kind in ("fill-field", "format-text", "flight-query"):
            result["text"] = self.field_text
        if self.kind == "buy-below":
            result["cents"] = self.number
        if self.kind == "remove-mock-file":
            result["name"] = self.value
        if self.kind == "select-many":
            result["labels"] = list(self.selection)
        if self.kind == "reorder":
            result["source"], result["destination"] = self.order
        if self.kind == "adjust":
            result["number"] = self.number
        if self.kind in ("mark", "place", "probe", "point-click"):
            result["x"], result["y"] = self.point
        if self.kind == "slot-range":
            result["start"], result["end"] = self.order
        if self.kind == "orient":
            result["face"] = self.number
        if self.kind == "post-control":
            result["post"], result["label"] = self.number, self.value
        if self.kind == "stroke":
            result["points"] = [list(point) for point in self.stroke]
        if self.kind in _DIRECTIONS:
            result["direction"] = self.value
        if self.kind == "resize":
            result["axis"] = self.axis
        return result


def _case_action(data, task):
    action = MiniWoBAction.from_dict(data)
    spec = TASKS[task]
    if action.kind not in spec.actions:
        raise ValueError(f"MiniWoB policy contains an action unsupported by {task!r}")
    if action.kind == "drag" and action.value not in spec.directions:
        raise ValueError(f"MiniWoB drag direction unavailable to {task!r}")
    if (
        action.kind in ("check", "uncheck")
        and spec.check_labels
        and action.value not in spec.check_labels
    ):
        raise ValueError(f"MiniWoB check applies to a different control in {task!r}")
    if action.kind == "fill-field" and spec.field_labels and action.value not in spec.field_labels:
        raise ValueError(f"MiniWoB fill applies to a different control in {task!r}")
    if spec.context_mode == "credential-form" and action.kind == "fill-field":
        if not _credential_input(action.value, action.field_text):
            raise ValueError("Input is outside the pinned MiniWoB credential fixture alphabet")
    if action.kind == "post-control" and action.value not in _feed_controls(spec.context_mode):
        raise ValueError(f"MiniWoB feed control is unavailable to {task!r}")
    if (
        action.kind == "fill"
        and spec.scene_assets == "color-picker"
        and not _hex_color(action.value)
    ):
        raise ValueError("MiniWoB color input needs six uppercase hexadecimal digits")
    return action


@dataclass(frozen=True)
class _Predicate:
    kind: str
    value: str | int
    checked: bool | None = None

    @classmethod
    def from_dict(cls, data, spec):
        kind = data.get("type") if isinstance(data, dict) else None
        if kind == "step":
            _fields(data, {"type", "index"}, "MiniWoB step condition")
            if type(data["index"]) is not int or not 0 <= data["index"] < _MAX_ACTIONS:
                raise ValueError("MiniWoB step condition has an invalid index")
            return cls(kind, data["index"])
        if kind == "checked" and (spec.checks or spec.multi_select or spec.selected_buttons):
            _fields(data, {"type", "label", "state"}, "MiniWoB check condition")
            if type(data["state"]) is not bool:
                raise ValueError("MiniWoB check condition needs a boolean state")
            if spec.check_labels and data["label"] not in spec.check_labels:
                raise ValueError("MiniWoB condition needs a checkable control")
            return cls(kind, _text(data["label"], "MiniWoB check condition label"), data["state"])
        if kind == "label" and spec.labels:
            _fields(data, {"type", "label"}, "MiniWoB label condition")
            return cls(kind, _text(data["label"], "MiniWoB label condition value"))
        if (kind == "value" and spec.field) or (kind == "context" and spec.context):
            _fields(data, {"type", "text"}, "MiniWoB text condition")
            return cls(kind, _text(data["text"], "MiniWoB text condition value", empty=True))
        raise ValueError("Condition refers to an observation unavailable to this MiniWoB task")

    def matches(self, frame, step):
        if self.kind == "step":
            return step == self.value
        if self.kind == "label":
            return self.value in frame.labels
        if self.kind == "checked":
            return any(
                label == self.value and state == self.checked
                for label, state in zip(frame.labels, frame.checked, strict=True)
            )
        if self.kind == "context":
            return self.value in frame.context
        return frame.value == self.value

    def to_dict(self):
        if self.kind == "step":
            return {"type": self.kind, "index": self.value}
        if self.kind == "label":
            return {"type": self.kind, "label": self.value}
        if self.kind == "checked":
            return {"type": self.kind, "label": self.value, "state": self.checked}
        return {"type": self.kind, "text": self.value}


@dataclass(frozen=True)
class _Rule:
    when: tuple[_Predicate, ...]
    action: MiniWoBAction

    @classmethod
    def from_dict(cls, data, task):
        _fields(data, {"when", "action"}, "MiniWoB policy rule")
        when = data["when"]
        if not isinstance(when, list) or len(when) > _MAX_PREDICATES:
            raise ValueError(f"A MiniWoB rule permits at most {_MAX_PREDICATES} conditions")
        return cls(
            tuple(_Predicate.from_dict(condition, TASKS[task]) for condition in when),
            _case_action(data["action"], task),
        )

    def matches(self, frame, step):
        return all(condition.matches(frame, step) for condition in self.when)

    def to_dict(self):
        return {
            "when": [condition.to_dict() for condition in self.when],
            "action": self.action.to_dict(),
        }


def _validate_seed(seed):
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("MiniWoB seed must be an unsigned 32-bit integer")


@dataclass(frozen=True)
class _Case:
    identifier: str
    task: str
    seed: int
    max_actions: int
    timeout_ms: int
    actions: tuple[MiniWoBAction, ...] | None = None
    rules: tuple[_Rule, ...] | None = None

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
        _validate_seed(seed)
        if type(budget) is not int or not 1 <= budget <= _MAX_ACTIONS:
            raise ValueError(f"MiniWoB max_actions must be from 1 to {_MAX_ACTIONS}")
        _validate_timeout(data["timeout_ms"])
        policy = data["policy"]
        kind = policy.get("type") if isinstance(policy, dict) else None
        actions = rules = None
        if kind == "reference":
            _fields(policy, {"type"}, "MiniWoB reference policy")
        elif kind == "script":
            _fields(policy, {"type", "actions"}, "MiniWoB script policy")
            sequence = policy["actions"]
            if not isinstance(sequence, list) or len(sequence) > _MAX_ACTIONS:
                raise ValueError(f"MiniWoB script must contain at most {_MAX_ACTIONS} actions")
            actions = tuple(_case_action(item, task) for item in sequence)
        elif kind == "rules":
            _fields(policy, {"type", "rules"}, "MiniWoB observation policy")
            entries = policy["rules"]
            if not isinstance(entries, list) or not 1 <= len(entries) <= _MAX_RULES:
                raise ValueError(f"MiniWoB policy requires 1 to {_MAX_RULES} rules")
            rules = tuple(_Rule.from_dict(entry, task) for entry in entries)
            if any(not rule.when for rule in rules[:-1]):
                raise ValueError("An unconditional MiniWoB rule must be last")
        else:
            raise ValueError("MiniWoB policy must be reference, script or rules")
        return cls(identifier, task, seed, budget, data["timeout_ms"], actions, rules)

    def to_dict(self):
        policy = {"type": "reference"}
        if self.actions is not None:
            policy = {"type": "script", "actions": [action.to_dict() for action in self.actions]}
        elif self.rules is not None:
            policy = {"type": "rules", "rules": [rule.to_dict() for rule in self.rules]}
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

    @cached_property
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
            if task.widget_hacks:
                files.update(WIDGET_HACKS)
            if task.scene_assets:
                files.update(SCENE_ASSETS[task.scene_assets])
        return dict(sorted(files.items()))


def _numbers(text, count):
    parts = text.split(",")
    if len(parts) != count:
        raise ValueError("MiniWoB widget observation has an invalid coordinate count")
    values = tuple(float(part) for part in parts)
    if any(not isfinite(value) or abs(value) > 4096 for value in values):
        raise ValueError("MiniWoB widget observation has an invalid coordinate")
    return values


@dataclass(frozen=True)
class _Frame:
    labels: tuple[str, ...]
    checked: tuple[bool, ...]
    value: str | None
    reward: float
    raw_reward: float
    terminated: bool
    context: tuple[str, ...] | None = None
    fields: tuple[str, ...] | None = None

    @classmethod
    def from_dict(cls, data, spec):
        _fields(
            data,
            {"labels", "checked", "value", "reward", "raw_reward", "terminated"}
            | ({"context"} if spec.context else set())
            | ({"fields"} if spec.fields else set()),
            "MiniWoB frame",
        )
        labels, checked, value = data["labels"], data["checked"], data["value"]
        label_limit = {"calendar-pages": 34, "flight-menu": 37}.get(spec.label_mode, _MAX_CONTROLS)
        if (
            not isinstance(labels, list)
            or len(labels) > label_limit
            or (bool(spec.labels) != bool(labels) and not spec.label_can_disappear)
        ):
            raise ValueError("Invalid MiniWoB control labels")
        labels = tuple(_text(label, "MiniWoB control label") for label in labels)
        if (
            spec.fixed_labels
            and labels != spec.fixed_labels
            and (labels or not spec.label_can_disappear)
        ):
            raise ValueError("MiniWoB labels do not match the task's declared controls")
        navigation = tuple(label for label in labels if label in spec.navigation_labels)
        if navigation != spec.navigation_labels:
            raise ValueError("MiniWoB navigation controls are missing or out of order")
        if not isinstance(checked, list) or any(type(item) is not bool for item in checked):
            raise ValueError("Invalid MiniWoB check states")
        if len(checked) != (
            len(labels) if spec.checks or spec.multi_select or spec.selected_buttons else 0
        ):
            raise ValueError("MiniWoB check states do not match the controls")
        if spec.check_labels and any(
            state and label not in spec.check_labels
            for label, state in zip(labels, checked, strict=True)
        ):
            raise ValueError("MiniWoB observation checked a control outside its selection group")
        if spec.field:
            value = _text(value, "MiniWoB field value", empty=True)
        elif value is not None:
            raise ValueError("MiniWoB frame has an undeclared field")
        reward, raw, done = data["reward"], data["raw_reward"], data["terminated"]
        if type(raw) not in (int, float) or not -1 <= raw <= 1:
            raise ValueError("MiniWoB raw reward is outside the task reward range")
        if type(reward) not in (int, float) or reward != int(raw > 0) or type(done) is not bool:
            raise ValueError("MiniWoB task reward or termination is invalid")
        context = data.get("context")
        if spec.context:
            bounds = (
                spec.context_size
                if isinstance(spec.context_size, tuple)
                else (spec.context_size,) * 2
            )
            if not isinstance(context, list) or not bounds[0] <= len(context) <= bounds[1]:
                raise ValueError("MiniWoB context does not match the task's visible text")
            context = tuple(_text(text, "MiniWoB context text", empty=True) for text in context)
            if spec.context_mode == "shapes" and any(
                _SHAPE_OBSERVATION.fullmatch(item) is None for item in context
            ):
                raise ValueError("Invalid MiniWoB SVG shape observation")
            if spec.context_mode == "expanded" and context[0] not in ("false", "true"):
                raise ValueError("Invalid MiniWoB disclosure state")
            if spec.context_mode == "tiles" and context:
                entries = [entry.partition(":") for entry in context]
                if (
                    len(entries) != 5
                    or tuple(label for label, _, _ in entries) != labels
                    or {value for _, _, value in entries} != set("12345")
                ):
                    raise ValueError("Invalid MiniWoB numbered tile observation")
            if spec.context_mode == "tiles" and (
                len(set(labels)) != len(labels)
                or any(
                    re.fullmatch(r"Tile [0-9]{1,3} [0-9]{1,3}", label) is None for label in labels
                )
            ):
                raise ValueError("Invalid MiniWoB tile position")
            if spec.context_mode == "polygon" and context[0] not in ("3", "4", "5", "6", "7"):
                raise ValueError("Invalid MiniWoB polygon side count")
            if spec.context_mode == "blocks" and any(
                re.fullmatch(r"[1-9]|10", item) is None for item in context
            ):
                raise ValueError("Invalid MiniWoB count of visible blocks")
            if spec.context_mode == "menu-icons":
                if context[0] and re.fullmatch(r"ui-icon-[a-z0-9-]+", context[0]) is None:
                    raise ValueError("Invalid MiniWoB prompt icon")
                icons = [entry.partition(":") for entry in context[1:]]
                if any(
                    not symbol or label not in labels or not icon.startswith("ui-icon-")
                    for label, symbol, icon in icons
                ):
                    raise ValueError("Invalid MiniWoB icon menu observation")
            if spec.label_mode == "calendar-pages":
                if not labels or labels[0] != "Date picker" or bool(context) != (len(labels) > 1):
                    raise ValueError("MiniWoB calendar controls disagree with the visible month")
                if context:
                    datetime.strptime(" ".join(context[0].split()), "%B %Y")
            numeric_counts = {"points": 2, "bounds": 4, "translation": 2, "scroll": 2}
            if spec.context_mode in numeric_counts:
                for item in context:
                    _numbers(item, numeric_counts[spec.context_mode])
            if spec.context_mode == "cards" and any(
                re.fullmatch(r"Card [1-3]:[0-9]{1,2}", item) is None for item in context
            ):
                raise ValueError("Invalid MiniWoB visible card observation")
            if spec.context_mode == "shades" and any(
                item not in ("red", "green", "blue") for item in context
            ):
                raise ValueError("Invalid MiniWoB shade observation")
            if spec.label_mode == "shapes" and labels != tuple(
                f"Shape {index}" for index in range(1, len(context) + 1)
            ):
                raise ValueError("MiniWoB shape controls do not match the observed SVG")
            if "adjust" in spec.actions and any(
                re.fullmatch(r"-?[0-9]{1,3}", item) is None or abs(int(item)) > _MAX_SLIDER_VALUE
                for item in context
            ):
                raise ValueError("MiniWoB slider observation is outside the task's integer range")
            _validate_spatial_frame(spec.context_mode, context, labels)
            _validate_pointer_frame(spec.context_mode, context)
            if spec.context_mode == "editor":
                _editor_runs(context)
            if spec.context_mode in ("feed-menu", "feed-selection"):
                _validate_feed_frame(spec.context_mode, context)
            if spec.context_mode == "inbox":
                _validate_inbox_frame(context, labels, value)
            if spec.context_mode == "ticket-list":
                _validate_ticket_frame(context, labels)
            if spec.context_mode == "flight-menu":
                _validate_flight_frame(context, labels)
            if spec.context_mode == "food-menu":
                _validate_food_frame(context, labels)
            if spec.context_mode == "mock-terminal":
                _validate_terminal_frame(context)
            if (
                spec.context_mode == "market-quote"
                and re.fullmatch(r"[A-Z]{3}", context[0]) is None
            ):
                raise ValueError("Invalid MiniWoB market fixture symbol")
            if (
                spec.context_mode == "transformed-text"
                and re.fullmatch(r"[A-Za-z0-9]{3,5}", context[0]) is None
            ):
                raise ValueError("Invalid displayed MiniWoB transformed text")
            if spec.context_mode == "agreement":
                position, maximum = _numbers(context[0], 2)
                if not 0 <= position <= maximum:
                    raise ValueError("MiniWoB agreement scroll position is outside the text")
            _validate_directory_frame(spec.context_mode, context, labels)
        _validate_form_frame(spec, context, labels)
        _validate_selection_frame(spec.label_mode, spec.context_mode, context, labels)
        if spec.label_mode == "grid-list" and (len(labels) != 9 or len(set(labels)) != 9):
            raise ValueError("Invalid MiniWoB grid ordering")
        fields = data.get("fields")
        if spec.fields:
            if not isinstance(fields, list) or len(fields) != len(labels):
                raise ValueError("MiniWoB field values do not match the labeled controls")
            fields = tuple(_text(text, "MiniWoB field value", empty=True) for text in fields)
            if spec.field_labels and any(
                value and label not in spec.field_labels
                for label, value in zip(labels, fields, strict=True)
            ):
                raise ValueError("MiniWoB observation populated a control outside its input group")
        if spec.context_mode == "credential-form":
            _validate_credential_frame(spec, context, labels, fields)
        return cls(labels, tuple(checked), value, float(reward), float(raw), done, context, fields)

    def to_dict(self):
        data = {
            "labels": list(self.labels),
            "checked": list(self.checked),
            "value": self.value,
            "reward": self.reward,
            "raw_reward": self.raw_reward,
            "terminated": self.terminated,
        }
        if self.context is not None:
            data["context"] = list(self.context)
        if self.fields is not None:
            data["fields"] = list(self.fields)
        return data


def _reference_actions(task, goal, frame):
    if task == "click-button-sequence" and goal == "Click button ONE, then click button TWO.":
        return (MiniWoBAction("click", "ONE"), MiniWoBAction("click", "TWO"))
    if task in ("click-button", "click-link", "unicode-test"):
        pattern = (
            r'Click on the "(.+)" button\.'
            if task != "click-link"
            else r'Click on the link "(.+)"\.'
        )
        match = re.fullmatch(pattern, goal)
        if match is not None:
            return (MiniWoBAction("click", match[1]),)
    if task == "enter-text":
        match = re.fullmatch(r'Enter "(.+)" into the text field and press Submit\.', goal)
        if match is not None:
            return (MiniWoBAction("fill", match[1]), MiniWoBAction("submit"))
    if task in (
        "click-checkboxes",
        "click-checkboxes-large",
        "click-checkboxes-transfer",
        "click-option",
    ):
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


def _navigation_action(task, goal, frame, steps):
    tabs = task in ("click-tab-2", "click-tab-2-easy", "click-tab-2-medium", "click-tab-2-hard")
    pattern = (
        r'Switch between the tabs to find and click on the link "(.+)"\.'
        if tabs
        else r'Expand the sections below, to find and click on the link "(.+)"\.'
    )
    match = re.fullmatch(pattern, goal)
    if match is None:
        raise ValueError(f"Unrecognized goal for pinned MiniWoB task {task!r}")
    if match[1] in frame.labels:
        return MiniWoBAction("click", match[1])
    visited = {step["action"]["label"] for step in steps}
    controls = TASKS[task].navigation_labels
    if task == "click-tab-2-hard":
        controls = tuple(label for label in frame.labels if label.isdecimal())
    if tabs:
        controls = controls[1:]
    return next((MiniWoBAction("click", label) for label in controls if label not in visited), None)


def _form_action(task, goal, frame):
    answer = None
    if task == "choose-list":
        match = re.fullmatch(r"Select (.+) from the list and click Submit\.", goal)
        if match is not None:
            answer = match[1]
    elif task == "enter-text-dynamic":
        match = re.fullmatch(r'Enter "(.+)" into the text field and press Submit\.', goal)
        if match is not None:
            answer = match[1]
    elif task == "read-table":
        match = re.fullmatch(
            r"Enter the value of (.+) into the text field and press Submit\.", goal
        )
        if match is not None:
            cells = iter(frame.context)
            rows = dict(zip(cells, cells, strict=True))
            answer = rows.get(match[1])
    elif task == "simple-arithmetic":
        match = re.fullmatch(r"([0-9]) ([-+x]) ([0-9]) =", frame.context[0])
        if match is not None:
            operation = {"+": add, "-": sub, "x": mul}[match[2]]
            answer = str(operation(int(match[1]), int(match[3])))
    elif task == "enter-time":
        match = re.fullmatch(
            r"Enter (1[0-2]|[1-9]):([0-5][0-9])\s+([AP])M as the time and press submit\.", goal
        )
        if match is not None:
            hour = int(match[1]) % 12 + (12 if match[3] == "P" else 0)
            answer = f"{hour:02d}:{match[2]}"
    elif task == "enter-date":
        match = re.fullmatch(
            r"Enter ([0-9]{2}/[0-9]{2}/[0-9]{4}) as the date and hit submit\.", goal
        )
        if match is not None:
            answer = datetime.strptime(match[1], "%m/%d/%Y").date().isoformat()
    elif task == "enter-text-2":
        match = re.fullmatch(
            r'Type "(.+)" in all (upper|lower) case letters in the text input and press Submit\.',
            goal,
        )
        if match is not None:
            answer = match[1].upper() if match[2] == "upper" else match[1].lower()
    elif task == "find-word":
        match = re.match(r"Find the ([0-9]+)(?:st|nd|rd|th) word in the paragraph,", goal)
        words = frame.context[0].split()
        if match is not None and 1 <= int(match[1]) <= len(words):
            answer = re.sub(r"[^a-zA-Z0-9]", "", words[int(match[1]) - 1])
    elif task == "scroll-text":
        words = frame.context[0].split()
        if words:
            answer = re.sub(r"[^a-zA-Z0-9]", "", words[-1])
    elif task == "simple-algebra":
        match = re.fullmatch(r"(x|[0-9]+) ([-+]) (x|[0-9]+) = ([0-9]+)", frame.context[0])
        if match is not None and (match[1] == "x") != (match[3] == "x"):
            left, sign, right, total = match.groups()
            known = int(right if left == "x" else left)
            if sign == "+":
                answer = str(int(total) - known)
            elif left == "x":
                answer = str(int(total) + known)
            else:
                answer = str(known - int(total))
    if answer is None:
        raise ValueError(f"Unrecognized goal or visible content for pinned MiniWoB task {task!r}")
    if frame.value == answer:
        return MiniWoBAction("submit")
    return MiniWoBAction("select" if task == "choose-list" else "fill", answer)


def _shape_action(task, goal, frame):
    if task == "identify-shape":
        kind = frame.context[0].split()[2]
        return MiniWoBAction("click", "Number" if kind == "digit" else kind.capitalize())
    if task == "count-shape":
        description = re.fullmatch(r"How many (.+)s are there\?", goal)
    else:
        description = re.fullmatch(r"Click on a (.+)", goal)
    if description is None:
        raise ValueError(f"Unrecognized shape description for pinned MiniWoB task {task!r}")
    term = description[1].split()
    properties, target = set(term[:-1]), term[-1]
    matching = []
    for i, item in enumerate(frame.context):
        size, color, kind, *symbol = item.split()
        names = {"item", kind, *symbol}
        if kind in ("circle", "rectangle", "triangle"):
            names.add("shape")
        if properties <= {size, color} and target in names:
            matching.append(i)
    if task == "count-shape":
        return MiniWoBAction("click", str(len(matching)))
    return MiniWoBAction("click", frame.labels[matching[0]]) if matching else None


def _observed_task_action(task, goal, frame):
    if task == "read-table-2":
        cells = iter(frame.context)
        rows = dict(zip(cells, cells, strict=True))
        for label, value in zip(frame.labels, frame.fields, strict=True):
            expected = rows.get(label.removesuffix(":"))
            if expected is None:
                raise ValueError("MiniWoB field label is missing from its observed table")
            if value != expected:
                return MiniWoBAction("fill-field", label, field_text=expected)
        return MiniWoBAction("submit")
    if task == "odd-or-even":
        for index, number in enumerate(frame.context):
            position = 2 * index + (0 if int(number) % 2 else 1)
            if not frame.checked[position]:
                return MiniWoBAction("click", frame.labels[position])
        return MiniWoBAction("submit")
    if task in ("click-collapsible", "click-collapsible-nodelay"):
        return (
            MiniWoBAction("submit")
            if frame.context[0] == "true"
            else MiniWoBAction("click", frame.labels[0])
        )
    if task == "navigate-tree":
        match = re.fullmatch(
            r'Navigate through the file tree\. Find and click on the folder or file named "(.+)"\.',
            goal,
        )
        if match is not None:
            target = f"Choose {match[1]}"
            if target in frame.labels:
                return MiniWoBAction("click", target)
            return next(
                (
                    MiniWoBAction("click", label)
                    for label in frame.labels
                    if label.startswith("Open ")
                ),
                None,
            )
    if task == "grid-coordinate":
        match = re.fullmatch(r"Click on the grid coordinate (\(-?[0-2],-?[0-2]\))\.", goal)
        if match is not None:
            return MiniWoBAction("click", match[1])
    if task == "click-tab":
        match = re.fullmatch(r"Click on (Tab #[1-3])\.", goal)
        if match is not None:
            return MiniWoBAction("click", match[1])
    raise ValueError(f"Unrecognized goal for pinned MiniWoB task {task!r}")


def _sortable_action(task, goal, frame):
    if task == "drag-sort-numbers":
        sorted_labels = sorted(frame.labels, key=int)
        for index, label in enumerate(sorted_labels):
            if frame.labels[index] != label:
                return MiniWoBAction("reorder", order=(frame.labels.index(label, index + 1), index))
        return MiniWoBAction("submit")
    match = re.fullmatch(r"Drag (.+?) (to the .+|up by one position|down by one position)\.", goal)
    if match is None or match[1] not in frame.labels:
        raise ValueError("Unrecognized goal for pinned MiniWoB list movement")
    source = frame.labels.index(match[1])
    positions = {
        "to the top": 0,
        "to the bottom": len(frame.labels) - 1,
        "up by one position": source - 1,
        "down by one position": source + 1,
    }
    ordinal = re.fullmatch(r"to the ([1-5])(?:st|nd|rd|th) position", match[2])
    destination = int(ordinal[1]) - 1 if ordinal is not None else positions.get(match[2])
    if destination is None or not 0 <= destination < len(frame.labels) or destination == source:
        raise ValueError("Unrecognized destination for pinned MiniWoB list movement")
    return MiniWoBAction("reorder", order=(source, destination))


def _native_action(task, goal, frame):
    if task == "focus-text" and goal == "Focus into the textbox.":
        return MiniWoBAction("focus", "Textbox")
    if task == "focus-text-2":
        match = re.fullmatch(r"Focus into the (1st|2nd|3rd) input textbox\.", goal)
        if match is not None:
            return MiniWoBAction("focus", match[1])
    if task == "click-dialog" and goal == 'Close the dialog box by clicking the "x".':
        return MiniWoBAction("click", "Close")
    if task == "click-scroll-list":
        match = re.fullmatch(r"Select (.+) from the scroll list and click Submit\.", goal)
        if match is not None:
            required = tuple(match[1].split(", "))
            selected = {
                label for label, state in zip(frame.labels, frame.checked, strict=True) if state
            }
            if selected != set(required):
                return MiniWoBAction("select-many", selection=required)
            return MiniWoBAction("submit")
    if task == "use-spinner":
        match = re.fullmatch(r"Select (-?[0-9]+) with the spinner and hit Submit\.", goal)
        if match is not None:
            difference = int(match[1]) - int(frame.value)
            if difference:
                return MiniWoBAction("click", "Increase" if difference > 0 else "Decrease")
            return MiniWoBAction("submit")
    raise ValueError(f"Unrecognized goal for pinned MiniWoB task {task!r}")


def _slider_action(task, goal, frame):
    if task == "use-slider":
        match = re.fullmatch(r"Select (-?[0-9]+) with the slider and hit Submit\.", goal)
    else:
        match = re.fullmatch(
            r"Set the sliders to the combination \[([0-9]+),([0-9]+),([0-9]+)\] and submit\.", goal
        )
    if match is None:
        raise ValueError(f"Unrecognized goal for pinned MiniWoB task {task!r}")
    for label, value, target in zip(frame.labels, frame.context, match.groups(), strict=True):
        if int(value) != int(target):
            return MiniWoBAction("adjust", label, number=int(target))
    return MiniWoBAction("submit")


def _fixture_routes(suite, read_fixture):
    fixtures = {}
    for name, expected in suite.assets.items():
        body = read_fixture(name)
        if not isinstance(body, bytes) or sha256(body).hexdigest() != expected:
            raise ValueError(f"Pinned MiniWoB asset checksum differs for {name!r}")
        suffix = PurePosixPath(name).suffix
        content_type, resource_type = (
            ("image/gif", "image") if suffix == ".gif" else _RESOURCES[suffix]
        )
        fixtures[f"{_ORIGIN}/{name}"] = (body, content_type, resource_type)
    return fixtures


def _load_fixtures(suite, assets):
    root = Path(assets).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("MiniWoB asset root must be a directory")
    return _fixture_routes(suite, lambda name: _read_local_fixture(root, name))


def _route_fixtures(context, fixtures):
    def serve(route):
        request = route.request
        entry = fixtures.get(request.url)
        if entry is None or request.method != "GET" or request.resource_type != entry[2]:
            route.abort()
        else:
            route.fulfill(status=200, body=entry[0], content_type=entry[1], headers=_HEADERS)

    context.route("**/*", serve)


def _project_values(labels, subset, observed, default):
    if not subset:
        return observed
    if len(subset) != len(observed):
        raise _TaskError("changed_controls")
    values = dict(zip(subset, observed, strict=True))
    return [values.get(label, default) for label in labels]


def _fixture_location(page, instance, spec):
    expected = instance.url
    actual = page.url
    if actual == expected:
        return
    if not spec.empty_fragment or actual != expected + "#":
        raise _TaskError("outside_fixture")
    # The pinned search fixture uses an empty anchor for its terminal result click.
    page.evaluate(
        "() => history.replaceState(history.state, '', location.pathname + location.search)"
    )


def _frame(page, instance, spec, deadline):
    _fixture_location(page, instance, spec)
    page.set_default_timeout(_remaining(deadline))
    reward, done, _, info = instance.validate(page, [])
    if info.get("error") is not None or "RAW_REWARD_GLOBAL" not in info:
        raise _TaskError("browser_error")
    labels = _read_labels(page, spec, deadline)
    checked = (
        [
            locator.is_checked(timeout=_remaining(deadline))
            for locator in page.locator(spec.checks).all()
        ]
        if spec.checks and spec.context_mode != "digit-grid"
        else []
    )
    if spec.context_mode == "digit-grid":
        _remaining(deadline)
        checked = page.locator(spec.checks).evaluate_all("nodes => nodes.map(node => node.checked)")
    if spec.multi_select or spec.selected_buttons:
        selected = page.locator("option:checked" if spec.multi_select else ".selected")
        checked = [option.and_(selected).count() == 1 for option in page.locator(spec.labels).all()]
    checked = _project_values(labels, spec.check_labels, checked, False)
    value = None
    if spec.field:
        field = page.locator(spec.field)
        value = (
            ""
            if spec.optional_field and not field.count()
            else field.input_value(timeout=_remaining(deadline))
        )
    data = {
        "labels": labels,
        "checked": checked,
        "value": value,
        "reward": reward,
        "raw_reward": info["RAW_REWARD_GLOBAL"],
        "terminated": done,
    }
    if spec.context:
        data["context"] = _read_context(page, spec, deadline)
    if spec.fields:
        values = [
            field.input_value(timeout=_remaining(deadline))
            for field in page.locator(spec.fields).all()
        ]
        data["fields"] = _project_values(labels, spec.field_labels, values, "")
    return _Frame.from_dict(data, spec)


def _label_index(frame, action):
    matches = [index for index, label in enumerate(frame.labels) if label == action.value]
    return matches[0] if matches and (action.kind == "click" or len(matches) == 1) else None


def _action_positions(frame, action, spec=None):
    if action.kind == "post-control":
        return _feed_position(spec.context_mode, frame.context, action)
    if spec is not None and spec.context_mode == "credential-form":
        return _credential_position(frame, action)
    if spec is not None and spec.context_mode == "mock-terminal":
        return _terminal_position(frame, action)
    if spec is not None and spec.context_mode == "inbox" and action.kind in ("fill", "submit"):
        return () if frame.context[0] in ("Reply draft", "Forward draft") else None
    if spec is not None and spec.context_mode == "agreement" and frame.context[1] == "disabled":
        if action.kind == "fill" or (action.kind == "click" and action.value == "Agree"):
            return None
    if action.kind == "format-text":
        return () if _editor_span(frame.context[0], action.field_text) is not None else None
    if spec is not None and spec.context_mode == "day-planner":
        expected_size = 3 if action.kind == "slot-range" else 4
        return () if len(frame.context) == expected_size else None
    if action.kind in _LABELED_ACTIONS:
        position = _label_index(frame, action)
        if position is None:
            return None
        if spec is not None and spec.context_mode == "game-board" and frame.context[position]:
            return None
        if action.kind == "adjust" and (
            position >= len(frame.context)
            or abs(action.number - int(frame.context[position])) > _MAX_SLIDER_MOVEMENT
        ):
            return None
        return (position,)
    if action.kind == "reorder":
        return action.order if max(action.order) < len(frame.labels) else None
    if action.kind == "select-many":
        if any(label not in frame.labels for label in action.selection):
            return None
        return tuple(frame.labels.index(label) for label in action.selection)
    return ()


def _moved_labels(labels, source, destination):
    moved = list(labels)
    moved.insert(destination, moved.pop(source))
    return tuple(moved)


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


def _reorder(page, controls, positions, deadline):
    source, destination = positions
    drag = controls.nth(source).bounding_box(timeout=_remaining(deadline))
    drop = controls.nth(destination).bounding_box(timeout=_remaining(deadline))
    if drag is None or drop is None:
        raise _TaskError("changed_controls")
    start_x = drag["x"] + drag["width"] / 2
    start_y = drag["y"] + drag["height"] / 2
    finish_y = drop["y"] + drop["height"] * (0.9 if source < destination else 0.1)
    _pointer_drag(page, (start_x, start_y), (start_x, finish_y))


def _reorder_grid(page, controls, positions, deadline):
    source, destination = positions
    drag = controls.nth(source).locator("xpath=..")
    drop = controls.nth(destination).locator("xpath=..")
    origin, target = (
        element.bounding_box(timeout=_remaining(deadline)) for element in (drag, drop)
    )
    if origin is None or target is None:
        raise _TaskError("changed_controls")
    start = (origin["x"] + origin["width"] / 2, origin["y"] + origin["height"] / 2)
    finish = (
        target["x"] + target["width"] * (0.7 if source < destination else 0.3),
        target["y"] + target["height"] / 2,
    )
    grid = page.locator("#sortable").bounding_box(timeout=_remaining(deadline))
    if grid is None:
        raise _TaskError("changed_controls")
    approach = grid["x"] - 1 if source < destination else grid["x"] + grid["width"] + 1
    # The sortable inserts before or after a cell based on the cursor's approach direction.
    page.mouse.move(*start)
    page.mouse.down()
    try:
        page.mouse.move(approach, start[1])
        page.mouse.move(approach, finish[1])
        page.mouse.move(*finish)
    finally:
        page.mouse.up()


def _click_pie(page, label, deadline, timeout_error):
    spreader = page.locator("#wheelnav-divWheel-spreadertitle")
    if label == "Pie menu":
        expanded = spreader.text_content(timeout=_remaining(deadline)) == "-"
        _click_visible(spreader, deadline, timeout_error)
        while not spreader.evaluate(
            """(spreader, expanded) => {
                if ((spreader.textContent === '-') === expanded) return false;
                const titles = spreader.ownerSVGElement.querySelectorAll('text[id*="-title-"]');
                return Array.from(titles).every(item => {
                    const transforms = item.transform.baseVal;
                    const matrix = transforms.numberOfItems && transforms.getItem(0).matrix;
                    return matrix && (expanded ? matrix.a < .06 : matrix.a > .98);
                });
            }""",
            expanded,
            timeout=_remaining(deadline),
        ):
            page.wait_for_timeout(min(15, _remaining(deadline)))
    else:
        title = page.locator("#divWheel text[id^='wheelnav-divWheel-title-']").filter(
            has_text=re.compile(f"^{re.escape(label)}$")
        )
        identity = title.get_attribute("id", timeout=_remaining(deadline))
        if identity is None or re.fullmatch(r"wheelnav-divWheel-title-[0-7]", identity) is None:
            raise _TaskError("changed_controls")
        sector = page.locator(f"#{identity.replace('-title-', '-slice-')}")
        point = sector.evaluate(
            """sector => {
                const bounds = sector.getBoundingClientRect();
                const left = Math.max(0, bounds.left), right = Math.min(innerWidth, bounds.right);
                const top = Math.max(0, bounds.top), bottom = Math.min(innerHeight, bounds.bottom);
                const fractions = [.5, .35, .65, .2, .8, .05, .95];
                for (const x of fractions) for (const y of fractions) {
                    const px = Math.round(left + (right - left) * x);
                    const py = Math.round(top + (bottom - top) * y);
                    if (document.elementFromPoint(px, py) === sector) return [px, py];
                }
                return null;
            }""",
            timeout=_remaining(deadline),
        )
        if point is None:
            raise _TaskError("changed_controls")
        # Wheelnav handles mouseup. Hover can replace the wedge during pointer movement.
        sector.dispatch_event(
            "mouseup",
            {"button": 0, "clientX": point[0], "clientY": point[1], "bubbles": True},
            timeout=_remaining(deadline),
        )
        spreader.wait_for(state="detached", timeout=_remaining(deadline))


def _wait_for_accordion(page, deadline):
    area = page.locator("#area")
    while area.evaluate(
        "area => window.jQuery(area).find(':animated').length !== 0",
        timeout=_remaining(deadline),
    ):
        page.wait_for_timeout(min(12, _remaining(deadline)))


def _act(page, instance, spec, action, frame, deadline, timeout_error):
    _fixture_location(page, instance, spec)
    if (
        spec.context_mode
        in ("editor", "day-planner", "inbox", "agreement", "credential-form", "flight-menu")
        and _action_positions(frame, action, spec) is None
    ):
        raise _TaskError("invalid_target")
    timeout = _remaining(deadline)
    if action.kind == "fill":
        page.locator(spec.field).fill(action.value, timeout=timeout)
        if spec.label_can_disappear and spec.labels and action.value:
            try:
                page.locator(spec.labels).first.wait_for(
                    state="visible", timeout=min(450, _remaining(deadline))
                )
            except timeout_error:
                pass
    elif action.kind == "submit":
        page.locator(spec.submit).click(timeout=timeout)
        if spec.label_mode in ("calendar", "calendar-pages"):
            page.locator("#ui-datepicker-div").wait_for(
                state="hidden", timeout=_remaining(deadline)
            )
        if spec.wait_accordion:
            _wait_for_accordion(page, deadline)
    elif action.kind in _GESTURE_ACTIONS:
        _perform_gesture(page, spec, action, deadline)
        if spec.context_mode == "agreement" and action.value == "bottom":
            page.locator("#name:enabled").wait_for(state="visible", timeout=_remaining(deadline))
    elif action.kind == "format-text":
        _apply_format(page, spec, frame, action, deadline)
    elif action.kind == "post-control":
        _click_visible(_feed_control(page, spec, frame, action, deadline), deadline, timeout_error)
    elif action.kind in ("list-mock-files", "remove-mock-file"):
        _apply_terminal_input(page, action, frame, deadline)
    elif action.kind == "buy-below":
        _buy_below(page, action, deadline)
    elif action.kind == "flight-query":
        if tuple(_read_labels(page, spec, deadline)) != frame.labels:
            raise _TaskError("changed_controls")
        _apply_flight_query(page, action, deadline, timeout_error)
    else:
        if tuple(_read_labels(page, spec, deadline)) != frame.labels:
            raise _TaskError("changed_controls")
        positions = _action_positions(frame, action, spec)
        if positions is None:
            raise _TaskError("invalid_target")
        checks = action.kind in ("check", "uncheck")
        control_labels = spec.check_labels if checks and spec.check_labels else frame.labels
        controls = page.locator(spec.checks if checks else spec.labels)
        if spec.label_mode == "pie":
            _click_pie(page, action.value, deadline, timeout_error)
            return
        if controls.count() != len(control_labels):
            raise _TaskError("changed_controls")
        if action.kind == "select-many":
            page.locator(spec.multi_select).select_option(index=list(positions), timeout=timeout)
            return
        if action.kind == "reorder":
            reorder = _reorder_grid if spec.label_mode == "grid-list" else _reorder
            reorder(page, controls, positions, deadline)
            return
        position = positions[0]
        if action.kind == "place":
            _place_shape(page, spec, action, position, deadline)
            return
        target = (
            _read_tiles(page, controls, deadline)[position][1]
            if spec.label_mode == "tiles"
            else controls.nth(
                control_labels.index(action.value) if checks and spec.check_labels else position
            )
        )
        if action.kind == "focus":
            target.focus(timeout=_remaining(deadline))
        elif action.kind == "hover":
            target.hover(timeout=_remaining(deadline))
            submenu = target.locator("xpath=following-sibling::ul[1]")
            if submenu.count():
                submenu.wait_for(state="visible", timeout=_remaining(deadline))
        elif action.kind == "highlight":
            target.select_text(timeout=_remaining(deadline))
        elif action.kind == "fill-field":
            inputs = page.locator(spec.fields)
            field_labels = spec.field_labels or frame.labels
            if inputs.count() != len(field_labels):
                raise _TaskError("changed_controls")
            inputs.nth(field_labels.index(action.value)).fill(
                action.field_text, timeout=_remaining(deadline)
            )
        elif action.kind == "adjust":
            distance = action.number - int(frame.context[position])
            key = "ArrowRight" if distance > 0 else "ArrowLeft"
            for _ in range(abs(distance)):
                target.press(key, timeout=_remaining(deadline))
        elif action.kind == "click":
            if spec.label_mode == "flight-menu" and action.value.startswith("Suggestion "):
                _choose_flight_suggestion(page, target, deadline)
            else:
                _click_visible(target, deadline, timeout_error)
            if spec.label_mode == "flight-menu":
                _wait_flight_click(page, action.value, deadline)
            calendar = spec.label_mode in ("calendar", "calendar-pages")
            if calendar and action.value == "Date picker":
                page.locator(spec.labels).nth(1).wait_for(
                    state="visible", timeout=_remaining(deadline)
                )
            elif calendar and action.value.startswith("Day "):
                page.locator("#ui-datepicker-div").wait_for(
                    state="hidden", timeout=_remaining(deadline)
                )
            if spec.wait_accordion and action.value.startswith("Section #"):
                _wait_for_accordion(page, deadline)
        elif action.kind == "select":
            page.locator(spec.field).select_option(index=position, timeout=_remaining(deadline))
        else:
            operation = target.check if action.kind == "check" else target.uncheck
            operation(timeout=_remaining(deadline))


def _first_matching_rule(rules, frame, step):
    return next(
        ((index, rule) for index, rule in enumerate(rules) if rule.matches(frame, step)), None
    )


def _choose_action(case, goal, frame, steps, initial=None):
    if case.rules is not None:
        selected = _first_matching_rule(case.rules, frame, len(steps))
        return selected[1].action if selected is not None else None
    if case.actions is not None:
        return case.actions[len(steps)] if len(steps) < len(case.actions) else None
    mode = TASKS[case.task].context_mode
    if mode == "credential-form":
        action = _credential_reference(case.task, goal, frame)
        return _case_action(action, case.task) if action is not None else None
    reference = {
        "flight-menu": _flight_reference,
        "food-menu": _food_reference,
        "market-quote": _market_reference,
        "mock-terminal": _terminal_reference,
    }.get(mode)
    if reference is not None:
        action = reference(goal, frame)
        return _case_action(action, case.task) if action is not None else None
    if mode == "transformed-text":
        text = frame.context[0]
        return MiniWoBAction("submit") if text == frame.value else MiniWoBAction("fill", text)
    if case.task.startswith("email-inbox"):
        action = _inbox_reference(case.task, goal, frame, initial or frame)
        return _case_action(action, case.task) if action is not None else None
    if case.task.startswith("social-media"):
        action = _feed_reference(case.task, goal, frame)
        return _case_action(action, case.task) if action is not None else None
    if case.task in ("phone-book", "sign-agreement"):
        reference = _directory_reference if case.task == "phone-book" else _agreement_reference
        action = reference(goal, frame)
        return _case_action(action, case.task) if action is not None else None
    if case.task == "buy-ticket":
        action = _ticket_reference(goal, frame)
        return _case_action(action, case.task) if action is not None else None
    if case.task == "text-editor":
        return _case_action(_editor_reference(goal, frame), case.task)
    if case.task in POINTER_REFERENCES:
        action = POINTER_REFERENCES[case.task](case.task, goal, frame, steps)
        return _case_action(action, case.task) if action is not None else None
    observed = (
        SPATIAL_REFERENCES.get(case.task)
        or SELECTION_REFERENCES.get(case.task)
        or FORM_REFERENCES.get(case.task)
    )
    if observed:
        action = observed(case.task, goal, frame)
        return _case_action(action, case.task) if action is not None else None
    if case.task in EXPLORATION_REFERENCES:
        action = EXPLORATION_REFERENCES[case.task](case.task, goal, frame, initial or frame)
        return _case_action(action, case.task) if action is not None else None
    if case.task in WIDGET_REFERENCES:
        action = WIDGET_REFERENCES[case.task](case.task, goal, frame, steps)
        return _case_action(action, case.task) if action is not None else None
    if TASKS[case.task].navigation_labels or case.task == "click-tab-2-hard":
        return _navigation_action(case.task, goal, frame, steps)
    if case.task in (
        "choose-list",
        "enter-text-2",
        "enter-text-dynamic",
        "enter-date",
        "enter-time",
        "find-word",
        "read-table",
        "scroll-text",
        "simple-algebra",
        "simple-arithmetic",
    ):
        return _form_action(case.task, goal, frame)
    if case.task in ("drag-items", "drag-sort-numbers"):
        return _sortable_action(case.task, goal, frame)
    if case.task in ("use-slider", "use-slider-2"):
        return _slider_action(case.task, goal, frame)
    if case.task in (
        "click-dialog",
        "click-scroll-list",
        "focus-text",
        "focus-text-2",
        "use-spinner",
    ):
        return _native_action(case.task, goal, frame)
    if case.task in ("click-shape", "count-shape", "identify-shape"):
        return _shape_action(case.task, goal, frame)
    if case.task in (
        "click-collapsible",
        "click-collapsible-nodelay",
        "click-tab",
        "grid-coordinate",
        "navigate-tree",
        "odd-or-even",
        "read-table-2",
    ):
        return _observed_task_action(case.task, goal, frame)
    actions = _reference_actions(case.task, goal, frame)
    return actions[len(steps)] if len(steps) < len(actions) else None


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
        seed=case.seed,
        base_url=f"{_ORIGIN}/miniwob/",
        episode_max_time=case.timeout_ms,
        remove_human_display=not spec.keep_prompt,
    )
    initial = goal = None
    steps = []
    deadline = monotonic() + case.timeout_ms / 1000
    try:
        page.set_default_timeout(_remaining(deadline))
        page.set_default_navigation_timeout(_remaining(deadline))
        goal_text, _ = instance.setup(page)
        goal = _text(goal_text, "MiniWoB goal")
        frame = starting = _frame(page, instance, spec, deadline)
        initial = frame.to_dict()
        for _ in range(case.max_actions):
            if frame.terminated:
                break
            action = _choose_action(case, goal, frame, steps, starting)
            if action is None:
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
        raise ValueError("Install WebAgentBench's miniwob extra in a dedicated environment") from error
    if any(runtime[package] != expected for package, expected in _FIXED_DEPENDENCIES.items()):
        raise ValueError(
            "MiniWoB requires the pinned BrowserGym, Gymnasium and Playwright versions"
        )
    return runtime


def _validate_recorded_runtime(runtime, *, require_chromium=True):
    names = ("numpy", "chromium") if require_chromium else ("numpy",)
    _fields(runtime, {*_FIXED_DEPENDENCIES, *names}, "MiniWoB runtime")
    if any(runtime[key] != expected for key, expected in _FIXED_DEPENDENCIES.items()):
        raise ValueError("MiniWoB trace runtime does not match the pinned packages")
    for name in names:
        _label(runtime[name], f"MiniWoB {name} version")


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


def _episode_outcome(episode):
    raw = episode["raw_reward"]
    if episode["terminated"]:
        status = (
            "terminal_positive" if raw > 0 else "terminal_negative" if raw < 0 else "terminal_zero"
        )
    else:
        status = "truncated"
    reset = episode["initial"]
    return {
        "case_id": episode["id"],
        "reset_id": (
            fingerprint({"goal": episode["goal"], "initial": reset}) if reset is not None else None
        ),
        "completed_actions": len(episode["steps"]),
        "raw_reward": raw,
        "status": status,
        "reason": episode["reason"],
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


@contextmanager
def _open_miniwob(fixtures, runtime):
    from browsergym.miniwob import all as upstream
    from playwright.sync_api import Error, TimeoutError, sync_playwright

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

        def execute(case):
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
                episode = _execute_case(page, case, task_class, Error, TimeoutError)
            finally:
                context.close()
            if not browser.is_connected():
                raise ValueError("Chromium disconnected during the MiniWoB run")
            return episode

        try:
            yield {**runtime, "chromium": browser.version}, execute
        except Error as error:
            raise ValueError("Chromium stopped during the MiniWoB run") from error
        finally:
            browser.close()


def run_miniwob(suite: MiniWoBSuite, assets: Path):
    """Run official seeded MiniWoB cases and capture the task validator's results.

    Args:
        suite: Validated cases and policies.
        assets: Path to the pinned MiniWoB HTML root.

    Returns:
        A content-addressed trace and overall and per-task metrics.

    Raises:
        ValueError: A suite, fixture, dependency, or browser runtime is invalid.
    """
    if not isinstance(suite, MiniWoBSuite):
        raise ValueError("MiniWoB execution requires a MiniWoBSuite")
    runtime = _runtime_versions()
    fixtures = _load_fixtures(suite, assets)
    with _open_miniwob(fixtures, runtime) as (actual_runtime, execute):
        episodes = [execute(case) for case in suite.cases]
    return _report(suite, actual_runtime, episodes)


def _reveals_controls(task, spec, frame, action, observed):
    if spec.label_mode == "credential-form" and action.kind in ("focus", "click"):
        return True
    if spec.label_mode == "flight-menu" and action.kind in ("click", "flight-query"):
        return True
    if task in ("use-autocomplete", "use-autocomplete-nodelay") and action.kind in (
        "fill",
        "click",
    ):
        return True
    if task in ("click-menu", "click-menu-2") and action.kind in ("hover", "click"):
        return True
    if action.kind != "click":
        return False
    if task in (
        "choose-date",
        "choose-date-easy",
        "choose-date-medium",
        "choose-date-nodelay",
        "ascending-numbers",
    ):
        return True
    if task == "navigate-tree":
        if action.value.startswith("Open "):
            return True
        matching_expander = f"Open {action.value.removeprefix('Choose ')}"
        return matching_expander in frame.labels or matching_expander in observed.labels
    if spec.label_mode in ("dropdown", "pie", "search-results", "inbox", "directory"):
        return True
    return action.value in spec.navigation_labels or (
        task == "click-tab-2-hard" and action.value.isdecimal()
    )


def _verify_widget_transition(task, spec, frame, action, observed):
    mode = spec.context_mode
    if action.kind == "mark":
        anchors = _ANGLE_ANCHORS.get(task, 1 if task == "circle-center" else 2)
        if (
            len(observed.context) != anchors + 1
            or observed.context[:anchors] != frame.context[:anchors]
            or _numbers(observed.context[-1], 2) != action.point
        ):
            raise ValueError("MiniWoB replay does not record the requested plot mark")
        return True
    if action.kind == "scroll-edge":
        current, maximum = _numbers(observed.context[0], 2)
        target = 0 if action.value == "top" else maximum
        if abs(current - target) > 1 or maximum != _numbers(frame.context[0], 2)[1]:
            raise ValueError("MiniWoB replay does not reach the requested scroll edge")
        return True
    if action.kind == "resize":
        position = 2 if action.axis == "width" else 3
        distance = (
            _numbers(observed.context[0], 4)[position] - _numbers(frame.context[0], 4)[position]
        )
        if distance == 0 or (distance > 0) != (action.value == "larger"):
            raise ValueError("MiniWoB replay does not move the requested resize axis")
        return True
    if action.kind == "drag":
        if mode == "bounds":
            small, large = (_numbers(box, 4) for box in observed.context)
            inside = (
                0 < small[0] - large[0] < large[2] - small[2]
                and 0 < small[1] - large[1] < large[3] - small[3]
            )
            if observed.context[1] != frame.context[1] or not inside:
                raise ValueError("MiniWoB replay does not contain the dragged box")
        else:
            index = 0 if action.value in ("left", "right") else 1
            delta = _numbers(observed.context[0], 2)[index] - _numbers(frame.context[0], 2)[index]
            if delta == 0 or (delta > 0) != (action.value in ("right", "down")):
                raise ValueError("MiniWoB replay does not record the requested drag direction")
        return True
    if mode == "cards" and action.kind == "click":
        if len(observed.context) != 1 or not observed.context[0].startswith(f"{action.value}:"):
            raise ValueError("MiniWoB replay does not show the clicked card")
        return True
    if task == "guess-number" and action.kind == "submit":
        return True
    if task == "ascending-numbers" and action.kind == "click":
        if observed.terminated:
            expected = frame.labels
        else:
            if observed.context:
                raise ValueError("MiniWoB still exposes numbers after hiding the tiles")
            expected = tuple(label for label in frame.labels if label != action.value)
        if observed.labels != expected:
            raise ValueError("MiniWoB trace does not account for the selected tile")
        return not observed.terminated
    if mode == "selection":
        if observed.context[:-1] != frame.context[:-1]:
            raise ValueError("MiniWoB trace altered paragraph text during selection")
        if action.kind == "highlight":
            selected = "".join(observed.context[-1].split())
            expected = "".join(frame.context[frame.labels.index(action.value)].split())
            if selected != expected:
                raise ValueError("MiniWoB trace does not record the requested text selection")
        elif observed.context[-1] not in (frame.context[-1], ""):
            raise ValueError("MiniWoB trace unexpectedly changed selected text")
        return True
    if mode == "menu-icons":
        if observed.context[0] != frame.context[0]:
            raise ValueError("MiniWoB menu changed its prompt icon")
        return action.kind in ("click", "hover")
    if spec.label_mode == "calendar-pages" and action.kind == "click":
        if action.value in ("Previous month", "Next month"):
            previous = datetime.strptime(" ".join(frame.context[0].split()), "%B %Y")
            current = datetime.strptime(" ".join(observed.context[0].split()), "%B %Y")
            change = (current.year - previous.year) * 12 + current.month - previous.month
            if change != (-1 if action.value == "Previous month" else 1):
                raise ValueError("MiniWoB trace calendar did not move by the requested month")
        return True
    return False


def _verify_transition(task, spec, frame, action, observed, positions):
    if action.kind == "reorder":
        if observed.labels != _moved_labels(frame.labels, *positions):
            raise ValueError("MiniWoB trace did not record the requested list movement")
    elif observed.labels != frame.labels and not _reveals_controls(
        task, spec, frame, action, observed
    ):
        if not (
            spec.label_can_disappear
            and action.kind == "click"
            and not observed.labels
            and observed.terminated
        ):
            raise ValueError("MiniWoB trace controls changed during a completed action")
    dynamic_widget = (
        _verify_spatial_transition(spec.context_mode, frame, action, observed)
        or _verify_pointer_transition(spec.context_mode, frame, action, observed)
        or _verify_form_transition(spec.context_mode, frame, action, observed)
        or _verify_directory_transition(spec.context_mode, frame, action, observed)
        or (
            spec.context_mode == "credential-form"
            and _verify_credential_transition(frame, action, observed)
        )
        or (
            spec.context_mode == "flight-menu"
            and _verify_flight_transition(frame, action, observed)
        )
        or (spec.context_mode == "food-menu" and _verify_food_transition(frame, action, observed))
        or (spec.context_mode == "market-quote" and _verify_market_transition(frame, observed))
        or (
            spec.context_mode == "mock-terminal"
            and _verify_terminal_transition(frame, action, observed)
        )
        or (spec.context_mode == "inbox" and _verify_inbox_transition(frame, action, observed))
        or (
            spec.context_mode == "ticket-list"
            and _verify_ticket_transition(frame, action, observed)
        )
        or (
            spec.context_mode in ("feed-menu", "feed-selection")
            and _verify_feed_transition(spec.context_mode, frame, action, observed)
        )
        or (spec.context_mode == "editor" and _verify_editor_transition(frame, action, observed))
        or _verify_selection_transition(
            spec.label_mode, spec.context_mode, frame, action, observed, positions
        )
        or _verify_widget_transition(task, spec, frame, action, observed)
    )
    if action.kind == "adjust":
        position = positions[0]
        lo, hi = sorted((int(frame.context[position]), action.number))
        if (
            observed.context[:position] != frame.context[:position]
            or observed.context[position + 1 :] != frame.context[position + 1 :]
            or not lo <= int(observed.context[position]) <= hi
        ):
            raise ValueError("MiniWoB trace did not record the requested slider movement")
    elif spec.context_mode == "expanded":
        if action.kind == "click" and observed.context == frame.context:
            raise ValueError("MiniWoB trace did not record the requested disclosure")
        if action.kind == "submit" and observed.context != ("false",):
            raise ValueError("MiniWoB trace did not close the submitted disclosure")
    elif observed.context != frame.context and not dynamic_widget:
        raise ValueError("MiniWoB trace visible context changed during a completed action")
    if action.kind in ("fill", "select") and observed.value != action.value:
        raise ValueError("MiniWoB trace did not record the requested field value")
    if (
        spec.scene_assets == "color-picker"
        and action.kind == "submit"
        and observed.value != frame.value
    ):
        raise ValueError("MiniWoB trace changed color while submitting the selected value")
    if (
        task in ("use-autocomplete", "use-autocomplete-nodelay")
        and action.kind == "click"
        and observed.value != action.value
    ):
        raise ValueError("MiniWoB trace did not record the selected autocomplete option")
    if (
        spec.label_mode in ("calendar", "calendar-pages")
        and action.kind == "click"
        and action.value.startswith("Day ")
    ):
        selected = datetime.strptime(observed.value, "%m/%d/%Y")
        if selected.day != int(action.value.removeprefix("Day ")):
            raise ValueError("MiniWoB trace did not record the selected date")
        if spec.label_mode == "calendar-pages":
            displayed = datetime.strptime(" ".join(frame.context[0].split()), "%B %Y")
            if (selected.year, selected.month) != (displayed.year, displayed.month):
                raise ValueError("MiniWoB trace selected a date outside the observed calendar page")
    if action.kind == "fill-field":
        expected = list(frame.fields)
        expected[positions[0]] = action.field_text
        if observed.fields != tuple(expected):
            raise ValueError("MiniWoB trace did not record the requested labeled field")
    elif observed.fields != frame.fields and spec.context_mode != "credential-form":
        raise ValueError("MiniWoB labeled fields changed without a typed fill")
    if action.kind in ("check", "uncheck") and observed.checked[positions[0]] != (
        action.kind == "check"
    ):
        raise ValueError("MiniWoB trace did not record the requested check state")
    if action.kind == "select-many" and observed.checked != tuple(
        index in positions for index in range(len(frame.labels))
    ):
        raise ValueError("MiniWoB trace did not record the requested selected options")
    if task == "use-spinner" and action.kind == "click":
        increment = 1 if action.value == "Increase" else -1
        if int(observed.value) != int(frame.value) + increment:
            raise ValueError("MiniWoB trace did not record the requested spinner step")
    if spec.selected_buttons:
        expected = list(frame.checked)
        if action.kind == "click":
            position = positions[0]
            if task == "odd-or-even":
                expected[position] = True
                expected[position ^ 1] = False
            else:
                expected[position] = not expected[position]
        if observed.checked != tuple(expected):
            raise ValueError("MiniWoB trace did not record the requested row selection")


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
    frame = starting = _Frame.from_dict(initial, spec) if initial is not None else None
    if frame is not None and goal is None:
        raise ValueError("MiniWoB initial observation lacks its task goal")
    for index, step in enumerate(steps):
        _fields(step, {"action", "after"}, "MiniWoB completed step")
        action = MiniWoBAction.from_dict(step["action"])
        if (
            frame is None
            or frame.terminated
            or action != _choose_action(case, goal, frame, steps[:index], starting)
        ):
            raise ValueError("MiniWoB trace action differs from the policy")
        positions = _action_positions(frame, action, spec)
        if positions is None:
            raise ValueError("MiniWoB trace acted on an absent or ambiguous control")
        observed = _Frame.from_dict(step["after"], spec)
        _verify_transition(case.task, spec, frame, action, observed, positions)
        frame = observed
    can_act = frame is not None and not frame.terminated and len(steps) < case.max_actions
    if reason == "terminated":
        valid = frame is not None and frame.terminated
    elif reason == "step_limit":
        valid = frame is not None and not frame.terminated and len(steps) == case.max_actions
    elif reason == "actions_exhausted":
        valid = can_act and _choose_action(case, goal, frame, steps, starting) is None
    elif reason == "invalid_target":
        next_action = _choose_action(case, goal, frame, steps, starting) if can_act else None
        valid = next_action is not None and _action_positions(frame, next_action, spec) is None
    else:
        valid = (frame is None or not frame.terminated) and len(steps) < case.max_actions
    if not valid or json_text(_episode_summary(case, goal, initial, steps, reason)) != json_text(
        episode
    ):
        raise ValueError("MiniWoB terminal record or case identity does not follow from its trace")


def load_miniwob_trace(path: Path):
    """Read a bounded JSON trace from disk."""
    return load_json(_bounded_read(Path(path), _RUN_BYTES).decode("utf-8"))


def _suite_with_episodes(suite, episodes):
    planned = {case.identifier: case for case in suite.cases}
    if not isinstance(episodes, list) or not 1 <= len(episodes) <= len(planned):
        raise ValueError("MiniWoB fragment requires a nonempty list of planned episodes")
    included = set()
    for episode in episodes:
        identifier = episode.get("id") if isinstance(episode, dict) else None
        if not isinstance(identifier, str) or identifier not in planned:
            raise ValueError("MiniWoB fragment contains an unknown case ID")
        if identifier in included:
            raise ValueError(f"MiniWoB fragment repeats case {identifier!r}")
        included.add(identifier)
    return replace(suite, cases=tuple(case for key, case in planned.items() if key in included))


def replay_miniwob(
    suite: MiniWoBSuite,
    trace,
    *,
    assets: Path | None = None,
    rerun=False,
    case_id: str | None = None,
    allow_partial=False,
):
    """Verify a recorded MiniWoB trace and optionally reproduce it in Chromium.

    Args:
        suite: The original case manifest.
        trace: A decoded MiniWoB run record.
        assets: Pinned HTML root, required for live replay.
        rerun: Reexecute the cases in the recorded browser runtime.
        case_id: Include the selected episode and limit live execution to that case.
        allow_partial: Accept a nonempty, compatible subset of the original manifest.

    Returns:
        Run identity and verified counts, with the source run and episode for case selection.

    Raises:
        ValueError: A recorded task, reward, checksum, or rerun differs.
    """
    if type(allow_partial) is not bool:
        raise ValueError("MiniWoB partial replay selection must be boolean")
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
    _validate_recorded_runtime(runtime)
    episodes = trace["episodes"]
    scope = None
    if allow_partial:
        observed = _suite_with_episodes(suite, episodes)
        scope = {
            "planned_suite_id": suite.id,
            "planned_episodes": len(suite.cases),
            "recorded_episodes": len(observed.cases),
        }
        suite = observed
    if not isinstance(episodes, list) or len(episodes) != len(suite.cases):
        raise ValueError("MiniWoB replay requires one result per suite case")
    for case, episode in zip(suite.cases, episodes):
        _verify_episode(case, episode)
    if json_text(_report(suite, runtime, episodes)) != json_text(trace):
        raise ValueError("MiniWoB run checksum or asset identities differ")
    source_run_id = trace["run_id"]
    if case_id is not None:
        selected = next(
            (
                (case, episode)
                for case, episode in zip(suite.cases, episodes)
                if case.identifier == case_id
            ),
            None,
        )
        if selected is None:
            raise ValueError(f"MiniWoB trace has no case {case_id!r}")
        case, episode = selected
        suite = replace(suite, cases=(case,))
        episodes = [episode]
        trace = _report(suite, runtime, episodes)
    if rerun:
        if assets is None:
            raise ValueError("Live MiniWoB replay requires the pinned asset root")
        current = run_miniwob(suite, assets)
        if current["runtime"] != runtime:
            raise ValueError("MiniWoB replay requires the recorded runtime versions")
        if current["run_id"] != trace["run_id"]:
            raise ValueError("Live MiniWoB replay differs from the saved trace")
    receipt = {
        "run_id": trace["run_id"],
        "suite_id": suite.id,
        "episodes": len(episodes),
        "successes": trace["metrics"]["successes"],
        "rerun": rerun,
    }
    if case_id is not None:
        receipt.update(source_run_id=source_run_id, episode=episodes[0])
    if scope is not None:
        receipt.update(scope)
    return receipt
