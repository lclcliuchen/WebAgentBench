"""Compile repeatable official MiniWoB seed cohorts from normal suites."""

from collections import defaultdict
from collections.abc import Iterable
from itertools import islice

from ._miniwob_tasks import MINIWOB_REVISION
from .miniwob import _MANIFEST_BYTES, _MAX_CASES, MiniWoBSuite, _validate_seed
from .model import fingerprint, json_text

_AUDIT_FORMAT = "webagentbench.miniwob-cohort-audit.v1"


def _cohort_seeds(seeds, capacity):
    try:
        iterator = iter(seeds)
    except TypeError as error:
        raise ValueError("A MiniWoB cohort requires a sequence of seeds") from error
    selected = tuple(islice(iterator, capacity + 1))
    if not selected:
        raise ValueError("A MiniWoB cohort requires at least one seed")
    if len(selected) > capacity:
        raise ValueError(f"The MiniWoB template can expand to at most {capacity} seeds")
    for seed in selected:
        _validate_seed(seed)
    if len(set(selected)) != len(selected):
        raise ValueError("MiniWoB cohort seeds must be distinct")
    return sorted(selected)


def compile_miniwob_cohort(
    template: MiniWoBSuite, seeds: Iterable[int], *, name: str | None = None
) -> MiniWoBSuite:
    """Expand a validated case template across a bounded set of exact seeds.

    Args:
        template: Existing suite defining case IDs, policies, and task budgets.
        seeds: Distinct numeric seeds to use for each template case.
        name: Optional suite name for the resulting cohort.

    Returns:
        A standard suite whose case IDs append each seed to the template case ID.

    Raises:
        ValueError: The input or resulting suite violates a MiniWoB suite bound.
    """
    if not isinstance(template, MiniWoBSuite):
        raise ValueError("A MiniWoB cohort requires a valid suite template")
    validated = MiniWoBSuite.from_dict(template.to_dict())
    selected = _cohort_seeds(seeds, _MAX_CASES // len(validated.cases))
    document = validated.to_dict()
    if name is not None:
        document["name"] = name
    document["cases"] = [
        {**case, "id": f"{case['id']}-{seed}", "seed": seed}
        for case in document["cases"]
        for seed in selected
    ]
    result = MiniWoBSuite.from_dict(document)
    if len(json_text(result.to_dict())) + 1 > _MANIFEST_BYTES:
        raise ValueError("MiniWoB cohort exceeds the suite manifest byte budget")
    return result


def verify_miniwob_cohort(
    template: MiniWoBSuite,
    cohort: MiniWoBSuite,
    seeds: Iterable[int],
    *,
    name: str | None = None,
) -> dict:
    """Verify an expanded suite against its original template and seed selection.

    Args:
        template: Original validated case template.
        cohort: Expanded suite to check.
        seeds: Original seed selection for the cohort.
        name: Suite name override used during the expansion.

    Returns:
        The verified suite identifiers and the seed and task coverage.

    Raises:
        ValueError: The expanded suite differs from its template and selected seeds.
    """
    if not isinstance(cohort, MiniWoBSuite):
        raise ValueError("Expected an expanded MiniWoB suite")
    expected = compile_miniwob_cohort(template, seeds, name=name)
    if MiniWoBSuite.from_dict(cohort.to_dict()) != expected:
        raise ValueError("MiniWoB cohort differs from its template and seed selection")
    return {
        "template_suite_id": MiniWoBSuite.from_dict(template.to_dict()).id,
        "cohort_suite_id": expected.id,
        "seeds": sorted({case.seed for case in expected.cases}),
        "task_families": len({case.task for case in expected.cases}),
        "cases": len(expected.cases),
    }


def _cohort_inventory(suite):
    indices = defaultdict(lambda: defaultdict(list))
    for case in suite.cases:
        indices[case.task][case.seed].append(case.identifier)
    info = {
        "suite_id": suite.id,
        "cases": len(suite.cases),
        "fixture_set_id": fingerprint(suite.assets),
        "task_families": len(indices),
        "task_seed_pairs": sum(len(seeds) for seeds in indices.values()),
        "seed_values": sorted({case.seed for case in suite.cases}),
    }
    return indices, info


def audit_miniwob_cohorts(
    development: MiniWoBSuite, evaluation: MiniWoBSuite, *, details=False
) -> dict:
    """Report overlapping task and seed assignments in planned MiniWoB cohorts.

    Args:
        development: Suite used for policy development and initial measurements.
        evaluation: Planned evaluation suite.
        details: Include both lists of case IDs for each shared task and seed.

    Returns:
        A reproducible audit of planned overlap and held-out task and seed coverage.

    Raises:
        ValueError: An input suite or detail selection is invalid.
    """
    if not isinstance(development, MiniWoBSuite) or not isinstance(evaluation, MiniWoBSuite):
        raise ValueError("MiniWoB cohort audit requires two planned suites")
    if type(details) is not bool:
        raise ValueError("MiniWoB cohort audit details must be boolean")
    earlier, dev_info = _cohort_inventory(MiniWoBSuite.from_dict(development.to_dict()))
    later, eval_info = _cohort_inventory(MiniWoBSuite.from_dict(evaluation.to_dict()))
    tasks, shared = {}, []
    for task in sorted(earlier.keys() | later.keys()):
        first, second = earlier.get(task, {}), later.get(task, {})
        overlap = sorted(first.keys() & second.keys())
        tasks[task] = {
            "development_seeds": sorted(first),
            "evaluation_seeds": sorted(second),
            "shared_seeds": overlap,
            "evaluation_only_seeds": sorted(second.keys() - first.keys()),
            "evaluation_cases_with_shared_seed": sum(len(second[seed]) for seed in overlap),
        }
        shared.extend(
            {
                "task": task,
                "seed": seed,
                "development_case_ids": first[seed],
                "evaluation_case_ids": second[seed],
            }
            for seed in overlap
        )
    report = {
        "format": _AUDIT_FORMAT,
        "miniwob_revision": MINIWOB_REVISION,
        "development": dev_info,
        "evaluation": eval_info,
        "coverage": {
            "shared_task_families": sorted(earlier.keys() & later.keys()),
            "evaluation_only_task_families": sorted(later.keys() - earlier.keys()),
            "shared_seed_values": sorted(
                set(dev_info["seed_values"]) & set(eval_info["seed_values"])
            ),
            "shared_task_seed_pairs": len(shared),
            "evaluation_only_task_seed_pairs": eval_info["task_seed_pairs"] - len(shared),
            "evaluation_cases_with_shared_task_seed": sum(
                len(pair["evaluation_case_ids"]) for pair in shared
            ),
        },
        "tasks": tasks,
        "details": details,
    }
    if details:
        report["shared_task_seeds"] = shared
    return {**report, "audit_id": fingerprint(report)}


def verify_miniwob_cohort_audit(
    development: MiniWoBSuite, evaluation: MiniWoBSuite, report: dict
) -> dict:
    """Recompute a saved MiniWoB overlap audit against its planned suites.

    Args:
        development: Original development suite.
        evaluation: Original evaluation suite.
        report: Previously recorded overlap audit.

    Returns:
        Verified suite identities and the number of shared task and seed pairs.

    Raises:
        ValueError: The audit differs from its original suite plans.
    """
    if (
        not isinstance(report, dict)
        or report.get("format") != _AUDIT_FORMAT
        or type(report.get("details")) is not bool
    ):
        raise ValueError("Expected a MiniWoB cohort audit with its original options")
    actual = audit_miniwob_cohorts(development, evaluation, details=report["details"])
    if json_text(report) != json_text(actual):
        raise ValueError("MiniWoB cohort audit differs from the verified suite plans")
    return {
        "audit_id": actual["audit_id"],
        "development_suite_id": actual["development"]["suite_id"],
        "evaluation_suite_id": actual["evaluation"]["suite_id"],
        "shared_task_seed_pairs": actual["coverage"]["shared_task_seed_pairs"],
    }
