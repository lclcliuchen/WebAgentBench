"""Compile repeatable official MiniWoB seed cohorts from normal suites."""

from collections.abc import Iterable
from itertools import islice

from .miniwob import _MANIFEST_BYTES, _MAX_CASES, MiniWoBSuite, _validate_seed
from .model import json_text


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
