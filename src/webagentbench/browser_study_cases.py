"""Export case outcomes and diagnostic counts from a verified study snapshot."""

import hashlib
from collections import Counter, defaultdict

from .browser_episode import EpisodeTask
from .browser_report import _case_result, _score
from .browser_study import BrowserStudyStore
from .browser_study_analysis import _MAX_ANALYSIS_BYTES, _source_snapshot
from .browser_study_archive import BrowserStudyArchive
from .browser_study_graph import _seed, _variant
from .model import json_text, load_json

_KIND = "webagentbench.browser-study-cases"
_SCHEMA = 1


def _selected_views(views, variant, seed):
    if variant is not None:
        variant = _variant(variant)
    if seed is not None:
        seed = _seed(seed)
    selected = [
        view
        for (name, value), view in sorted(views.items())
        if (variant is None or name == variant) and (seed is None or value == seed)
    ]
    if not selected:
        raise ValueError("Study case report filters select no members")
    return selected


def _case_row(view, case, identity):
    task = view.tasks.get(case.id)
    outcome = view.outcomes.get(case.id)
    result = _case_result(case, task, outcome)
    grade = _score(result)
    episode = None if outcome is None else outcome.episode
    mode = None
    if task is not None:
        mode = "episode" if isinstance(task, EpisodeTask) else "script"
    return {
        **identity,
        "case_id": case.id,
        "group": case.group,
        "mode": mode,
        "status": result["status"],
        "grade": grade if grade in ("passed", "incorrect", "invalid") else None,
        "error": result.get("error"),
        "stage": result.get("stage"),
        "completed_actions": None if outcome is None else outcome.completed_actions,
        "episode_reason": None if episode is None else episode.reason,
        "episode_reward": None if episode is None else episode.reward,
        "episode_terminated": None if episode is None else episode.terminated,
    }


def _counts(rows):
    statuses = Counter(row["status"] for row in rows)
    grades = Counter(row["grade"] for row in rows if row["grade"] is not None)
    errors = Counter((row["error"], row["stage"]) for row in rows if row["error"] is not None)
    attempts = [row for row in rows if row["completed_actions"] is not None]
    rewards = [row["episode_reward"] for row in rows if row["episode_reward"] is not None]
    return {
        "case_slots": len(rows),
        "planned": len(rows) - statuses["not_planned"],
        "attempted": len(attempts),
        "graded": grades["passed"] + grades["incorrect"],
        "passed": grades["passed"],
        "statuses": dict(sorted(statuses.items())),
        "grades": dict(sorted(grades.items())),
        "errors": [
            {"error": error, "stage": stage, "count": count}
            for (error, stage), count in sorted(errors.items())
        ],
        "completed_actions": sum(row["completed_actions"] for row in attempts),
        "episodes": len(rewards),
        "episode_reward": sum(rewards),
    }


def browser_study_cases(
    source: BrowserStudyStore | BrowserStudyArchive,
    *,
    variant: str | None = None,
    seed: int | None = None,
) -> dict:
    """Build case records and exact counts from a single verified study snapshot.

    Args:
        source: A local study store or a verified portable archive.
        variant: Select one named study variant.
        seed: Select one member seed across the chosen variants.

    Returns:
        A portable report with a source identity, per-case diagnostics and counts.

    Raises:
        ValueError: The snapshot or filters are invalid, or the report exceeds its size limit.
    """
    study, views, report_id, cache_token = _source_snapshot(source)
    if variant is not None:
        variant = _variant(variant)
    if seed is not None:
        seed = _seed(seed)
    cache_key = None
    if cache_token is not None:
        cache_key = (cache_token, variant, seed)
        cached = source.__dict__.get("_case_report_cache", {}).get(cache_key)
        if cached is not None:
            return load_json(cached)
    rows = []
    encoded_rows = 0
    groups = defaultdict(list)
    for view in _selected_views(views, variant, seed):
        member = view.member
        identity = {
            "member_id": member.id,
            "variant": member.variant,
            "seed": member.seed,
            "dataset_id": member.dataset.id,
            "plan_id": member.plan.id,
            "prepared": view.prepared,
            "run_id": view.run_id,
            "browser_version": None if view.trace is None else view.trace.browser_version,
            "timeout_ms": member.timeout_ms,
        }
        for case in member.dataset.cases:
            row = _case_row(view, case, identity)
            encoded_rows += len(json_text(row)) + 1
            if encoded_rows > _MAX_ANALYSIS_BYTES:
                raise ValueError(
                    "Study case report exceeds the size limit; choose a variant or seed"
                )
            rows.append(row)
            groups[(row["variant"], row["dataset_id"], case.group)].append(row)

    result = {
        "kind": _KIND,
        "schema_version": _SCHEMA,
        "study_id": study.id,
        "study_report_id": report_id,
        "filters": {"variant": variant, "seed": seed},
        "totals": _counts(rows),
        "groups": [
            {"variant": name, "dataset_id": dataset, "group": group, "counts": _counts(values)}
            for (name, dataset, group), values in sorted(groups.items())
        ],
        "cases": rows,
    }
    encoded = json_text(result)
    report = {
        **result,
        "case_report_id": hashlib.sha256(encoded.encode("ascii")).hexdigest(),
    }
    encoded_report = json_text(report)
    if len(encoded_report) > _MAX_ANALYSIS_BYTES - 1:
        raise ValueError("Study case report exceeds the size limit; choose a variant or seed")
    if cache_key is not None:
        source.__dict__.setdefault("_case_report_cache", {})[cache_key] = encoded_report
    return report


def verify_browser_study_cases(
    source: BrowserStudyStore | BrowserStudyArchive, report: dict
) -> dict:
    """Recompute a case report from the snapshot it describes.

    Args:
        source: A local study store or a verified portable archive.
        report: The previously exported case report.

    Returns:
        The verified case report, study, and study snapshot identities.

    Raises:
        ValueError: The report or its snapshot differs from verified evidence.
    """
    if not isinstance(report, dict) or report.get("kind") != _KIND:
        raise ValueError("Expected a browser study case report")
    filters = report.get("filters")
    if not isinstance(filters, dict) or filters.keys() != {"variant", "seed"}:
        raise ValueError("Study case report has invalid filters")
    actual = browser_study_cases(source, variant=filters["variant"], seed=filters["seed"])
    if json_text(report) != json_text(actual):
        raise ValueError("Study case report differs from recomputed evidence")
    return {key: actual[key] for key in ("case_report_id", "study_id", "study_report_id")}
