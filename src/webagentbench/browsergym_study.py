"""Compile matched policy cohorts and compare their verified BrowserGym outcomes."""

from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from .browser_episode import _name
from .browser_study_analysis import _confidence
from .browsergym import (
    BrowserGymTrace,
    _identity,
    _Images,
    _validated_evidence,
    _verify_trace,
)
from .browsergym_comparison import compare_browsergym_traces
from .browsergym_suite import BrowserGymSuite, _read_json
from .model import _fields, fingerprint, json_text

_VERSION = 1
_REPORT_FORMAT = "webagentbench.browsergym-study.v1"
_PROGRESS_FORMAT = "webagentbench.browsergym-study-progress.v1"
_MAX_VARIANTS = 8


def _policy(case):
    data = case.to_dict()
    key = "script" if case.policy is None else "policy"
    return {key: data[key]}


def _variant(cohort, overrides):
    if not isinstance(overrides, dict) or overrides.keys() - {"tasks", "cases"}:
        raise ValueError("BrowserGym study variants accept task and case overrides")
    tasks = overrides.get("tasks", {})
    cases_by_id = overrides.get("cases", {})
    for changes, identifiers in (
        (tasks, {case.task_id for case in cohort.cases}),
        (cases_by_id, {case.case_id for case in cohort.cases}),
    ):
        if not isinstance(changes, dict) or changes.keys() - identifiers:
            raise ValueError(
                "BrowserGym study overrides must reference declared cohort tasks or cases"
            )
        if any(
            not isinstance(patch, dict) or patch.keys() not in ({"script"}, {"policy"})
            for patch in changes.values()
        ):
            raise ValueError("BrowserGym variant overrides must supply a script or policy")
    cases = []
    for case in cohort.cases:
        binding = case.to_dict()
        patch = cases_by_id.get(case.case_id, tasks.get(case.task_id))
        if patch is not None:
            binding.pop("script" if case.policy is None else "policy")
            binding.update(patch)
        cases.append(binding)
    return BrowserGymSuite.from_dict({**cohort.to_dict(), "cases": cases})


def _scheduled_id(study_id, arm, case_id):
    return "case-" + fingerprint({"study_id": study_id, "arm": arm, "case_id": case_id})[:40]


@dataclass(frozen=True)
class BrowserGymStudy:
    """A shared task and seed cohort with named local policy variants."""

    name: str
    baseline: str
    cohort: BrowserGymSuite
    variants: tuple[tuple[str, BrowserGymSuite], ...]

    @classmethod
    def load(cls, path: Path):
        """Load an embedded cohort and its policy changes from local JSON."""
        return cls.from_dict(_read_json(path))

    @classmethod
    def from_dict(cls, data):
        """Validate the cohort, alternatives, and total observation budget."""
        _fields(
            data, {"schema_version", "name", "baseline", "cohort", "variants"}, "BrowserGym study"
        )
        if type(data["schema_version"]) is not int or data["schema_version"] != _VERSION:
            raise ValueError("Unsupported BrowserGym study schema version")
        name = _name(data["name"], "BrowserGym study name")
        baseline = _name(data["baseline"], "BrowserGym study baseline")
        cohort = BrowserGymSuite.from_dict(data["cohort"])
        if len({(case.task_id, case.seed) for case in cohort.cases}) != len(cohort.cases):
            raise ValueError("BrowserGym study cohort requires distinct task and seed pairs")
        alternatives = data["variants"]
        if not isinstance(alternatives, dict) or not 1 <= len(alternatives) < _MAX_VARIANTS:
            raise ValueError("BrowserGym study requires one to seven variants beside the baseline")
        names = sorted(_name(arm, "BrowserGym study variant") for arm in alternatives)
        if baseline in names:
            raise ValueError("BrowserGym study variant cannot reuse the baseline name")
        study = cls(
            name,
            baseline,
            cohort,
            tuple((arm, _variant(cohort, alternatives[arm])) for arm in names),
        )
        study.schedule()
        return study

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    def to_dict(self):
        """Return the baseline suite and each variant's policy overrides."""
        return {
            "schema_version": _VERSION,
            "name": self.name,
            "baseline": self.baseline,
            "cohort": self.cohort.to_dict(),
            "variants": {
                arm: {
                    "cases": {
                        case.case_id: _policy(case)
                        for before, case in zip(self.cohort.cases, suite.cases, strict=True)
                        if case != before
                    }
                }
                for arm, suite in self.variants
            },
        }

    def schedule(self) -> BrowserGymSuite:
        """Interleave each matched seed across arms in cyclically rotated order."""
        arms = ((self.baseline, self.cohort), *self.variants)
        study_id = self.id
        scheduled = []
        for index, cohort_case in enumerate(self.cohort.cases):
            start = index % len(arms)
            for arm, suite in arms[start:] + arms[:start]:
                identifier = _scheduled_id(study_id, arm, cohort_case.case_id)
                scheduled.append(replace(suite.cases[index], case_id=identifier))
        return BrowserGymSuite.from_dict(replace(self.cohort, cases=tuple(scheduled)).to_dict())


