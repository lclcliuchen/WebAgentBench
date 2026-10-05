"""Dependency validation and verified readiness for local browser studies."""

import re
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush

from .browser_report import _case_result, _score
from .model import _fields, fingerprint

_VARIANT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def _variant(name):
    if not isinstance(name, str) or not _VARIANT.fullmatch(name):
        raise ValueError("Variant names must be letter-led identifiers up to 64 characters")
    return name


def _seed(value):
    if type(value) is not int or not 0 <= value < 2**32:
        raise ValueError("Study seeds must be integers between 0 and 4294967295")
    return value


def _key_order(key):
    return key[1], key[0]


@dataclass(frozen=True)
class BrowserStudyDependency:
    """A required outcome of another variant and seed in the study."""

    variant: str
    seed: int
    requires: str

    def __post_init__(self):
        _variant(self.variant)
        _seed(self.seed)
        if self.requires not in ("completed", "passed"):
            raise ValueError("Study dependency requires must be completed or passed")

    @property
    def key(self):
        return self.variant, self.seed

    @classmethod
    def from_dict(cls, data):
        _fields(data, {"variant", "seed", "requires"}, "Study dependency")
        return cls(data["variant"], data["seed"], data["requires"])

    def to_dict(self):
        return {"variant": self.variant, "seed": self.seed, "requires": self.requires}


def _canonical_dependencies(items, maximum):
    if not isinstance(items, (tuple, list)) or len(items) > maximum:
        raise ValueError(f"Study dependencies must contain at most {maximum} entries")
    dependencies = {}
    for item in items:
        if not isinstance(item, BrowserStudyDependency):
            raise ValueError("Study dependencies must be BrowserStudyDependency objects")
        if item.key in dependencies:
            raise ValueError(f"Duplicate study dependency {item.variant!r}/{item.seed}")
        dependencies[item.key] = item
    return tuple(dependencies[key] for key in sorted(dependencies, key=_key_order))


def _parse_dependencies(fields, *, maximum):
    if not isinstance(fields, list) or len(fields) > maximum:
        raise ValueError(f"Study depends_on must be a list of at most {maximum} entries")
    return _canonical_dependencies(
        [BrowserStudyDependency.from_dict(item) for item in fields], maximum
    )


def _execution_order(members):
    known = {member.key: member for member in members}
    graph = TopologicalSorter()
    for member in members:
        predecessor_keys = []
        for edge in member.depends_on:
            if edge.key == member.key:
                raise ValueError(f"Study run {member.variant!r}/{member.seed} depends on itself")
            if edge.key not in known:
                raise ValueError(f"Unknown study dependency {edge.variant!r}/{edge.seed}")
            predecessor_keys.append(edge.key)
        graph.add(member.key, *predecessor_keys)
    try:
        graph.prepare()
    except CycleError as error:
        cycle = " -> ".join(f"{variant}/{seed}" for variant, seed in error.args[1])
        raise ValueError(f"Study dependencies contain a cycle: {cycle}") from error

    ready, ordered = [], []
    for key in graph.get_ready():
        heappush(ready, _key_order(key))
    while ready:
        seed, variant = heappop(ready)
        key = variant, seed
        ordered.append(known[key])
        graph.done(key)
        for unlocked in graph.get_ready():
            heappush(ready, _key_order(unlocked))
    return tuple(ordered)


def _partition_members(members, count):
    """Assign complete dependency components, balancing planned case counts."""
    if count == 1:
        return (members,)
    neighbors = {member.key: set() for member in members}
    for member in members:
        for dependency in member.depends_on:
            neighbors[member.key].add(dependency.key)
            neighbors[dependency.key].add(member.key)
    ordered = {member.key: index for index, member in enumerate(members)}
    unseen = set(neighbors)
    components = []
    for key in ordered:
        if key not in unseen:
            continue
        pending = [key]
        unseen.remove(key)
        indices = []
        while pending:
            current = pending.pop()
            indices.append(ordered[current])
            adjacent = neighbors[current] & unseen
            unseen.difference_update(adjacent)
            pending.extend(adjacent)
        indices.sort()
        weight = sum(len(members[index].plan.tasks) for index in indices)
        components.append((-weight, indices))
    loads, partitions = [], [[] for _ in range(count)]
    for index in range(count):
        heappush(loads, (0, index))
    for weight, indices in sorted(components):
        load, partition = heappop(loads)
        partitions[partition].extend(indices)
        heappush(loads, (load - weight, partition))
    return tuple(tuple(members[index] for index in sorted(partition)) for partition in partitions)


@dataclass(frozen=True)
class _MemberResult:
    prepared: bool
    attempted: int = 0
    passed: int = 0
    complete_run_id: str | None = None

    @classmethod
    def for_trace(cls, member, prepared, trace):
        if trace is None or len(trace.outcomes) != len(member.plan.tasks):
            return cls(prepared, 0 if trace is None else len(trace.outcomes))
        cases = {case.id: case for case in member.dataset.cases}
        passed = sum(
            _score(_case_result(cases[task.case_id], task, outcome)) == "passed"
            for task, outcome in zip(member.plan.tasks, trace.outcomes, strict=True)
        )
        return cls(prepared, len(trace.outcomes), passed, trace.to_dict()["run_id"])


def _gate_definition(study_id, member, edges):
    predecessors = [
        {key: value for key, value in edge.items() if key != "status"} for edge in edges
    ]
    return {
        "gate_id": fingerprint(
            {
                "study_id": study_id,
                "member_id": member.id,
                "predecessors": predecessors,
            }
        ),
        "predecessors": predecessors,
    }


def _readiness(study_id, member, facts, settled, saved_gate):
    edges = []
    for requirement in member.depends_on:
        predecessor, predecessor_facts, predecessor_status = settled[requirement.key]
        if predecessor_status["state"] == "blocked":
            status = "blocked"
        elif predecessor_facts.complete_run_id is None:
            status = "waiting"
        elif requirement.requires == "passed" and predecessor_facts.passed != len(
            predecessor.plan.tasks
        ):
            status = "unmet"
        else:
            status = "met"
        edges.append(
            {
                **requirement.to_dict(),
                "status": status,
                "member_id": predecessor.id,
                "run_id": predecessor_facts.complete_run_id,
            }
        )
    states = {edge["status"] for edge in edges}
    possible_gate = (
        _gate_definition(study_id, member, edges) if edges and states == {"met"} else None
    )
    if saved_gate is not None and saved_gate != possible_gate:
        raise ValueError(
            f"Verified predecessor outcomes changed for {member.variant!r}/{member.seed}"
        )
    if edges and facts.attempted and saved_gate is None:
        raise ValueError(
            f"Study run {member.variant!r}/{member.seed} has outcomes without a dependency gate"
        )

    if facts.complete_run_id is not None:
        state = "completed"
    elif states & {"blocked", "unmet"}:
        state = "blocked"
    elif "waiting" in states:
        state = "waiting"
    else:
        state = "ready" if facts.prepared else "unprepared"
    return {
        "state": state,
        "depends_on": edges,
        "gate_id": saved_gate["gate_id"] if saved_gate is not None else None,
    }, possible_gate


def _graph_schedules(study_id, members, facts, gates):
    settled, schedules = {}, {}
    for member_id, member in members.items():
        observed = facts[member_id]
        schedule, gate = _readiness(study_id, member, observed, settled, gates.get(member_id))
        settled[member.key] = member, observed, schedule
        schedules[member_id] = schedule, gate
    return schedules
