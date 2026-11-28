"""Validated experiment plans and deterministic evaluation."""

import hashlib
import json
import math
import statistics
from dataclasses import dataclass
from functools import cached_property, lru_cache
from itertools import product
from pathlib import Path

SCHEMA_VERSION = 2
_AXIS_DEFAULTS = {
    "numeric": {"method": "sum", "scale": 1.0, "tolerance": 0.0},
    "label": {"method": "majority", "casefold": False},
}
_METHODS = {"numeric": {"sum", "mean", "median"}, "label": {"first", "majority"}}


def json_text(value) -> str:
    return _ENCODER.encode(value)


def fingerprint(value) -> str:
    return hashlib.sha256(json_text(value).encode("ascii")).hexdigest()


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        seen = set()
        for key, _ in pairs:
            if key in seen:
                raise ValueError(f"Duplicate JSON key {key!r}")
            seen.add(key)
    return result


def _invalid_constant(value):
    raise ValueError(f"JSON does not permit {value}")


_ENCODER = json.JSONEncoder(
    ensure_ascii=True,
    sort_keys=True,
    separators=(",", ":"),
    allow_nan=False,
)
_DECODER = json.JSONDecoder(
    object_pairs_hook=_object,
    parse_constant=_invalid_constant,
)


def load_json(text: str):
    if type(text) is str:
        return _DECODER.decode(text)
    return json.loads(
        text, object_pairs_hook=_object, parse_constant=_invalid_constant
    )


def _fields(value, expected, context):
    if not isinstance(value, dict) or value.keys() != expected:
        raise ValueError(f"{context} must contain exactly {', '.join(sorted(expected))}")


def _label(value, context):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} must be a nonempty string")
    return value


def _number(value, context):
    if type(value) not in (int, float):
        raise ValueError(f"{context} must be a finite number")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError(f"{context} must be a finite number") from error
    if not math.isfinite(number):
        raise ValueError(f"{context} must be a finite number")
    return number if number else 0.0


def _option(evaluator, name, value):
    if name == "method":
        if not isinstance(value, str) or value not in _METHODS[evaluator]:
            raise ValueError(
                f"{evaluator} method must be one of {', '.join(sorted(_METHODS[evaluator]))}"
            )
        return value
    if name == "casefold":
        if type(value) is not bool:
            raise ValueError("casefold must be a boolean")
        return value
    result = _number(value, name)
    if name == "tolerance" and result < 0:
        raise ValueError("tolerance cannot be negative")
    return result


@dataclass(frozen=True, slots=True)
class Sample:
    id: str
    values: tuple
    expected: float | str

    def to_dict(self):
        return {"id": self.id, "values": list(self.values), "expected": self.expected}


@dataclass(frozen=True, slots=True)
class Trial:
    position: int
    id: str
    configuration: dict
    sample: Sample

    def to_dict(self):
        return {
            "position": self.position,
            "id": self.id,
            "configuration": self.configuration,
            "sample_id": self.sample.id,
        }


@lru_cache(maxsize=4096)
def _configuration_json(items):
    return json_text(dict(items))


@lru_cache(maxsize=65536)
def _sample_json(sample):
    return json_text(sample.to_dict())


def configuration_text(configuration):
    try:
        return _configuration_json(tuple(configuration.items()))
    except TypeError:
        return json_text(configuration)


