"""Fit small, auditable BrowserGym rules from successful reviewed corrections."""

from dataclasses import dataclass, field
from pathlib import Path

from .benchmark import _answer
from .browser_episode import _list, _name
from .browsergym import _write_archive
from .browsergym_feedback import (
    _OPEN_ENDS,
    BrowserGymFeedbackRun,
    _preceding,
    _verify_result,
)
from .browsergym_policy import BrowserGymPolicy
from .browsergym_suite import _bounded_int, _read_json
from .model import _fields, _label, fingerprint, json_text, load_json

_FIT_FORMAT = "agentlab.browsergym-policy-fit.v1"
_VERSION = 1
_MAX_TRAINING_RUNS = 8
_MAX_LABELS = 32
_MAX_RULES = 8
_MAX_FIT_BYTES = 1 << 20


def _task(plan, task_id):
    task = next((item for item in plan.tasks if item.case_id == task_id), None)
    if task is None:
        raise ValueError("BrowserGym policy fit names a task outside the fixture plan")
    return task


def _task_contract(task):
    data = task.to_dict()
    return {
        name: data[name]
        for name in ("id", "observations", "result", "success", "failure", "max_steps")
    }


def _action_contract(case):
    return case.to_dict()["actions"]


def _reset_id(observation):
    return fingerprint(
        {name: observation[name] for name in ("values", "status", "answer", "accessibility")}
    )


def _points(row, case):
    count = len(row["steps"])
    for index, step in enumerate(row["steps"]):
        yield index, _preceding(row, index), step["action"]
    if row["end"] in _OPEN_ENDS and count < case.max_steps:
        current = _preceding(row, count)
        if current["status"] == "in_progress":
            yield count, current, None


@dataclass(frozen=True)
class BrowserGymPolicyFitSpec:
    """Declared state features, applicability guards, and fallback policy for fitting."""

    task_id: str
    features: tuple[str, ...]
    min_seed_support: int
    _guard: BrowserGymPolicy
    base_policy: BrowserGymPolicy

    @classmethod
    def load(cls, path: Path):
        """Load a bounded fit specification from JSON."""
        return cls.from_dict(_read_json(Path(path), _MAX_FIT_BYTES))

    @classmethod
    def from_dict(cls, data):
        """Validate an explicitly scoped, typed fit specification."""
        _fields(
            data,
            {"schema_version", "task_id", "features", "min_seed_support", "guards", "base_policy"},
            "BrowserGym fit specification",
        )
        if type(data["schema_version"]) is not int or data["schema_version"] != _VERSION:
            raise ValueError("Unsupported BrowserGym fit specification version")
        task_id = _label(data["task_id"], "BrowserGym fit task ID")
        if len(task_id) > 256:
            raise ValueError("BrowserGym fit task ID exceeds its length limit")
        features = tuple(
            _name(name, "BrowserGym fit feature")
            for name in _list(data["features"], 1, 5, "BrowserGym fit features")
        )
        if len(set(features)) != len(features):
            raise ValueError("BrowserGym fit features must be unique")
        guard = _list(data["guards"], 1, 7, "BrowserGym fit guards")
        policy = BrowserGymPolicy.from_dict(
            {
                "schema_version": _VERSION,
                "rules": [{"when": guard, "action": "in-scope"}],
            }
        )
        return cls(
            task_id,
            tuple(sorted(features)),
            _bounded_int(data["min_seed_support"], 2, 8, "BrowserGym fit distinct seed support"),
            policy,
            BrowserGymPolicy.from_dict(data["base_policy"]),
        )

    def to_dict(self):
        return {
            "schema_version": _VERSION,
            "task_id": self.task_id,
            "features": list(self.features),
            "min_seed_support": self.min_seed_support,
            "guards": self._guard.rules[0].to_dict()["when"],
            "base_policy": self.base_policy.to_dict(),
        }


def _anchors(spec, observation, *, required=False):
    values = tuple(observation["values"][name] for name in spec.features)
    if any(value is None for value in values):
        if required:
            raise ValueError("Reviewed BrowserGym state lacks a declared fit feature")
        return None
    return tuple(_answer(value, "BrowserGym fit feature value") for value in values)


