"""Audit observed reset reuse across two sealed BrowserGym protocol phases."""

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from .browsergym import BrowserGymTrace, _reset_id
from .browsergym_protocol import BROWSERGYM_PROTOCOL_PHASES, BrowserGymProtocol
from .browsergym_study import _checked_study_source, _recorded_cases
from .model import fingerprint, json_text

_FORMAT = "webagentbench.browsergym-protocol-audit.v1"
_BLOCK_FORMAT = "webagentbench.browsergym-protocol-audit.v2"
_TASK_FORMAT = "webagentbench.browsergym-protocol-audit.v3"
_PhaseSource = BrowserGymTrace | Path | Sequence[BrowserGymTrace | Path]


def _checked_block(study, trace, label):
    try:
        if isinstance(trace, Path):
            trace = BrowserGymTrace.load(trace)
        return _checked_study_source(study, trace)
    except (OSError, ValueError) as error:
        raise ValueError(f"BrowserGym protocol {label} trace is invalid: {error}") from error


def _block(study, trace, label):
    study, archive, records, runtime = _checked_block(study, trace, label)
    rows = [
        {
            "case_id": case.case_id,
            "task_id": case.task_id,
            "seed": case.seed,
            "reset_ids": {arm: _reset_id(row["reset"]) for arm, row in observed.items()},
        }
        for case, observed in _recorded_cases(study, records)
    ]
    summary = {
        "study_id": study.id,
        "trace_id": archive.id,
        "seeds": sorted({row["seed"] for row in rows}),
        "cases": len(rows),
        "scheduled_cases": len(archive.suite.cases),
        "cases_with_reset_disagreement": sum(
            len(set(row["reset_ids"].values())) > 1 for row in rows
        ),
    }
    return summary, rows, runtime


def _phase_blocks(protocol, phase, source):
    blocks = protocol.studies(phase)
    traces = (source,) if isinstance(source, (BrowserGymTrace, Path)) else source
    if not isinstance(traces, Sequence) or len(traces) != len(blocks):
        raise ValueError(f"BrowserGym protocol requires all {len(blocks)} {phase} block archives")
    return zip(blocks, traces, strict=True)


def _phase(protocol, phase, source):
    blocks = _phase_blocks(protocol, phase, source)
    if protocol.seeds_per_block is None:
        study, trace = next(blocks)
        return _block(study, trace, phase)

    summaries, rows = [], []
    runtime = None
    for index, (study, trace) in enumerate(blocks):
        summary, observed, actual = _block(study, trace, f"{phase} block {index}")
        if runtime is not None and runtime != actual:
            raise ValueError("BrowserGym protocol audit requires matching native runtimes")
        runtime = actual
        summaries.append({"block": index, **summary})
        rows.extend({"block": index, **row} for row in observed)
    return (
        {
            "blocks": summaries,
            "seeds": sorted({row["seed"] for row in rows}),
            "cases": len(rows),
            "scheduled_cases": sum(summary["scheduled_cases"] for summary in summaries),
            "cases_with_reset_disagreement": sum(
                summary["cases_with_reset_disagreement"] for summary in summaries
            ),
        },
        rows,
        runtime,
    )


def _index(rows):
    seeds = defaultdict(set)
    for row in rows:
        for reset in row["reset_ids"].values():
            seeds[row["task_id"], reset].add(row["seed"])
    return seeds


