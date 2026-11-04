"""Compile reproducible development and evaluation cohorts for local BrowserGym tasks."""

from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from .browser import _digest
from .browser_episode import _list, _name
from .browsergym_study import BrowserGymStudy
from .browsergym_suite import (
    _MAX_CASES,
    BrowserGymSuite,
    _bounded_int,
    _GymCase,
    _read_json,
)
from .model import _fields, fingerprint, json_text, load_json

_VERSION = 1
_BLOCK_VERSION = 2
_PHASE_TASK_VERSION = 3
BROWSERGYM_PROTOCOL_PHASES = ("development", "evaluation")


def _phase_seeds(value):
    _fields(value, set(BROWSERGYM_PROTOCOL_PHASES), "BrowserGym protocol seed phases")
    phases = tuple(
        (
            phase,
            tuple(
                _bounded_int(seed, 0, 2**32 - 1, "BrowserGym protocol seed")
                for seed in _list(value[phase], 1, _MAX_CASES, f"BrowserGym protocol {phase} seeds")
            ),
        )
        for phase in BROWSERGYM_PROTOCOL_PHASES
    )
    seeds = [seed for _, group in phases for seed in group]
    if len(set(seeds)) != len(seeds):
        raise ValueError("BrowserGym protocol seeds must be distinct within and across phases")
    return phases


def _templates(raw):
    templates = []
    for index, row in enumerate(
        _list(raw, 1, _MAX_CASES, "BrowserGym protocol task templates"), start=1
    ):
        if not isinstance(row, dict) or {"id", "seed"} & row.keys():
            raise ValueError(
                "BrowserGym protocol templates leave case IDs and seeds to the compiler"
            )
        templates.append(_GymCase.from_dict({**row, "id": f"task-{index}", "seed": 0}))
    if len({case.task_id for case in templates}) != len(templates):
        raise ValueError("BrowserGym protocol task templates must use distinct fixture task IDs")
    return tuple(templates)


def _phase_tasks(value, templates):
    _fields(value, set(BROWSERGYM_PROTOCOL_PHASES), "BrowserGym protocol task phases")
    declared = {case.task_id for case in templates}
    phases = []
    for phase in BROWSERGYM_PROTOCOL_PHASES:
        tasks = _list(value[phase], 1, len(templates), f"BrowserGym protocol {phase} tasks")
        if any(not isinstance(task, str) or task not in declared for task in tasks):
            raise ValueError("BrowserGym protocol phases must use declared task identifiers")
        if len(set(tasks)) != len(tasks):
            raise ValueError("BrowserGym protocol tasks must be distinct within each phase")
        phases.append((phase, tuple(tasks)))
    if {task for _, tasks in phases for task in tasks} != declared:
        raise ValueError("BrowserGym protocol phases must schedule every declared task template")
    return tuple(phases)


