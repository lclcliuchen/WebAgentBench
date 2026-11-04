"""Trace-bound human review and corrected runs for sealed BrowserGym suites."""

from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from .browser import _digest
from .browser_episode import _list, _name
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    _MAX_IMAGE_BYTES,
    BrowserGymTrace,
    _archive_document,
    _restore_bundle,
    _run_bound_suite,
    _validated_evidence,
    _write_archive,
    _write_archive_bytes,
)
from .browsergym_suite import _MAX_STEPS, BrowserGymSuite, _bounded_int, _read_json
from .model import _fields, _label, fingerprint, json_text, load_json

_VERSION = 1
_REVIEW = "webagentbench.browsergym-review.v1"
_RESULT = "webagentbench.browsergym-feedback-run.v1"
_MAX_LABELS = 12
_MAX_STEP = _MAX_STEPS - 1
_MAX_RATIONALE = 512
_MAX_FEEDBACK_BYTES = 128 << 10
_MAX_RESULT_BYTES = _MAX_ARCHIVE_BYTES + (1 << 20)
_OPEN_ENDS = ("policy_no_match", "script_exhausted")


def _preceding(row, step):
    return row["reset"] if step == 0 else row["steps"][step - 1]["observation"]


def _contract(source, case):
    return fingerprint({"plan_id": source.plan.id, "case": case.to_dict()})


def _review_point(row, case, step):
    steps = row["steps"]
    if step < len(steps):
        action = steps[step]["action"]
    elif (
        step == len(steps)
        and step < case.max_steps
        and row["end"] in _OPEN_ENDS
        and _preceding(row, step)["status"] == "in_progress"
    ):
        action = None
    else:
        raise ValueError("BrowserGym feedback step is outside the source action or open stop")
    observation = _preceding(row, step)
    return action, observation


def browsergym_review(
    source: BrowserGymTrace, *, case_id: str | None = None, step: int | None = None
):
    """Extract allowed actions and exact decision contexts from verified BrowserGym evidence."""
    source = _validated_evidence(source)
    if step is not None:
        step = _bounded_int(step, 0, _MAX_STEP, "BrowserGym review step")
        if case_id is None:
            raise ValueError("BrowserGym review step requires a case ID")
    cases = []
    for case, row in zip(source.suite.cases, source.to_dict()["cases"], strict=True):
        if case_id is not None and case.case_id != case_id:
            continue
        contract = _contract(source, case)
        indices = range(len(row["steps"]))
        end = len(row["steps"])
        if (
            row["end"] in _OPEN_ENDS
            and end < case.max_steps
            and _preceding(row, end)["status"] == "in_progress"
        ):
            indices = range(end + 1)
        decisions = []
        for index in indices if step is None else (step,):
            original, observation = _review_point(row, case, index)
            draft = {
                "case_id": case.case_id,
                "case_contract_id": contract,
                "step": index,
                "observation_id": fingerprint(observation),
                "original_action": original,
                "alternative_action": None,
                "rationale": "",
                "continuation": [],
            }
            decisions.append(
                {
                    "step": index,
                    "observation": observation,
                    "remaining_steps": case.max_steps - index,
                    "label_template": draft,
                }
            )
        cases.append(
            {
                "case_id": case.case_id,
                "task_id": case.task_id,
                "registration": case.registration,
                "seed": case.seed,
                "goal": case.goal,
                "actions": case.to_dict()["actions"],
                "decisions": decisions,
            }
        )
    if not cases:
        raise ValueError("BrowserGym review case is absent from the verified source")
    report = {
        "format": _REVIEW,
        "source_trace_id": source.id,
        "source_suite_id": source.suite.id,
        "plan_id": source.plan.id,
        "cases": cases,
    }
    return {**report, "review_id": fingerprint(report)}


