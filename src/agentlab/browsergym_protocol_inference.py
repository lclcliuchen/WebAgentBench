"""Compare paired policy outcomes across an entire sealed BrowserGym phase."""

from collections import Counter

from .browser_study_analysis import _confidence
from .browsergym import _reset_id
from .browsergym_inference import _PAIRED_METHOD, _arm_comparisons, _cohort
from .browsergym_protocol import BrowserGymProtocol
from .browsergym_protocol_audit import (
    _checked_block,
    _index,
    _phase,
    _phase_blocks,
    _PhaseSource,
)
from .browsergym_study import _recorded_cases
from .model import fingerprint, json_text

_FORMAT = "agentlab.browsergym-protocol-inference.v1"


def _development_matches(study, records, by_reset):
    matches = {}
    for case, arms in _recorded_cases(study, records):
        reused = {}
        for arm, row in arms.items():
            seeds = by_reset.get((case.task_id, _reset_id(row["reset"])))
            if seeds:
                reused[arm] = sorted(seeds)
        matches[case.case_id] = reused
    return matches


def _block_rows(study, source, phase, block, by_reset, novel_only):
    study, trace, records, runtime = _checked_block(study, source, f"{phase} block {block}")
    observed = _cohort(study, trace, records)
    reused = _development_matches(study, records, by_reset) if by_reset is not None else {}
    for row in observed:
        row["block"] = block
        row["development_matches"] = reused.get(row["case_id"])
        row["exclusion"] = None
        if row["reset_mismatches"]:
            row["exclusion"] = "arm_reset_changed"
        elif novel_only and row["development_matches"]:
            row["exclusion"] = "development_reset_reused"
    receipt = {"block": block, "study_id": study.id, "trace_id": trace.id, "cases": len(observed)}
    return observed, receipt, runtime


def analyze_browsergym_protocol_phase(
    protocol: BrowserGymProtocol,
    phase: str,
    source: _PhaseSource,
    *,
    development: _PhaseSource | None = None,
    novel_only=False,
    confidence=0.95,
    details=False,
) -> dict:
    """Measure a common reset cohort across all blocks, optionally excluding reused states."""
    if (
        not isinstance(protocol, BrowserGymProtocol)
        or type(details) is not bool
        or type(novel_only) is not bool
    ):
        raise ValueError("BrowserGym protocol inference requires a protocol and boolean options")
    if (development is not None and phase != "evaluation") or (novel_only and development is None):
        raise ValueError(
            "BrowserGym development reset checks require evaluation and development archives"
        )
    confidence = _confidence(confidence)
    protocol = BrowserGymProtocol.from_dict(protocol.to_dict())
    sources = _phase_blocks(protocol, phase, source)
    development_summary = by_reset = runtime = None
    if development is not None:
        development_summary, development_rows, runtime = _phase(
            protocol, "development", development
        )
        by_reset = _index(development_rows)

    rows, blocks = [], []
    for index, (study, archive) in enumerate(sources):
        observed, receipt, actual = _block_rows(study, archive, phase, index, by_reset, novel_only)
        if runtime is not None and runtime != actual:
            raise ValueError("BrowserGym protocol inference requires matching native runtimes")
        runtime = actual
        rows.extend(observed)
        blocks.append(receipt)

    common = [row for row in rows if row["exclusion"] is None]
    excluded = Counter(row["exclusion"] for row in rows if row["exclusion"] is not None)
    assessed = development is not None
    report = {
        "format": _FORMAT,
        "protocol_id": protocol.id,
        "phase": phase,
        "baseline": protocol.baseline,
        "blocks": blocks,
        "development": development_summary,
        "runtime": runtime,
        "novel_only": novel_only,
        "confidence": confidence,
        "details": details,
        "method": {
            **_PAIRED_METHOD,
            "development_novelty": "task_and_semantic_reset_in_development",
        },
        "coverage": {
            "planned_cases": len(rows),
            "matched_cases": len(common),
            "matched_seeds": len({row["seed"] for row in common}),
            "exclusion_reasons": dict(sorted(excluded.items())),
            "cases_with_development_match": (
                sum(bool(row["development_matches"]) for row in rows) if assessed else None
            ),
        },
        "comparisons": _arm_comparisons(
            common, protocol.baseline, protocol.to_dict()["variants"], confidence
        ),
    }
    if details:
        report["cases"] = rows
    return {**report, "analysis_id": fingerprint(report)}


def verify_browsergym_protocol_inference(
    protocol: BrowserGymProtocol,
    source: _PhaseSource,
    report: dict,
    *,
    development: _PhaseSource | None = None,
) -> dict:
    """Recompute the phase inference with the original block and novelty selections."""
    if (
        not isinstance(report, dict)
        or report.get("format") != _FORMAT
        or not {"phase", "novel_only", "confidence", "details"} <= report.keys()
    ):
        raise ValueError("Expected BrowserGym protocol inference with its original options")
    actual = analyze_browsergym_protocol_phase(
        protocol,
        report["phase"],
        source,
        development=development,
        novel_only=report["novel_only"],
        confidence=report["confidence"],
        details=report["details"],
    )
    if json_text(actual) != json_text(report):
        raise ValueError("BrowserGym protocol inference differs from recomputed evidence")
    return {
        key: actual[key] for key in ("analysis_id", "protocol_id", "phase", "blocks", "coverage")
    }
