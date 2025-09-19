"""Render official MiniWoB trajectory differences for offline review."""

from hashlib import sha256
from html import escape
from json import dumps
from typing import TextIO

from .browser_html import _write_fields
from .browser_visual_report import _MAX_REPORT_BYTES
from .browsergym_diagnostics_html import (
    _finish_review,
    _label,
    _open_review,
    _review_metrics,
)
from .miniwob import MiniWoBSuite
from .miniwob_diagnostics import diagnose_miniwob_runs
from .model import json_text

DEFAULT_MINIWOB_DIAGNOSTICS_HTML_BYTES = 4 << 20


def _case_id(row, arm):
    outcome = row[arm]
    if outcome is not None:
        return outcome["case_id"]
    return row.get("planned_case_ids", {}).get(arm)


def _case_heading(row):
    if row["exclusion"] is not None:
        return _label(row["exclusion"])
    change = row["first_difference"]
    if change is None:
        return f"{row['common_prefix_steps']} shared actions"
    reason = _label(change["reason"])
    if change["action_index"] is None or change["reason"] == "end_changed":
        return reason
    return f"{reason} at action {change['action_index'] + 1}"


def _observation(output, label, document):
    shown = escape(dumps(document, ensure_ascii=False, sort_keys=True, indent=2))
    output.write(f"<details><summary>{escape(label)}</summary><pre>{shown}</pre></details>")


def _recorded_difference(output, step):
    info = []
    if "action" in step:
        info.extend(
            (("Action", json_text(step["action"])), ("Step raw reward", step["raw_reward"]))
        )
    if "goal" in step and step["goal"] is not None:
        info.append(("Goal", step["goal"]))
    if step.get("observation_id") is not None:
        info.append(("Observation ID", step["observation_id"]))
    if info:
        _write_fields(output, info)
    shown = 0
    for label, field in (
        ("Before action", "previous_observation"),
        ("Recorded observation", "observation"),
    ):
        if step.get(field) is not None:
            _observation(output, label, step[field])
            shown += 1
    return shown


def _arm(output, row, arm):
    output.write(f'<section class="arm"><h3>{_label(arm)}</h3>')
    identifier = _case_id(row, arm)
    outcome = row[arm]
    fields = [("Case", identifier)] if identifier is not None else []
    if outcome is None:
        fields.append(("Status", "Pending" if identifier is not None else "Unplanned"))
    else:
        fields.extend(
            (
                ("Outcome", _label(outcome["status"])),
                ("End reason", _label(outcome["reason"])),
                (
                    "Raw reward",
                    outcome["raw_reward"] if outcome["raw_reward"] is not None else "Unobserved",
                ),
                ("Completed actions", outcome["completed_actions"]),
            )
        )
    _write_fields(output, fields)
    change = row["first_difference"]
    step = change[arm] if change is not None else None
    frames = _recorded_difference(output, step) if step is not None else 0
    output.write("</section>")
    return frames


def _review_case(output, row):
    identifiers = dict.fromkeys(_case_id(row, arm) for arm in ("baseline", "candidate"))
    case = " → ".join(identifier for identifier in identifiers if identifier is not None)
    change = row["first_difference"]
    opened = " open" if change is not None else ""
    output.write(
        f"<details{opened}><summary><strong>{escape(case)}</strong>"
        f"{escape(_case_heading(row))}</summary>"
    )
    fields = [("Task", row["task"]), ("Seed", row["seed"])]
    if change is not None:
        fields.append(("Changed fields", ", ".join(change["changed_fields"])))
    _write_fields(output, fields)
    output.write('<div class="arms">')
    frames = sum(_arm(output, row, arm) for arm in ("baseline", "candidate"))
    output.write("</div></details>\n")
    return frames


def write_miniwob_diagnostics_html(
    baseline_suite: MiniWoBSuite,
    baseline_trace: dict,
    candidate_suite: MiniWoBSuite,
    candidate_trace: dict,
    destination: TextIO,
    *,
    case_id: str | None = None,
    task: str | None = None,
    allow_partial=False,
    max_bytes: int = DEFAULT_MINIWOB_DIAGNOSTICS_HTML_BYTES,
) -> dict:
    """Write an offline review of verified MiniWoB transitions and reset changes.

    Args:
        baseline_suite: Original case manifest for the baseline trace.
        baseline_trace: Recorded baseline observations and outcomes.
        candidate_suite: Original case manifest for the candidate trace.
        candidate_trace: Recorded candidate observations and outcomes.
        destination: Writable text stream for the standalone HTML document.
        case_id: Case ID to focus and include full observation frames for.
        task: Optional official task family to include.
        allow_partial: Use declared case plans to include pending episodes.
        max_bytes: Maximum size of the generated UTF-8 document.

    Returns:
        The diagnostic identity and the rendered case and frame counts.

    Raises:
        ValueError: A source, selection, or report size is invalid.
    """
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_REPORT_BYTES:
        raise ValueError(f"MiniWoB review byte budget must be between 1 and {_MAX_REPORT_BYTES}")
    report = diagnose_miniwob_runs(
        baseline_suite,
        baseline_trace,
        candidate_suite,
        candidate_trace,
        case_id=case_id,
        task=task,
        allow_partial=allow_partial,
        include_frames=case_id is not None,
    )
    output = _open_review("MiniWoB trajectory review", max_bytes)
    _review_metrics(output, report["coverage"])
    output.write("<h2>Cases</h2>")
    frames = sum(_review_case(output, row) for row in report["cases"])
    receipt = _finish_review(output, destination, report, case_id, frames)
    checksum = sha256()
    for part in output.parts:
        checksum.update(part.encode("utf-8"))
    return {**receipt, "html_sha256": checksum.hexdigest()}