def save_browsergym_review_png(source: BrowserGymTrace, path: Path, *, case_id: str, step: int):
    """Export the verified PNG for the preceding observation at a review point."""
    _bounded_int(step, 0, _MAX_STEP, "BrowserGym review step")
    report = browsergym_review(source, case_id=case_id, step=step)
    image_id = report["cases"][0]["decisions"][0]["observation"]["image_id"]
    _write_archive_bytes(
        Path(path), source.png(image_id), _MAX_IMAGE_BYTES, "BrowserGym review PNG"
    )


@dataclass(frozen=True)
class _Label:
    case_id: str
    case_contract_id: str
    step: int
    observation_id: str
    original_action: str | None
    alternative_action: str
    rationale: str
    continuation: tuple[str, ...]

    @classmethod
    def from_dict(cls, data):
        _fields(
            data,
            {
                "case_id",
                "case_contract_id",
                "step",
                "observation_id",
                "original_action",
                "alternative_action",
                "rationale",
                "continuation",
            },
            "BrowserGym feedback label",
        )
        original = data["original_action"]
        original = None if original is None else _name(original, "BrowserGym recorded action")
        alternative = _name(data["alternative_action"], "BrowserGym alternative action")
        if alternative == original:
            raise ValueError("BrowserGym feedback must choose an alternative action")
        rationale = _label(data["rationale"], "BrowserGym feedback rationale")
        if (
            len(rationale) > _MAX_RATIONALE
            or not rationale.isprintable()
            or rationale != rationale.strip()
        ):
            raise ValueError(
                "BrowserGym feedback rationale must be trimmed printable text of up to 512 characters"
            )
        continuation = tuple(
            _name(name, "BrowserGym continuation action")
            for name in _list(
                data["continuation"], 0, _MAX_STEP, "BrowserGym feedback continuation"
            )
        )
        return cls(
            _name(data["case_id"], "BrowserGym feedback case"),
            _digest(data["case_contract_id"], "BrowserGym feedback case contract"),
            _bounded_int(data["step"], 0, _MAX_STEP, "BrowserGym feedback step"),
            _digest(data["observation_id"], "BrowserGym feedback observation checksum"),
            original,
            alternative,
            rationale,
            continuation,
        )

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    def to_dict(self):
        return {
            "case_id": self.case_id,
            "case_contract_id": self.case_contract_id,
            "step": self.step,
            "observation_id": self.observation_id,
            "original_action": self.original_action,
            "alternative_action": self.alternative_action,
            "rationale": self.rationale,
            "continuation": list(self.continuation),
        }


@dataclass(frozen=True)
class BrowserGymFeedback:
    """Manual alternatives tied to one exact source suite and trace."""

    source_trace_id: str
    source_suite_id: str
    labels: tuple[_Label, ...]

    @classmethod
    def load(cls, path: Path):
        """Read a bounded feedback document from local JSON."""
        return cls.from_dict(_read_json(Path(path), _MAX_FEEDBACK_BYTES))

    @classmethod
    def from_dict(cls, data):
        """Validate the feedback schema and canonicalize independent labels."""
        _fields(
            data,
            {"schema_version", "source_trace_id", "source_suite_id", "labels"},
            "BrowserGym feedback",
        )
        if type(data["schema_version"]) is not int or data["schema_version"] != _VERSION:
            raise ValueError("Unsupported BrowserGym feedback schema version")
        labels = [
            _Label.from_dict(row)
            for row in _list(data["labels"], 1, _MAX_LABELS, "BrowserGym feedback labels")
        ]
        keys = {(label.case_id, label.step) for label in labels}
        if len(keys) != len(labels):
            raise ValueError("BrowserGym feedback requires unique case and step labels")
        return cls(
            _digest(data["source_trace_id"], "BrowserGym source trace"),
            _digest(data["source_suite_id"], "BrowserGym source suite"),
            tuple(sorted(labels, key=lambda label: (label.case_id, label.step))),
        )

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    def to_dict(self):
        return {
            "schema_version": _VERSION,
            "source_trace_id": self.source_trace_id,
            "source_suite_id": self.source_suite_id,
            "labels": [label.to_dict() for label in self.labels],
        }