def _arm_trace(study_id, arm, suite, source, records, runtime, include=None):
    images, cases, members = _Images(), [], []
    for case in suite.cases:
        if include is not None and case.case_id not in include:
            continue
        row = records.get(_scheduled_id(study_id, arm, case.case_id))
        if row is None:
            continue
        members.append(case)
        cases.append({**row, "id": case.case_id})
        for observation in (row["reset"], *(step["observation"] for step in row["steps"])):
            image_id = observation["image_id"]
            images.add(image_id, source.png(image_id))
    if not members:
        return None
    subset = replace(suite, cases=tuple(members))
    report = _identity(source.dataset, source.plan, subset, runtime, cases)
    return _verify_trace(source.dataset, source.plan, subset, report, images)


def _completed(trace):
    return {case.case_id for case in trace.suite.cases} if trace is not None else set()


def _checked_study_source(study, trace, *, allow_partial=False):
    if not isinstance(study, BrowserGymStudy) or not isinstance(trace, BrowserGymTrace):
        raise ValueError("BrowserGym study analysis requires a study and a verified trace")
    study = BrowserGymStudy.from_dict(study.to_dict())
    verified = _validated_evidence(trace)
    schedule = study.schedule()
    if not allow_partial and verified.suite.id != schedule.id:
        raise ValueError("BrowserGym trace does not match the complete study schedule")
    archived = verified.to_dict()
    records = {row["id"]: row for row in archived["cases"]}
    scheduled = tuple(case for case in schedule.cases if case.case_id in records)
    if verified.suite.plan_id != schedule.plan_id or verified.suite.cases != scheduled:
        raise ValueError("BrowserGym trace cases differ from the sealed study schedule")
    return study, verified, records, archived["runtime"]


def _recorded_cases(study, records):
    arms = (study.baseline, *(name for name, _ in study.variants))
    study_id = study.id
    for case in study.cohort.cases:
        yield case, {arm: records[_scheduled_id(study_id, arm, case.case_id)] for arm in arms}


def _declared_arm(study, arm):
    suites = dict(((study.baseline, study.cohort), *study.variants))
    if not isinstance(arm, str) or arm not in suites:
        raise ValueError(f"BrowserGym study has no declared arm {arm!r}")
    return suites[arm]


def _paired_coverage(planned, baseline, candidate):
    return {
        "both_recorded": sorted(baseline & candidate),
        "baseline_only": sorted(baseline - candidate),
        "candidate_only": sorted(candidate - baseline),
        "neither_recorded": sorted(planned - (baseline | candidate)),
    }


def extract_browsergym_study_arm(
    study: BrowserGymStudy, trace: BrowserGymTrace, arm: str, *, allow_partial=False
) -> BrowserGymTrace:
    """Restore one arm's original case IDs and verified native observations."""
    if type(allow_partial) is not bool:
        raise ValueError("BrowserGym study arm partial selection must be boolean")
    study, verified, records, runtime = _checked_study_source(
        study, trace, allow_partial=allow_partial
    )
    selected = _arm_trace(study.id, arm, _declared_arm(study, arm), verified, records, runtime)
    if selected is None:
        raise ValueError(f"BrowserGym study arm {arm!r} has no recorded cases")
    return selected


def _arm_receipt(study, schedule, arm, selected):
    recorded = _completed(selected)
    return {
        "study_id": study.id,
        "schedule_trace_id": schedule.id,
        "arm": arm,
        "arm_trace_id": selected.id,
        "recorded_cases": len(recorded),
        "missing_cases": [
            case.case_id for case in study.cohort.cases if case.case_id not in recorded
        ],
    }


