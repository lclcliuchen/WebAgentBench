"""Compile reproducible development and evaluation cohorts for local BrowserGym tasks."""

from dataclasses import dataclass, replace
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

    @classmethod
    def load(cls, path: Path):
        """Load a declarative BrowserGym protocol from local JSON."""
        return cls.from_dict(_read_json(path))

    @classmethod
    def from_dict(cls, data):
        """Validate each phase or study block using the regular BrowserGym bounds."""
        version = data.get("schema_version") if isinstance(data, dict) else None
        fields = {"schema_version", "name", "plan_id", "baseline", "tasks", "seeds", "variants"}
        if version == _BLOCK_VERSION:
            fields.add("seeds_per_block")
        _fields(
            data,
            fields,
            "BrowserGym protocol",
        )
        if type(version) is not int or version not in (_VERSION, _BLOCK_VERSION):
            raise ValueError("Unsupported BrowserGym protocol schema version")
        variants = data["variants"]
        if not isinstance(variants, dict):
            raise ValueError("BrowserGym protocol variants must define shared task overrides")
        for variant in variants.values():
            _fields(variant, {"tasks"}, "BrowserGym protocol variant")
        protocol = cls(
            _name(data["name"], "BrowserGym protocol name"),
            _digest(data["plan_id"], "BrowserGym protocol plan checksum"),
            _name(data["baseline"], "BrowserGym protocol baseline"),
            _templates(data["tasks"]),
            _phase_seeds(data["seeds"]),
            json_text(variants),
            (
                _bounded_int(data["seeds_per_block"], 1, _MAX_CASES, "BrowserGym seeds per block")
                if version == _BLOCK_VERSION
                else None
            ),
        )
        for phase, _ in protocol.phases:
            protocol.studies(phase)
        return protocol

    @property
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
        return result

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
        cases = tuple(
            replace(case, case_id=f"case-{index}-seed-{seed}", seed=seed)
            for seed in seeds
            for index, case in enumerate(self.tasks, start=1)
        )
        cohort = BrowserGymSuite(self.plan_id, cases)
        suffix = "" if self.seeds_per_block is None else f"-block-{block}"
        return BrowserGymStudy.from_dict(
            {
                "schema_version": 1,
                "name": f"protocol-{self.id[:32]}-{phase}{suffix}",
                "baseline": self.baseline,
                "cohort": cohort.to_dict(),
                "variants": load_json(self._variants_json),
            }
        )