@dataclass(frozen=True)
class _Correction:
    label: _Label
    case_id: str
    source: dict

    def check_action(self, step, current, action):
        if step > self.label.step:
            return
        intended = (
            self.label.alternative_action
            if step == self.label.step
            else self.source["steps"][step]["action"]
        )
        if action != intended or fingerprint(current) != fingerprint(_preceding(self.source, step)):
            raise ValueError("BrowserGym feedback replay diverged before the reviewed action")


def _compile(source, feedback):
    if feedback.source_trace_id != source.id or feedback.source_suite_id != source.suite.id:
        raise ValueError("BrowserGym feedback source trace or suite is stale or mismatched")
    cases = {case.case_id: case for case in source.suite.cases}
    rows = {row["id"]: row for row in source.to_dict()["cases"]}
    compiled, corrections = [], []
    for label in feedback.labels:
        case = cases.get(label.case_id)
        if case is None or label.case_contract_id != _contract(source, case):
            raise ValueError("BrowserGym feedback case/action contract is stale or mismatched")
        row = rows[label.case_id]
        original, observation = _review_point(row, case, label.step)
        if original != label.original_action or fingerprint(observation) != label.observation_id:
            raise ValueError(
                "BrowserGym feedback observation or original action is stale or mismatched"
            )
        declared = {name for name, _ in case.actions}
        prefix = [step["action"] for step in row["steps"][: label.step]]
        suffix = [label.alternative_action, *label.continuation]
        if any(name not in declared for name in suffix):
            raise ValueError("BrowserGym feedback selects an undeclared action")
        if len(prefix) + len(suffix) > case.max_steps:
            raise ValueError("BrowserGym feedback exceeds the original case's action budget")
        corrected_id = f"review-{label.id[:24]}"
        bound = case.to_dict()
        bound.pop("policy", None)
        bound.update(id=corrected_id, script=[*prefix, *suffix])
        compiled.append(bound)
        corrections.append(_Correction(label, corrected_id, row))
    suite = BrowserGymSuite.from_dict(
        {
            "schema_version": _VERSION,
            "plan_id": source.plan.id,
            "cases": compiled,
        }
    )
    suite.require_plan(source.plan)
    return suite, tuple(corrections)


def _plain_step(row):
    return {name: value for name, value in row.items() if name != "decision"}


def _receipt(source, feedback, trace, suite, corrections):
    if (
        trace.dataset.id != source.dataset.id
        or trace.plan.id != source.plan.id
        or trace.suite.id != suite.id
    ):
        raise ValueError("BrowserGym corrected evidence does not match the compiled sealed suite")
    evaluations = []
    for correction, child in zip(corrections, trace.to_dict()["cases"], strict=True):
        label = correction.label
        original = correction.source
        if child["id"] != correction.case_id or len(child["steps"]) <= label.step:
            raise ValueError(
                "BrowserGym corrected trace ended before executing the reviewed action"
            )
        if json_text(child["reset"]) != json_text(original["reset"]) or json_text(
            child["steps"][: label.step]
        ) != json_text([_plain_step(row) for row in original["steps"][: label.step]]):
            raise ValueError("BrowserGym corrected trace failed to reproduce the original prefix")
        correction.check_action(
            label.step, _preceding(child, label.step), child["steps"][label.step]["action"]
        )
        source_final = original["steps"][-1] if original["steps"] else None
        final = child["steps"][-1]
        evaluations.append(
            {
                "label_id": label.id,
                "source_case_id": label.case_id,
                "corrected_case_id": child["id"],
                "step": label.step,
                "observation_id": label.observation_id,
                "preceding_image_id": _preceding(original, label.step)["image_id"],
                "recorded_action": label.original_action,
                "alternative_action": label.alternative_action,
                "rationale": label.rationale,
                "source_end": original["end"],
                "source_final_reward": None if source_final is None else source_final["reward"],
                "source_final_status": (
                    original["reset"]["status"]
                    if source_final is None
                    else source_final["observation"]["status"]
                ),
                "executed_continuation_steps": len(child["steps"]) - label.step - 1,
                "final_reward": final["reward"],
                "final_status": final["observation"]["status"],
                "terminated": final["terminated"],
                "truncated": final["truncated"],
            }
        )
    report = {
        "format": _RESULT,
        "source_trace_id": source.id,
        "source_suite_id": source.suite.id,
        "feedback_id": feedback.id,
        "corrected_suite_id": suite.id,
        "corrected_trace_id": trace.id,
        "corrections": evaluations,
    }
    return {**report, "feedback_run_id": fingerprint(report)}