def verify_browsergym_study_arm(
    study: BrowserGymStudy,
    trace: BrowserGymTrace,
    arm: str,
    extracted: BrowserGymTrace,
    *,
    allow_partial=False,
) -> dict:
    """Rebuild an exported arm from its original interleaved workload archive."""
    if not isinstance(extracted, BrowserGymTrace):
        raise ValueError("BrowserGym study arm verification requires a portable extracted trace")
    observed = _validated_evidence(extracted)
    expected = extract_browsergym_study_arm(study, trace, arm, allow_partial=allow_partial)
    if observed.id != expected.id:
        raise ValueError("BrowserGym extracted study arm differs from recomputed evidence")
    return _arm_receipt(study, trace, arm, expected)


def compare_browsergym_study(
    study: BrowserGymStudy,
    trace: BrowserGymTrace,
    *,
    confidence=0.95,
    details=False,
    allow_partial=False,
) -> dict:
    """Compare each policy variant with its baseline on verified matched resets.

    Args:
        study: Definition that produced the queue's interleaved suite.
        trace: Portable BrowserGym archive exported from the queue.
        confidence: Confidence for the exact interval on non-tied seed directions.
        details: Include individual case results and any reset exclusions.
        allow_partial: Compare jointly recorded cases and report missing evidence.

    Returns:
        A reproducible report with the native trace ID for each arm.

    Raises:
        ValueError: The study definition, archive, or comparison options are invalid.
    """
    if type(details) is not bool or type(allow_partial) is not bool:
        raise ValueError("BrowserGym study details and partial options must be boolean")
    confidence = _confidence(confidence)
    study, verified, records, runtime = _checked_study_source(
        study, trace, allow_partial=allow_partial
    )
    study_id = study.id

    def arm_trace(arm, suite, include=None):
        return _arm_trace(study_id, arm, suite, verified, records, runtime, include)

    traces = {
        arm: arm_trace(arm, suite)
        for arm, suite in ((study.baseline, study.cohort), *study.variants)
    }
    baseline_trace = traces[study.baseline]
    completed_baseline = _completed(baseline_trace)
    planned = {case.case_id for case in study.cohort.cases}
    comparisons, progress = {}, {}
    for arm, suite in study.variants:
        candidate_trace = traces[arm]
        completed_candidate = _completed(candidate_trace)
        joint = completed_baseline & completed_candidate
        if allow_partial:
            progress[arm] = _paired_coverage(planned, completed_baseline, completed_candidate)
        if joint:
            left = (
                baseline_trace
                if joint == completed_baseline
                else arm_trace(study.baseline, study.cohort, joint)
            )
            right = (
                candidate_trace if joint == completed_candidate else arm_trace(arm, suite, joint)
            )
            comparisons[arm] = compare_browsergym_traces(
                left, right, confidence=confidence, details=details
            )
        else:
            comparisons[arm] = None
    report = {
        "format": _PROGRESS_FORMAT if allow_partial else _REPORT_FORMAT,
        "study_id": study_id,
        "schedule_trace_id": verified.id,
        "baseline": study.baseline,
        "cases_per_arm": len(study.cohort.cases),
        "confidence": confidence,
        "details": details,
        "trace_ids": {
            arm: observed.id if observed is not None else None for arm, observed in traces.items()
        },
        "comparisons": comparisons,
    }
    if allow_partial:
        report["progress"] = progress
    return {**report, "report_id": fingerprint(report)}


def verify_browsergym_study(study: BrowserGymStudy, trace: BrowserGymTrace, report: dict) -> dict:
    """Recompute a study report against the original schedule and native archive."""
    if (
        not isinstance(report, dict)
        or report.get("format") not in (_REPORT_FORMAT, _PROGRESS_FORMAT)
        or not {"confidence", "details"} <= report.keys()
    ):
        raise ValueError("Expected a BrowserGym study report with its original options")
    actual = compare_browsergym_study(
        study,
        trace,
        confidence=report["confidence"],
        details=report["details"],
        allow_partial=report["format"] == _PROGRESS_FORMAT,
    )
    if json_text(report) != json_text(actual):
        raise ValueError("BrowserGym study report differs from recomputed evidence")
    return {key: actual[key] for key in ("study_id", "schedule_trace_id", "report_id")}
