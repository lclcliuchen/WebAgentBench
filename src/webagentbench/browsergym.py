"""Portable evidence for bounded local BrowserGym runs."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import dataclass, field, replace
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .benchmark import BenchmarkDataset
from .browser import (
    _MAX_FILE_BYTES,
    _MAX_FILES,
    _MAX_TOTAL_BYTES,
    BrowserPlan,
    _digest,
    _fixture_path,
)
from .browser_episode import _list
from .browser_report import _validated_plan
from .browser_visual import _png_payload
from .browsergym_policy import _AX_ROLES
from .browsergym_runtime import (
    _HEIGHT,
    _MAX_AX_ROWS,
    _OBSERVATION_PACKAGES,
    _VERSIONS,
    _WIDTH,
    _check_dependencies,
    _run_browsergym,
)
from .browsergym_suite import BrowserGymSuite, _grade, _read_json
from .model import _fields, _label, fingerprint, json_text, load_json

_FORMAT = "webagentbench.browsergym.v1"
_MAX_IMAGE_BYTES = 256 << 10
_MAX_IMAGE_TOTAL = 8 << 20
_MAX_ARCHIVE_BYTES = 40 << 20


class _Images:
    def __init__(self):
        self.total = 0
        self.pngs = {}

    def add(self, image_id, data):
        if image_id in self.pngs:
            if data != self.pngs[image_id]:
                raise ValueError("BrowserGym image checksum identifies different PNG data")
            return
        if len(data) > _MAX_IMAGE_BYTES or self.total + len(data) > _MAX_IMAGE_TOTAL:
            raise ValueError("BrowserGym screenshots exceed the PNG byte budget")
        if sha256(data).hexdigest() != image_id:
            raise ValueError("BrowserGym image checksum does not match the recorded PNG")
        width, height, _, _ = _png_payload(data)
        if (width, height) != (_WIDTH, _HEIGHT):
            raise ValueError("BrowserGym PNG dimensions do not match the environment viewport")
        self.pngs[image_id] = data
        self.total += len(data)


def _end(steps, *, policy=False):
    if steps and steps[-1]["terminated"]:
        return "terminated"
    if steps and steps[-1]["truncated"]:
        return "time_limit"
    return "policy_no_match" if policy else "script_exhausted"


def _binding(case):
    binding = {
        "id": case.case_id,
        "registration": case.registration,
        "seed": case.seed,
        "step_budget": case.max_steps,
    }
    if case.policy is not None:
        binding["policy_id"] = case.policy_id
    if case.screenshot_caret is not None:
        binding["screenshot_caret"] = case.screenshot_caret
    return binding


def _case_evidence(case, observation):
    return {
        **observation,
        **_binding(case),
        "end": _end(observation["steps"], policy=case.policy is not None),
    }


def _verify_packages(packages):
    _fields(packages, {*_VERSIONS, *_OBSERVATION_PACKAGES}, "BrowserGym runtime packages")
    for name in _OBSERVATION_PACKAGES:
        release = _label(packages[name], f"BrowserGym {name} version")
        if not release.isprintable() or len(release) > 128:
            raise ValueError("BrowserGym observation package version has an invalid label")
    if any(packages[name] != release for name, release in _VERSIONS.items()):
        raise ValueError("BrowserGym trace uses an unsupported runtime")


def _identity(dataset, plan, suite, runtime, cases):
    report = {
        "format": _FORMAT,
        "dataset_id": dataset.id,
        "plan_id": plan.id,
        "suite_id": suite.id,
        "viewport": {"width": _WIDTH, "height": _HEIGHT},
        "runtime": runtime,
        "cases": cases,
    }
    return {**report, "trace_id": fingerprint(report)}


def _reset_id(observation):
    return fingerprint(
        {name: observation[name] for name in ("values", "status", "answer", "accessibility")}
    )


def _verify_observation(task, documents, observation, images, referenced):
    _fields(
        observation,
        {"page", "values", "status", "answer", "accessibility", "image_id"},
        "BrowserGym observation",
    )
    path = _fixture_path(observation["page"])
    if path not in documents:
        raise ValueError("BrowserGym observation leaves the declared local fixture documents")
    values = observation["values"]
    _fields(values, {spec.name for spec in task.observations}, "BrowserGym typed DOM observations")
    task._validate_frame(tuple(sorted(values.items())))
    expected = _grade(task, values)
    if json_text(expected) != json_text({key: observation[key] for key in expected}):
        raise ValueError(
            "BrowserGym observation status or result disagrees with its declared conditions"
        )
    rows = []
    for row in _list(observation["accessibility"], 0, _MAX_AX_ROWS, "BrowserGym accessibility"):
        _fields(row, {"role", "name"}, "BrowserGym accessible element")
        role = _label(row["role"], "BrowserGym accessible role")
        name = _label(row["name"], "BrowserGym accessible name")
        if role not in _AX_ROLES or len(name) > 128:
            raise ValueError("BrowserGym accessible element exceeds the declared observation scope")
        rows.append((role, name))
    if rows != sorted(set(rows)):
        raise ValueError("BrowserGym accessibility entries must be unique and canonical")
    image_id = _digest(observation["image_id"], "BrowserGym screenshot checksum")
    if image_id not in images.pngs:
        raise ValueError("BrowserGym observation references an unavailable PNG")
    referenced.add(image_id)
    return expected["status"]


def _verify_trace(dataset, plan, suite, report, images):
    _fields(
        report,
        {"format", "dataset_id", "plan_id", "suite_id", "viewport", "runtime", "cases", "trace_id"},
        "BrowserGym trace",
    )
    runtime = report["runtime"]
    _fields(runtime, {"packages", "chromium"}, "BrowserGym runtime")
    chromium = _label(runtime["chromium"], "BrowserGym Chromium version")
    _verify_packages(runtime["packages"])
    if len(chromium) > 128 or not chromium.isprintable():
        raise ValueError("BrowserGym trace uses an unsupported runtime")
    tasks = {task.case_id: task for task in plan.tasks}
    documents = {fixture.path for fixture in plan.fixtures if fixture.resource[1] == "document"}
    cases = _list(report["cases"], len(suite.cases), len(suite.cases), "BrowserGym case traces")
    referenced = set()
    for case, evidence in zip(suite.cases, cases, strict=True):
        binding = _binding(case)
        _fields(evidence, {*binding, "reset", "steps", "end"}, "BrowserGym case trace")
        if json_text(binding) != json_text({name: evidence[name] for name in binding}):
            raise ValueError(
                "BrowserGym trace case identity, registration, budget, or seed differs"
            )
        task = tasks[case.task_id]
        previous = evidence["reset"]
        _verify_observation(task, documents, previous, images, referenced)
        if previous["page"] != task.page:
            raise ValueError("BrowserGym reset observation does not use the task's declared page")
        policy = case.policy.bind(task) if case.policy is not None else None
        if policy is None:
            steps = _list(
                evidence["steps"],
                int(bool(case.script)),
                len(case.script),
                "BrowserGym recorded steps",
            )
            decision_fields = set()
        else:
            steps = _list(evidence["steps"], 0, case.max_steps, "BrowserGym recorded steps")
            decision_fields = {"decision"}
        for index, step in enumerate(steps):
            _fields(
                step,
                {"action", "observation", "reward", "terminated", "truncated", *decision_fields},
                "BrowserGym step",
            )
            if policy is not None:
                decision = policy.choose(previous)
                if (
                    decision is None
                    or decision.action != step["action"]
                    or json_text(decision.record()) != json_text(step["decision"])
                ):
                    raise ValueError(
                        "BrowserGym policy decision disagrees with the preceding observed state"
                    )
            elif case.script[index] != step["action"]:
                raise ValueError("BrowserGym step action differs from the declared typed script")
            previous = step["observation"]
            status = _verify_observation(task, documents, previous, images, referenced)
            reward = float(status == "success")
            terminated = status != "in_progress"
            truncated = index + 1 == case.max_steps
            if (
                type(step["reward"]) is not float
                or step["reward"] != reward
                or step["terminated"] is not terminated
                or step["truncated"] is not truncated
            ):
                raise ValueError(
                    "BrowserGym step reward or termination flags do not follow the fixture and TimeLimit"
                )
            if (terminated or truncated) and index + 1 != len(steps):
                raise ValueError("BrowserGym trace continues after the environment ended")
        end = _end(steps, policy=policy is not None)
        if end != evidence["end"] or (end == "script_exhausted" and len(steps) != len(case.script)):
            raise ValueError("BrowserGym trace ends before an environment or script boundary")
        if policy is not None and end == "policy_no_match" and policy.choose(previous) is not None:
            raise ValueError(
                "BrowserGym trace ends while an observation policy action is available"
            )
    if referenced != images.pngs.keys():
        raise ValueError("BrowserGym archive contains unreferenced screenshots")
    verified = _identity(dataset, plan, suite, runtime, cases)
    if json_text(report) != json_text(verified):
        raise ValueError("BrowserGym trace identity differs from its verified contents")
    return BrowserGymTrace(
        dataset, plan, suite, json_text(verified), tuple(sorted(images.pngs.items()))
    )


@dataclass(frozen=True)
class BrowserGymTrace:
    """A portable, verified trace and the bounded screenshots supporting its observations."""

    dataset: BenchmarkDataset
    plan: BrowserPlan
    suite: BrowserGymSuite
    _report: str = field(repr=False)
    _images: tuple[tuple[str, bytes], ...] = field(repr=False)

    @cached_property
    def id(self):
        return self.to_dict()["trace_id"]

    def to_dict(self):
        """Return a fresh copy of the verified metadata, DOM, and step records."""
        return load_json(self._report)

    def png(self, image_id: str) -> bytes:
        """Return the exact PNG identified by a recorded observation."""
        for digest, data in self._images:
            if digest == image_id:
                return data
        raise ValueError("BrowserGym archive does not contain the requested screenshot")

    @classmethod
    def load(cls, path: Path):
        """Verify a portable archive without starting a browser."""
        return _load(Path(path))

    def save(self, path: Path):
        """Verify evidence and atomically save a portable archive."""
        _save(self, Path(path))


def run_browsergym_suite(
    dataset: BenchmarkDataset, plan: BrowserPlan, suite: BrowserGymSuite
) -> BrowserGymTrace:
    """Run the declared seeds and actions through sealed local BrowserGym environments."""
    return _run_bound_suite(dataset, plan, suite)


def _scripted_suite(suite, outcomes):
    return replace(
        suite,
        cases=tuple(
            replace(case, policy=None, script=tuple(step["action"] for step in row["steps"]))
            for case, row in zip(suite.cases, outcomes, strict=True)
        ),
    )


def _run_bound_suite(
    dataset, plan, suite, *, before_action=None, choose_action=None, on_runtime=None
):
    dataset = BenchmarkDataset.from_dict(dataset.to_dict())
    plan = _validated_plan(dataset, plan)
    suite = BrowserGymSuite.from_dict(suite.to_dict())
    suite.require_plan(plan)
    versions = _check_dependencies()
    images = _Images()

    def open_runtime(chromium):
        on_runtime({"packages": versions, "chromium": chromium})

    chromium, outcomes = _run_browsergym(
        plan,
        suite,
        images.add,
        before_action=before_action,
        choose_action=choose_action,
        on_start=open_runtime if on_runtime is not None else None,
    )
    if choose_action is not None:
        suite = _scripted_suite(suite, outcomes)
    cases = [_case_evidence(case, row) for case, row in zip(suite.cases, outcomes, strict=True)]
    report = _identity(dataset, plan, suite, {"packages": versions, "chromium": chromium}, cases)
    return _verify_trace(dataset, plan, suite, report, images)


def _asset_map(raw, *, max_count, max_bytes, max_total, label):
    if not isinstance(raw, dict) or len(raw) > max_count:
        raise ValueError(f"{label} has an invalid record count")
    result = {}
    total = 0
    for digest, encoded in raw.items():
        _digest(digest, f"{label} checksum")
        if not isinstance(encoded, str) or len(encoded) > 4 * ((max_bytes + 2) // 3):
            raise ValueError(f"{label} exceeds its encoded byte budget")
        try:
            data = b64decode(encoded, validate=True)
        except (Base64Error, ValueError):
            raise ValueError(f"{label} contains invalid base64") from None
        total += len(data)
        if len(data) > max_bytes or total > max_total:
            raise ValueError(f"{label} exceeds its decoded byte budget")
        if sha256(data).hexdigest() != digest or b64encode(data).decode("ascii") != encoded:
            raise ValueError(f"{label} checksum or encoding disagrees with its recorded contents")
        result[digest] = data
    return result


def _encoded(items):
    return {digest: b64encode(data).decode("ascii") for digest, data in items}


def _load(path):
    return _restore_bundle(_read_json(path, _MAX_ARCHIVE_BYTES))


def _restore_inputs(bundle):
    dataset = BenchmarkDataset.from_dict(bundle["dataset"])
    suite = BrowserGymSuite.from_dict(bundle["suite"])
    document = bundle["plan"]
    _fields(
        document, {"schema_version", "dataset_id", "fixtures", "tasks"}, "Portable BrowserGym plan"
    )
    paths = {}
    for record in _list(document["fixtures"], 1, _MAX_FILES, "BrowserGym plan fixtures"):
        _fields(record, {"path", "sha256"}, "BrowserGym fixture")
        path = _fixture_path(record["path"])
        if path in paths:
            raise ValueError("BrowserGym archive has duplicate fixture paths")
        paths[path] = _digest(record["sha256"], "BrowserGym fixture checksum")
    assets = _asset_map(
        bundle["fixtures"],
        max_count=_MAX_FILES,
        max_bytes=_MAX_FILE_BYTES,
        max_total=_MAX_TOTAL_BYTES,
        label="BrowserGym fixture assets",
    )
    if assets.keys() != set(paths.values()):
        raise ValueError("BrowserGym archive fixture inventory differs from the sealed plan")
    plan = BrowserPlan._from_manifest(document, lambda path: assets[paths[path]])
    plan.require_dataset(dataset)
    suite.require_plan(plan)
    for name, value in (("dataset", dataset), ("plan", plan), ("suite", suite)):
        if json_text(bundle[name]) != json_text(value.to_dict()):
            raise ValueError(f"BrowserGym archive {name} is not canonical")
    return dataset, plan, suite


def _restore_bundle(bundle):
    _fields(
        bundle,
        {"dataset", "plan", "suite", "fixtures", "images", "trace"},
        "Portable BrowserGym archive",
    )
    dataset, plan, suite = _restore_inputs(bundle)
    images = _Images()
    for digest, body in _asset_map(
        bundle["images"],
        max_count=192,
        max_bytes=_MAX_IMAGE_BYTES,
        max_total=_MAX_IMAGE_TOTAL,
        label="BrowserGym image assets",
    ).items():
        images.add(digest, body)
    return _verify_trace(dataset, plan, suite, bundle["trace"], images)


def _validated_evidence(evidence):
    dataset = BenchmarkDataset.from_dict(evidence.dataset.to_dict())
    plan = _validated_plan(dataset, evidence.plan)
    suite = BrowserGymSuite.from_dict(evidence.suite.to_dict())
    suite.require_plan(plan)
    images = _Images()
    for digest, body in evidence._images:
        images.add(digest, body)
    return _verify_trace(dataset, plan, suite, evidence.to_dict(), images)


def _select_evidence(trace, suite):
    archived = trace.to_dict()
    records = {row["id"]: row for row in archived["cases"]}
    selected = [records[case.case_id] for case in suite.cases]
    image_ids = {
        observation["image_id"]
        for row in selected
        for observation in (row["reset"], *(step["observation"] for step in row["steps"]))
    }
    images = _Images()
    for image_id, data in trace._images:
        if image_id in image_ids:
            images.add(image_id, data)
    report = _identity(trace.dataset, trace.plan, suite, archived["runtime"], selected)
    return _verify_trace(trace.dataset, trace.plan, suite, report, images)


def _save(trace, path):
    verified = _validated_evidence(trace)
    _write_archive(path, _archive_document(verified), _MAX_ARCHIVE_BYTES, "BrowserGym archive")


def _archive_document(verified):
    return {
        "dataset": verified.dataset.to_dict(),
        "plan": verified.plan.to_dict(),
        "suite": verified.suite.to_dict(),
        "fixtures": _encoded((fixture.digest, fixture.body) for fixture in verified.plan.fixtures),
        "images": _encoded(verified._images),
        "trace": verified.to_dict(),
    }


def _write_archive(path, payload, max_bytes, context):
    data = json_text(payload).encode("ascii") + b"\n"
    _write_archive_bytes(path, data, max_bytes, context)


def _write_archive_bytes(path, data, max_bytes, context):
    if len(data) > max_bytes:
        raise ValueError(f"{context} exceeds its byte budget")
    temporary = None
    try:
        with NamedTemporaryFile(
            "wb", dir=path.parent, prefix=".browsergym-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def replay_browsergym_trace(trace: BrowserGymTrace, *, rerun=False):
    """Verify portable observations and rewards, optionally rerunning the actual Gym environments."""
    verified = _validated_evidence(trace)
    report = {
        "trace_id": verified.id,
        "cases": len(verified.suite.cases),
        "verified_images": len(verified._images),
        "rerun": None,
    }
    if rerun:
        actual = run_browsergym_suite(verified.dataset, verified.plan, verified.suite)
        report["rerun"] = {"trace_id": actual.id, "equal": verified.id == actual.id}
    return report
