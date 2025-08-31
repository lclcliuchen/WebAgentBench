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