def audit_browsergym_protocol(
    protocol: BrowserGymProtocol,
    development: _PhaseSource,
    evaluation: _PhaseSource,
    *,
    details=False,
) -> dict:
    """Verify both phases and measure repeated typed DOM and accessibility resets.

    Args:
        protocol: Predeclared task templates and phase seed assignments.
        development: Complete development trace or ordered block traces or archive paths.
        evaluation: Complete evaluation trace or ordered block traces or archive paths.
        details: Include each case's semantic reset identities and matching seeds.

    Returns:
        A reproducible overlap report bound to both verified traces.

    Raises:
        ValueError: A trace changes the protocol binding or common pinned runtime.
    """
    if not isinstance(protocol, BrowserGymProtocol) or type(details) is not bool:
        raise ValueError(
            "BrowserGym protocol audit requires a protocol and a boolean details option"
        )
    protocol = BrowserGymProtocol.from_dict(protocol.to_dict())
    summaries, rows, runtimes = {}, {}, {}
    for phase, trace in zip(BROWSERGYM_PROTOCOL_PHASES, (development, evaluation), strict=True):
        summaries[phase], rows[phase], runtimes[phase] = _phase(protocol, phase, trace)
    if runtimes["development"] != runtimes["evaluation"]:
        raise ValueError("BrowserGym protocol audit requires matching native runtimes")

    training = _index(rows["development"])
    testing = _index(rows["evaluation"])
    for row in rows["evaluation"]:
        row["development_matches"] = {}
        row["other_evaluation_seeds"] = {}
        for arm, reset in row["reset_ids"].items():
            key = row["task_id"], reset
            previous = training.get(key)
            other = testing[key] - {row["seed"]}
            if previous:
                row["development_matches"][arm] = sorted(previous)
            if other:
                row["other_evaluation_seeds"][arm] = sorted(other)
    reused = sum(bool(row["development_matches"]) for row in rows["evaluation"])
    repeated = sum(bool(row["other_evaluation_seeds"]) for row in rows["evaluation"])
    report = {
        "format": _FORMAT if protocol.seeds_per_block is None else _BLOCK_FORMAT,
        "protocol_id": protocol.id,
        "details": details,
        "runtime": runtimes["development"],
        "phases": summaries,
        "overlap": {
            "development_task_states": len(training),
            "evaluation_task_states": len(testing),
            "evaluation_cases_with_development_match": reused,
            "evaluation_cases_novel_to_development": len(rows["evaluation"]) - reused,
            "evaluation_cases_repeated_at_other_evaluation_seeds": repeated,
        },
    }
    if protocol.phase_tasks is not None:
        split = protocol.task_split()
        report["format"] = _TASK_FORMAT
        report["task_split"] = split
        for phase, observations in rows.items():
            exclusive = set(split[f"{phase}_only"])
            for row in observations:
                row["task_exposure"] = f"{phase}_only" if row["task_id"] in exclusive else "shared"
        report["overlap"].update(
            evaluation_cases_on_held_out_tasks=sum(
                row["task_exposure"] == "evaluation_only" for row in rows["evaluation"]
            ),
            evaluation_cases_with_new_reset_on_shared_tasks=sum(
                row["task_exposure"] == "shared" and not row["development_matches"]
                for row in rows["evaluation"]
            ),
        )
    if details:
        report["cases"] = rows
    return {**report, "audit_id": fingerprint(report)}


def verify_browsergym_protocol_audit(
    protocol: BrowserGymProtocol,
    development: _PhaseSource,
    evaluation: _PhaseSource,
    report: dict,
) -> dict:
    """Recompute the observed reset overlap from both original phase archives."""
    if (
        not isinstance(report, dict)
        or report.get("format") not in (_FORMAT, _BLOCK_FORMAT, _TASK_FORMAT)
        or "details" not in report
    ):
        raise ValueError("Expected a BrowserGym protocol audit with its original options")
    actual = audit_browsergym_protocol(protocol, development, evaluation, details=report["details"])
    if json_text(actual) != json_text(report):
        raise ValueError("BrowserGym protocol audit differs from recomputed evidence")
    return {
        "audit_id": actual["audit_id"],
        "protocol_id": actual["protocol_id"],
        "trace_ids": {
            phase: (
                summary["trace_id"]
                if "trace_id" in summary
                else [block["trace_id"] for block in summary["blocks"]]
            )
            for phase, summary in actual["phases"].items()
        },
    }
