"""Converge verified BrowserGym trace fragments in the sealed suite order."""

from collections.abc import Iterable
from dataclasses import replace

from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    BrowserGymTrace,
    _identity,
    _Images,
    _validated_evidence,
    _verify_trace,
)
from .browsergym_suite import _MAX_CASES, BrowserGymSuite
from .model import json_text

_MAX_FRAGMENTS = 2 * _MAX_CASES


def _require_suite_subset(suite, trace):
    if trace.suite.plan_id != suite.plan_id:
        raise ValueError("BrowserGym trace fragment has a different sealed plan")
    included = {case.case_id for case in trace.suite.cases}
    if trace.suite.cases != tuple(case for case in suite.cases if case.case_id in included):
        raise ValueError(
            "BrowserGym trace fragment differs from the declared case order or contract"
        )


def merge_browsergym_traces(
    suite: BrowserGymSuite, traces: Iterable[BrowserGymTrace], *, allow_partial=False
) -> BrowserGymTrace:
    """Assemble compatible trace fragments into a canonical BrowserGym trace.

    Args:
        suite: Original sealed suite used to dispatch all cases.
        traces: Portable trace fragments produced under the same runtime.
        allow_partial: Allow a verified ordered subset of the original suite.

    Returns:
        A verified native trace with each case and referenced PNG recorded once.

    Raises:
        ValueError: A fragment is missing, incompatible, or conflicts with another fragment.
    """
    if not isinstance(suite, BrowserGymSuite) or type(allow_partial) is not bool:
        raise ValueError("BrowserGym trace merge requires a suite and a boolean partial option")
    suite = BrowserGymSuite.from_dict(suite.to_dict())
    reference, runtime = None, None
    records, images, evidence_bytes = {}, _Images(), 0
    for count, trace in enumerate(traces, 1):
        if count > _MAX_FRAGMENTS or not isinstance(trace, BrowserGymTrace):
            raise ValueError("BrowserGym trace merge has too many fragments or an invalid trace")
        verified = _validated_evidence(trace)
        _require_suite_subset(suite, verified)
        report = verified.to_dict()
        if reference is None:
            reference, runtime = verified, report["runtime"]
        elif (
            verified.dataset.id != reference.dataset.id
            or verified.plan.id != reference.plan.id
            or report["runtime"] != runtime
        ):
            raise ValueError(
                "BrowserGym fragments must share the dataset, fixture plan, and runtime"
            )
        for row in report["cases"]:
            case_id = row["id"]
            canonical = json_text(row)
            if case_id in records:
                if json_text(records[case_id]) != canonical:
                    raise ValueError(f"BrowserGym trace fragments conflict for case {case_id!r}")
                continue
            evidence_bytes += len(canonical)
            if evidence_bytes > _MAX_ARCHIVE_BYTES:
                raise ValueError("BrowserGym merged case evidence exceeds its byte budget")
            records[case_id] = row
        for digest, body in verified._images:
            images.add(digest, body)
    if reference is None:
        raise ValueError("BrowserGym trace merge requires at least one fragment")
    if not allow_partial and len(records) != len(suite.cases):
        raise ValueError("BrowserGym trace fragments do not cover every planned case")
    target = replace(suite, cases=tuple(case for case in suite.cases if case.case_id in records))
    report = _identity(
        reference.dataset,
        reference.plan,
        target,
        runtime,
        [records[case.case_id] for case in target.cases],
    )
    return _verify_trace(reference.dataset, reference.plan, target, report, images)
