"""Compare paired policy outcomes across an entire sealed BrowserGym phase."""

from collections import Counter, defaultdict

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

_FORMAT = "webagentbench.browsergym-protocol-inference.v1"
_CLUSTERED_FORMAT = "webagentbench.browsergym-protocol-inference.v2"
_TASK_FORMAT = "webagentbench.browsergym-protocol-inference.v3"
BROWSERGYM_PROTOCOL_CLUSTERS = ("seed", "seed-and-reset")
BROWSERGYM_PROTOCOL_TASK_SCOPES = ("all", "shared", "held-out")


def _seed_groups(rows):
    parents = {row["seed"]: row["seed"] for row in rows}

    def root(seed):
        while parents[seed] != seed:
            seed = parents[seed]
        return seed

    anchors = {}
    for row in rows:
        key = row["task_id"], row["semantic_reset_id"]
        seed = row["seed"]
        left, right = root(anchors.setdefault(key, seed)), root(seed)
        parents[max(left, right)] = min(left, right)
    groups = defaultdict(list)
    for seed in sorted(parents):
        groups[root(seed)].append(seed)
    return tuple(tuple(seeds) for seeds in groups.values())


def _block_rows(study, source, phase, block, by_reset, clustered):
    study, trace, records, runtime = _checked_block(study, source, f"{phase} block {block}")
    observed = _cohort(study, trace, records)
    resets = (
        {
            case.case_id: {arm: _reset_id(row["reset"]) for arm, row in arms.items()}
            for case, arms in _recorded_cases(study, records)
        }
        if by_reset is not None or clustered
        else {}
    )
    for row in observed:
        row["block"] = block
        row["development_matches"] = None
        if by_reset is not None:
            row["development_matches"] = {
                arm: sorted(seeds)
                for arm, reset in resets[row["case_id"]].items()
                if (seeds := by_reset.get((row["task_id"], reset)))
            }
        if clustered:
            row["semantic_reset_id"] = resets[row["case_id"]][study.baseline]
        row["exclusion"] = "arm_reset_changed" if row["reset_mismatches"] else None
    receipt = {"block": block, "study_id": study.id, "trace_id": trace.id, "cases": len(observed)}
    return observed, receipt, runtime


def analyze_browsergym_protocol_phase(
    protocol: BrowserGymProtocol,
    phase: str,
    source: _PhaseSource,
    *,
    development: _PhaseSource | None = None,
    novel_only=False,
    task_scope="all",
    cluster="seed",
    confidence=0.95,
    details=False,
) -> dict:
    """Measure paired outcomes across planned tasks and verified resets for the phase."""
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
    if task_scope not in BROWSERGYM_PROTOCOL_TASK_SCOPES:
        raise ValueError("BrowserGym protocol task scope must be 'all', 'shared', or 'held-out'")
    if task_scope != "all" and phase != "evaluation":
        raise ValueError("BrowserGym shared and held-out task scopes require an evaluation phase")
    if not isinstance(cluster, str) or cluster not in BROWSERGYM_PROTOCOL_CLUSTERS:
        raise ValueError("BrowserGym protocol inference cluster must be 'seed' or 'seed-and-reset'")
    clustered = cluster == "seed-and-reset"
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
        observed, receipt, actual = _block_rows(study, archive, phase, index, by_reset, clustered)
        if runtime is not None and runtime != actual:
            raise ValueError("BrowserGym protocol inference requires matching native runtimes")
        runtime = actual
        rows.extend(observed)
        blocks.append(receipt)

    split = (
        protocol.task_split() if protocol.phase_tasks is not None or task_scope != "all" else None
    )
    exclusive = set(split[f"{phase}_only"]) if split is not None else set()
    required = {"all": None, "shared": "shared", "held-out": "evaluation_only"}[task_scope]
    for row in rows:
        if split is not None:
            row["task_exposure"] = f"{phase}_only" if row["task_id"] in exclusive else "shared"
        if row["exclusion"] is not None:
            continue
        if required is not None and row["task_exposure"] != required:
            row["exclusion"] = "task_outside_selected_scope"
        elif novel_only and row["development_matches"]:
            row["exclusion"] = "development_reset_reused"

    common = [row for row in rows if row["exclusion"] is None]
    excluded = Counter(row["exclusion"] for row in rows if row["exclusion"] is not None)
    assessed = development is not None
    seed_groups = _seed_groups(common) if clustered else None
    report = {
        "format": _CLUSTERED_FORMAT if clustered else _FORMAT,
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
            common, protocol.baseline, protocol.to_dict()["variants"], confidence, seed_groups
        ),
    }
    if clustered:
        report["cluster"] = cluster
        report["seed_clusters"] = [list(seeds) for seeds in seed_groups]
        report["coverage"]["matched_clusters"] = len(seed_groups)
        report["method"].update(
            effect="equal_weight_mean_of_paired_cluster_success_differences",
            paired_test="two_sided_exact_cluster_sign_flip",
            assumptions="independent_clusters_and_sign_symmetry_under_the_null",
        )
    if split is not None:
        report.update(format=_TASK_FORMAT, task_scope=task_scope, task_split=split)
        report["coverage"].update(
            planned_task_exposure=dict(
                sorted(Counter(row["task_exposure"] for row in rows).items())
            ),
            matched_task_exposure=dict(
                sorted(Counter(row["task_exposure"] for row in common).items())
            ),
        )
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
        or report.get("format") not in (_FORMAT, _CLUSTERED_FORMAT, _TASK_FORMAT)
        or not {"phase", "novel_only", "confidence", "details"} <= report.keys()
    ):
        raise ValueError("Expected BrowserGym protocol inference with its original options")
    actual = analyze_browsergym_protocol_phase(
        protocol,
        report["phase"],
        source,
        development=development,
        novel_only=report["novel_only"],
        task_scope=report.get("task_scope", "all"),
        cluster=report.get("cluster", "seed"),
        confidence=report["confidence"],
        details=report["details"],
    )
    if json_text(actual) != json_text(report):
        raise ValueError("BrowserGym protocol inference differs from recomputed evidence")
    return {
        key: actual[key] for key in ("analysis_id", "protocol_id", "phase", "blocks", "coverage")
    }