@dataclass(frozen=True)
class Plan:
    name: str
    evaluator: str
    matrix: tuple
    samples: tuple[Sample, ...]

    @classmethod
    def load(cls, path: Path):
        return cls.from_dict(load_json(path.read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, data):
        _fields(data, {"schema_version", "name", "evaluator", "matrix", "samples"}, "Plan")
        if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
            raise ValueError(f"Plan schema_version must be {SCHEMA_VERSION}")
        name = _label(data["name"], "Plan name")
        evaluator = _label(data["evaluator"], "Evaluator")
        if evaluator not in _AXIS_DEFAULTS:
            raise ValueError("Evaluator must be numeric or label")

        matrix = data["matrix"]
        if not isinstance(matrix, dict) or not matrix.keys() <= _AXIS_DEFAULTS[evaluator].keys():
            raise ValueError(f"Unknown {evaluator} matrix axis")
        axes = []
        for field, default in sorted(_AXIS_DEFAULTS[evaluator].items()):
            options = matrix.get(field, [default])
            if not isinstance(options, list) or not options:
                raise ValueError(f"Matrix axis {field} must be a nonempty list")
            values = tuple(_option(evaluator, field, value) for value in options)
            if len(set(values)) != len(values):
                raise ValueError(f"Matrix axis {field} contains duplicate values")
            axes.append((field, values))

        if not isinstance(data["samples"], list) or not data["samples"]:
            raise ValueError("Samples must be a nonempty list")
        samples = []
        names = set()
        parse_value = _number if evaluator == "numeric" else _label
        for item in data["samples"]:
            _fields(item, {"id", "values", "expected"}, "Sample")
            sample_id = _label(item["id"], "Sample ID")
            if sample_id in names:
                raise ValueError(f"Duplicate sample ID {sample_id!r}")
            names.add(sample_id)
            if not isinstance(item["values"], list) or not item["values"]:
                raise ValueError(f"Values for sample {sample_id!r} must be a nonempty list")
            values = tuple(
                parse_value(value, f"Value for {sample_id!r}") for value in item["values"]
            )
            expected = parse_value(item["expected"], f"Expected value for {sample_id!r}")
            samples.append(Sample(sample_id, values, expected))
        return cls(name, evaluator, tuple(axes), tuple(samples))

    def to_dict(self):
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "evaluator": self.evaluator,
            "matrix": {name: list(values) for name, values in self.matrix},
            "samples": [sample.to_dict() for sample in self.samples],
        }

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    @cached_property
    def _evaluator_json(self):
        return json_text(self.evaluator)

    @cached_property
    def size(self):
        return math.prod(len(values) for _, values in self.matrix) * len(self.samples)

    def _trial_records(self):
        names, axes = zip(*self.matrix)
        position = 0
        evaluator_prefix = ',"evaluator":' + self._evaluator_json + ',"sample":'
        payload_suffix = ',"schema_version":' + str(SCHEMA_VERSION) + "}"
        for values in product(*axes):
            configuration = dict(zip(names, values))
            configuration_json = configuration_text(configuration)
            payload_prefix = '{"configuration":' + configuration_json + evaluator_prefix
            for sample in self.samples:
                payload = payload_prefix + _sample_json(sample) + payload_suffix
                trial_id = hashlib.sha256(payload.encode("ascii")).hexdigest()
                yield position, trial_id, configuration_json, configuration, sample
                position += 1

    def trials(self):
        for position, trial_id, _, configuration, sample in self._trial_records():
            yield Trial(position, trial_id, configuration.copy(), sample)

    def _make_trial(self, position, configuration, configuration_json, sample):
        payload = (
            '{"configuration":'
            + configuration_json
            + ',"evaluator":'
            + self._evaluator_json
            + ',"sample":'
            + _sample_json(sample)
            + ',"schema_version":'
            + str(SCHEMA_VERSION)
            + "}"
        )
        trial_id = hashlib.sha256(payload.encode("ascii")).hexdigest()
        return Trial(position, trial_id, configuration.copy(), sample)

    def make_trial(self, position, configuration, sample):
        return self._make_trial(
            position, configuration, configuration_text(configuration), sample
        )

    def trial_at(self, position):
        if not 0 <= position < self.size:
            raise ValueError(f"Trial position {position} is outside the plan")
        grid, sample = divmod(position, len(self.samples))
        cached = self.__dict__.get("_trial_configuration")
        if cached is not None and cached[0] == grid:
            configuration, configuration_json = cached[1], cached[2]
        else:
            remaining = grid
            configuration = {}
            for name, values in reversed(self.matrix):
                remaining, index = divmod(remaining, len(values))
                configuration[name] = values[index]
            configuration_json = configuration_text(configuration)
            self.__dict__["_trial_configuration"] = (
                grid,
                configuration,
                configuration_json,
            )
        return self._make_trial(
            position, configuration, configuration_json, self.samples[sample]
        )

    def select_configuration(self, selector=None):
        """Resolve a partial selector to exactly one configuration and its trial positions."""
        if selector is None:
            selector = {}
        if not isinstance(selector, dict):
            raise ValueError("A configuration selector must be a JSON object")
        unknown = selector.keys() - dict(self.matrix).keys()
        if unknown:
            raise ValueError(f"Unknown configuration axes: {', '.join(sorted(map(str, unknown)))}")

        configuration = {}
        group = 0
        for name, options in self.matrix:
            if name in selector:
                value = _option(self.evaluator, name, selector[name])
                if value not in options:
                    raise ValueError(f"Configuration axis {name} does not contain {value!r}")
            elif len(options) == 1:
                value = options[0]
            else:
                raise ValueError(
                    f"Configuration axis {name} is ambiguous; specify one of {options!r}"
                )
            configuration[name] = value
            group = group * len(options) + options.index(value)

        start = group * len(self.samples)
        return configuration, range(start, start + len(self.samples))


def evaluate(evaluator: str, trial: Trial) -> tuple[float | str, bool]:
    """Evaluate only built-in pure functions defined by the schema."""
    options = trial.configuration
    sample = trial.sample
    if evaluator == "numeric":
        methods = {"sum": math.fsum, "mean": statistics.fmean, "median": statistics.median}
        observed = methods[options["method"]](sample.values) * options["scale"]
        if not math.isfinite(observed):
            raise ArithmeticError("The numeric result exceeds the finite output range")
        return observed, math.isclose(
            observed,
            sample.expected,
            rel_tol=0.0,
            abs_tol=options["tolerance"],
        )

    labels, expected = sample.values, sample.expected
    if options["casefold"]:
        labels = tuple(label.casefold() for label in labels)
        expected = expected.casefold()
    observed = labels[0] if options["method"] == "first" else statistics.mode(labels)
    return observed, observed == expected