def _runtime_success(final, expected):
    observation = final["observation"]
    return (
        final["reward"] == 1.0
        and observation["status"] == "success"
        and expected.score(observation["answer"]) == "passed"
    )


def _validated_inputs(spec, runs):
    if not isinstance(runs, (tuple, list)) or not 1 <= len(runs) <= _MAX_TRAINING_RUNS:
        raise ValueError("BrowserGym fit requires 1 to 8 verified feedback runs")
    spec = BrowserGymPolicyFitSpec.from_dict(spec.to_dict())
    verified = tuple(
        sorted((_verify_result(run.source, run) for run in runs), key=lambda run: run.id)
    )
    if len({run.id for run in verified}) != len(verified):
        raise ValueError("BrowserGym fit training receipts must be unique")
    if sum(len(run.feedback.labels) for run in verified) > _MAX_LABELS:
        raise ValueError("BrowserGym fit exceeds its training label budget")
    return spec, verified


def _learn(spec, verified):
    first = verified[0].source
    task = _task(first.plan, spec.task_id)
    if not set(spec.features) <= {item.name for item in task.observations}:
        raise ValueError("BrowserGym fit feature is outside the declared task observations")
    scope = spec._guard.bind(task)
    baseline = spec.base_policy.bind(task)
    expected = next(case for case in first.dataset.cases if case.id == task.case_id)
    grouped, covered, inspect = {}, set(), []
    seeds, resets = set(), set()
    actions = None

    for run in verified:
        source = run.source
        if source.dataset.id != first.dataset.id or source.plan.id != first.plan.id:
            raise ValueError(
                "BrowserGym fit training must share one exact dataset and fixture plan"
            )
        rows = {row["id"]: row for row in source.to_dict()["cases"]}
        cases = {case.case_id: case for case in source.suite.cases}
        corrections = {entry["label_id"]: entry for entry in run.to_dict()["corrections"]}
        corrected = {row["id"]: row for row in run.corrected.to_dict()["cases"]}
        for case in cases.values():
            if case.task_id != spec.task_id:
                continue
            contract = _action_contract(case)
            if actions is None:
                actions = contract
                spec.base_policy.require_actions({name for name, _ in case.actions})
            if json_text(actions) != json_text(contract):
                raise ValueError(
                    "BrowserGym fit training must use an identical declared action table"
                )
            row = rows[case.case_id]
            seeds.add(case.seed)
            resets.add(_reset_id(row["reset"]))
            inspect.append((source.id, case, row))
        for label in run.feedback.labels:
            case = cases[label.case_id]
            if case.task_id != spec.task_id:
                raise ValueError("BrowserGym fit label is outside the declared training task")
            correction = corrections[label.id]
            if not _runtime_success(
                corrected[correction["corrected_case_id"]]["steps"][-1], expected
            ):
                raise ValueError(
                    "BrowserGym fit requires corrections that succeeded and matched the dataset"
                )
            observation = _preceding(rows[label.case_id], label.step)
            if scope.choose(observation) is None:
                raise ValueError("Reviewed BrowserGym state lies outside the declared fit guards")
            current = baseline.choose(observation)
            if current is not None and current.action == label.alternative_action:
                raise ValueError("Reviewed alternative already matches the baseline policy")
            anchors = _anchors(spec, observation, required=True)
            key = json_text(anchors)
            group = grouped.setdefault(key, (anchors, label.alternative_action, []))
            if group[1] != label.alternative_action:
                raise ValueError("Contradictory BrowserGym feedback targets the same typed rule")
            point = (source.id, case.case_id, label.step)
            if point in covered:
                raise ValueError("BrowserGym fit cannot count the same observed decision twice")
            covered.add(point)
            group[2].append(
                {
                    "feedback_run_id": run.id,
                    "trace_id": source.id,
                    "case_id": case.case_id,
                    "label_id": label.id,
                    "step": label.step,
                    "seed": case.seed,
                    "observation_id": label.observation_id,
                }
            )

    if not 1 <= len(grouped) <= _MAX_RULES:
        raise ValueError("BrowserGym fit exceeds its learned rule budget")
    supports, rules = [], []
    guards = spec._guard.rules[0].to_dict()["when"]
    for key in sorted(grouped):
        values, action, labels = grouped[key]
        distinct = sorted({label["seed"] for label in labels})
        if len(distinct) < spec.min_seed_support:
            raise ValueError("BrowserGym learned rule lacks distinct training seed support")
        when = [
            {"source": "dom", "observation": name, "op": "eq", "value": value}
            for name, value in zip(spec.features, values, strict=True)
        ]
        rules.append({"when": [*guards, *when], "action": action})
        supports.append({"seeds": distinct, "labels": labels})

    for trace_id, case, row in inspect:
        for step, observation, original in _points(row, case):
            anchors = _anchors(spec, observation)
            group = None if anchors is None else grouped.get(json_text(anchors))
            if (
                group is not None
                and scope.choose(observation) is not None
                and group[1] != original
                and (trace_id, case.case_id, step) not in covered
            ):
                raise ValueError(
                    "BrowserGym learned rule would change an unreviewed training decision"
                )

    original = spec.base_policy.to_dict()
    candidate = BrowserGymPolicy.from_dict({**original, "rules": [*rules, *original["rules"]]})
    candidate.require_actions({entry["id"] for entry in actions})
    candidate.bind(task)
    return {
        "format": _FIT_FORMAT,
        "spec": spec.to_dict(),
        "dataset_id": first.dataset.id,
        "training_plan_id": first.plan.id,
        "task_contract": _task_contract(task),
        "actions": actions,
        "training_runs": [
            {
                "feedback_run_id": run.id,
                "source_trace_id": run.source.id,
                "corrected_trace_id": run.corrected.id,
            }
            for run in verified
        ],
        "training_seeds": sorted(seeds),
        "training_resets": sorted(resets),
        "learned_support": supports,
        "candidate_policy": candidate.to_dict(),
    }