@dataclass(frozen=True)
class BrowserGymFeedbackRun:
    """Manual feedback, its source trace, and the verified corrected execution."""

    source: BrowserGymTrace
    feedback: BrowserGymFeedback
    corrected: BrowserGymTrace
    _report: str = field(repr=False)

    @cached_property
    def id(self):
        return self.to_dict()["feedback_run_id"]

    def to_dict(self):
        """Return the causal links and outcomes without embedding screenshot bytes."""
        return load_json(self._report)

    @classmethod
    def load(cls, path: Path, *, source: BrowserGymTrace):
        """Verify an archived corrected run against the separately preserved source."""
        document = _read_json(Path(path), _MAX_RESULT_BYTES)
        _fields(document, {"feedback", "corrected", "receipt"}, "BrowserGym feedback run")
        feedback = BrowserGymFeedback.from_dict(document["feedback"])
        verified = _validated_evidence(source)
        suite, corrections = _compile(verified, feedback)
        corrected = _restore_bundle(document["corrected"])
        report = _receipt(verified, feedback, corrected, suite, corrections)
        if json_text(report) != json_text(document["receipt"]):
            raise ValueError(
                "BrowserGym feedback receipt does not match its provenance and outcomes"
            )
        return cls(verified, feedback, corrected, json_text(report))

    def save(self, path: Path):
        """Atomically archive the labels, corrected trace, and provenance receipt."""
        result = _verify_result(self.source, self)
        _write_archive(
            Path(path),
            {
                "feedback": result.feedback.to_dict(),
                "corrected": _archive_document(result.corrected),
                "receipt": result.to_dict(),
            },
            _MAX_RESULT_BYTES,
            "BrowserGym feedback archive",
        )


def _verify_result(source, result):
    source = _validated_evidence(source)
    feedback = BrowserGymFeedback.from_dict(result.feedback.to_dict())
    suite, corrections = _compile(source, feedback)
    corrected = _validated_evidence(result.corrected)
    report = _receipt(source, feedback, corrected, suite, corrections)
    if json_text(report) != json_text(result.to_dict()):
        raise ValueError("BrowserGym feedback receipt does not match its provenance and outcomes")
    return BrowserGymFeedbackRun(source, feedback, corrected, json_text(report))


def run_browsergym_feedback(
    source: BrowserGymTrace, feedback: BrowserGymFeedback
) -> BrowserGymFeedbackRun:
    """Execute independent reviewed alternatives inside the original sealed fixtures."""
    source = _validated_evidence(source)
    feedback = BrowserGymFeedback.from_dict(feedback.to_dict())
    suite, corrections = _compile(source, feedback)
    checks = {item.case_id: item for item in corrections}

    def before_action(case_id, step, observation, action):
        checks[case_id].check_action(step, observation, action)

    corrected = _run_bound_suite(source.dataset, source.plan, suite, before_action=before_action)
    report = _receipt(source, feedback, corrected, suite, corrections)
    return BrowserGymFeedbackRun(source, feedback, corrected, json_text(report))


def replay_browsergym_feedback(
    source: BrowserGymTrace, result: BrowserGymFeedbackRun, *, rerun=False
):
    """Verify a correction or rerun the exact reviewed alternatives from the source."""
    verified = _verify_result(source, result)
    report = {**verified.to_dict(), "rerun": None}
    if rerun:
        actual = run_browsergym_feedback(verified.source, verified.feedback)
        report["rerun"] = {"feedback_run_id": actual.id, "equal": verified.id == actual.id}
    return report