@dataclass(frozen=True)
class BrowserGymProtocol:
    """A local task and policy design with predeclared seed-disjoint phases."""

    name: str
    plan_id: str
    baseline: str
    tasks: tuple[_GymCase, ...]
    phases: tuple[tuple[str, tuple[int, ...]], ...]
    _variants_json: str
    seeds_per_block: int | None = None
    phase_tasks: tuple[tuple[str, tuple[str, ...]], ...] | None = None

    @classmethod
    def load(cls, path: Path):
        """Load a declarative BrowserGym protocol from local JSON."""
        return cls.from_dict(_read_json(path))

    @classmethod
    def from_dict(cls, data):
        """Validate each phase or study block using the regular BrowserGym bounds."""
        version = data.get("schema_version") if isinstance(data, dict) else None
        fields = {"schema_version", "name", "plan_id", "baseline", "tasks", "seeds", "variants"}
        if version in (_BLOCK_VERSION, _PHASE_TASK_VERSION):
            fields.add("seeds_per_block")
        if version == _PHASE_TASK_VERSION:
            fields.add("phase_tasks")
        _fields(
            data,
            fields,
            "BrowserGym protocol",
        )
        if type(version) is not int or version not in (
            _VERSION,
            _BLOCK_VERSION,
            _PHASE_TASK_VERSION,
        ):
            raise ValueError("Unsupported BrowserGym protocol schema version")
        templates = _templates(data["tasks"])
        declared_tasks = {task.task_id for task in templates}
        variants = data["variants"]
        if not isinstance(variants, dict):
            raise ValueError("BrowserGym protocol variants must define shared task overrides")
        for variant in variants.values():
            _fields(variant, {"tasks"}, "BrowserGym protocol variant")
            if version == _PHASE_TASK_VERSION and (
                not isinstance(variant["tasks"], dict) or variant["tasks"].keys() - declared_tasks
            ):
                raise ValueError("BrowserGym protocol overrides must reference declared tasks")
        protocol = cls(
            _name(data["name"], "BrowserGym protocol name"),
            _digest(data["plan_id"], "BrowserGym protocol plan checksum"),
            _name(data["baseline"], "BrowserGym protocol baseline"),
            templates,
            _phase_seeds(data["seeds"]),
            json_text(variants),
            (
                _bounded_int(data["seeds_per_block"], 1, _MAX_CASES, "BrowserGym seeds per block")
                if version in (_BLOCK_VERSION, _PHASE_TASK_VERSION)
                else None
            ),
            (
                _phase_tasks(data["phase_tasks"], templates)
                if version == _PHASE_TASK_VERSION
                else None
            ),
        )
        for phase, _ in protocol.phases:
            protocol.studies(phase)
        return protocol

    @cached_property
    def id(self):
        return fingerprint(self.to_dict())

    def to_dict(self):
        """Return the task templates, seed assignments, and shared policy changes."""
        result = {
            "schema_version": _VERSION,
            "name": self.name,
            "plan_id": self.plan_id,
            "baseline": self.baseline,
            "tasks": [
                {key: value for key, value in case.to_dict().items() if key not in ("id", "seed")}
                for case in self.tasks
            ],
            "seeds": {phase: list(seeds) for phase, seeds in self.phases},
            "variants": load_json(self._variants_json),
        }
        if self.seeds_per_block is not None:
            result.update(schema_version=_BLOCK_VERSION, seeds_per_block=self.seeds_per_block)
        if self.phase_tasks is not None:
            result.update(
                schema_version=_PHASE_TASK_VERSION,
                phase_tasks={phase: list(tasks) for phase, tasks in self.phase_tasks},
            )
        return result

    def task_ids(self, phase: str) -> tuple[str, ...]:
        """Return the task identities in their predeclared order for one phase."""
        if phase not in BROWSERGYM_PROTOCOL_PHASES:
            raise ValueError("Choose the BrowserGym protocol development or evaluation phase")
        if self.phase_tasks is None:
            return tuple(case.task_id for case in self.tasks)
        return dict(self.phase_tasks)[phase]

    def task_split(self) -> dict:
        """Describe the task families common to both phases and exclusive to either phase."""
        development, evaluation = (self.task_ids(phase) for phase in BROWSERGYM_PROTOCOL_PHASES)
        return {
            "development": list(development),
            "evaluation": list(evaluation),
            "shared": [task for task in evaluation if task in development],
            "development_only": [task for task in development if task not in evaluation],
            "evaluation_only": [task for task in evaluation if task not in development],
        }

    def _seed_blocks(self, phase):
        phases = dict(self.phases)
        if not isinstance(phase, str) or phase not in phases:
            raise ValueError("Choose the BrowserGym protocol development or evaluation phase")
        seeds = phases[phase]
        size = self.seeds_per_block or len(seeds)
        return tuple(seeds[start : start + size] for start in range(0, len(seeds), size))

    def studies(self, phase: str) -> tuple[BrowserGymStudy, ...]:
        """Compile each seed block of a phase into a bounded resumable study."""
        return tuple(
            self._compile_study(phase, seeds, block)
            for block, seeds in enumerate(self._seed_blocks(phase))
        )

    def study(self, phase: str, *, block: int | None = None) -> BrowserGymStudy:
        """Compile a single phase or select one zero-based block from it."""
        groups = self._seed_blocks(phase)
        if block is None:
            if len(groups) != 1:
                raise ValueError("BrowserGym protocol phase requires a block index")
            block = 0
        if type(block) is not int or not 0 <= block < len(groups):
            raise ValueError(f"BrowserGym protocol block must be from 0 to {len(groups) - 1}")
        return self._compile_study(phase, groups[block], block)

    def _compile_study(self, phase, seeds, block):
        selected = self.task_ids(phase)
        templates = {case.task_id: (index, case) for index, case in enumerate(self.tasks, start=1)}
        ordered = tuple(templates[task_id] for task_id in selected)
        cases = tuple(
            replace(case, case_id=f"case-{index}-seed-{seed}", seed=seed)
            for seed in seeds
            for index, case in ordered
        )
        cohort = BrowserGymSuite(self.plan_id, cases)
        suffix = "" if self.seeds_per_block is None else f"-block-{block}"
        variants = load_json(self._variants_json)
        if self.phase_tasks is not None:
            variants = {
                arm: {
                    "tasks": {
                        task: patch for task, patch in variant["tasks"].items() if task in selected
                    }
                }
                for arm, variant in variants.items()
            }
        return BrowserGymStudy.from_dict(
            {
                "schema_version": 1,
                "name": f"protocol-{self.id[:32]}-{phase}{suffix}",
                "baseline": self.baseline,
                "cohort": cohort.to_dict(),
                "variants": variants,
            }
        )