@dataclass(frozen=True)
class BrowserGymPolicyFit:
    """A derived finite policy and the verified human evidence backing each rule."""

    spec: BrowserGymPolicyFitSpec
    _training: tuple[BrowserGymFeedbackRun, ...] = field(repr=False)
    _report: str = field(repr=False)

    @classmethod
    def fit(cls, spec: BrowserGymPolicyFitSpec, training):
        """Derive typed rules from reviewed states with independent seed support."""
        spec, verified = _validated_inputs(spec, training)
        report = _learn(spec, verified)
        return cls(spec, verified, json_text({**report, "fit_id": fingerprint(report)}))

    @classmethod
    def load(cls, path: Path, *, training):
        """Recompute a saved fit using its separately verified training archives."""
        data = _read_json(Path(path), _MAX_FIT_BYTES)
        if not isinstance(data, dict):
            raise ValueError("BrowserGym fit must contain a fit report")
        spec = BrowserGymPolicyFitSpec.from_dict(data.get("spec"))
        actual = cls.fit(spec, training)
        if json_text(data) != actual._report:
            raise ValueError("BrowserGym fit report differs from its verified human evidence")
        return actual

    @property
    def id(self):
        return self.to_dict()["fit_id"]

    @property
    def policy(self):
        return BrowserGymPolicy.from_dict(self.to_dict()["candidate_policy"])

    def to_dict(self):
        """Return the learned rule list, support records and immutable fit identities."""
        return load_json(self._report)

    def save(self, path: Path):
        """Revalidate and atomically write a portable fit report."""
        verified = _verified_fit(self)
        _write_archive(
            Path(path), verified.to_dict(), _MAX_FIT_BYTES, "BrowserGym policy fit report"
        )


def _verified_fit(fit):
    actual = BrowserGymPolicyFit.fit(fit.spec, fit._training)
    if actual._report != fit._report:
        raise ValueError("BrowserGym fit report differs from its verified human evidence")
    return actual
