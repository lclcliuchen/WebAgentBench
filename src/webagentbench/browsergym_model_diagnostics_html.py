"""Render archived BrowserGym decision differences in a standalone review."""

from html import escape
from typing import TextIO

from .browser_html import _write_fields
from .browser_visual_report import _MAX_REPORT_BYTES
from .browsergym_diagnostics_html import (
    _finish_review,
    _frame,
    _label,
    _open_review,
    _review_metrics,
    _window,
)
from .browsergym_model import BrowserGymModelRun
from .browsergym_model_diagnostics import diagnose_browsergym_model_runs

DEFAULT_MODEL_DIAGNOSTICS_HTML_BYTES = 20 << 20


def _case(output, row, models, native):
    key = row["case_id"]
    difference = row["first_difference"]
    if row["exclusion"] is not None:
        heading = _label(row["exclusion"])
    elif difference is None:
        prefix = row["common_prefix_calls"]
        heading = "1 shared decision" if prefix == 1 else f"{prefix} shared decisions"
    else:
        heading = f"{_label(difference['reason'])} at decision {difference['step'] + 1}"
    opened = " open" if difference is not None else ""
    output.write(
        f"<details{opened}><summary><strong>{escape(key)}</strong>{escape(heading)}</summary>"
    )
    counts = row["exchange_counts"]
    _write_fields(
        output,
        (
            (
                "Baseline calls",
                counts["baseline"] if counts["baseline"] is not None else "Unplanned",
            ),
            (
                "Candidate calls",
                counts["candidate"] if counts["candidate"] is not None else "Unplanned",
            ),
        ),
    )
    if difference is None:
        output.write("</details>\n")
        return 0

    position = difference["step"]
    windows = {arm: _window(native[arm][key], position) for arm in models}
    same_before = windows["baseline"][0] == windows["candidate"][0]
    frames = 0
    if same_before:
        _frame(
            output,
            models["baseline"].trace,
            windows["baseline"][0],
            "Shared viewport before the decision",
        )
        frames += 1
    output.write('<div class="arms">')
    for arm, model in models.items():
        exchange = difference[arm]
        action = "No exchange" if exchange is None else exchange["action_id"] or "Abstained"
        decision = None if exchange is None else exchange["transition"]
        output.write(f'<section class="arm"><h3>{arm.capitalize()}</h3>')
        _write_fields(
            output,
            (
                ("Model", model.model_id),
                ("Action", action),
                ("Case stop", _label(row["model_stops"][arm])),
            ),
        )
        before, after = windows[arm]
        if not same_before:
            _frame(output, model.trace, before, f"{arm.capitalize()} viewport before the decision")
            frames += 1
        if decision is not None:
            _frame(output, model.trace, after, f"{arm.capitalize()} viewport after the action")
            _write_fields(output, (("Reward", decision["reward"]),))
            frames += 1
        output.write("</section>")
    output.write("</div></details>\n")
    return frames


def write_browsergym_model_diagnostics_html(
    baseline: BrowserGymModelRun,
    candidate: BrowserGymModelRun,
    destination: TextIO,
    *,
    case_id: str | None = None,
    max_bytes: int = DEFAULT_MODEL_DIAGNOSTICS_HTML_BYTES,
) -> dict:
    """Write a standalone visual review of verified paired model evidence."""
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_REPORT_BYTES:
        raise ValueError(f"Model review byte budget must be between 1 and {_MAX_REPORT_BYTES}")
    report = diagnose_browsergym_model_runs(baseline, candidate, case_id=case_id)
    models = {"baseline": baseline, "candidate": candidate}
    native = {
        arm: {case["id"]: case for case in run.trace.to_dict()["cases"]}
        for arm, run in models.items()
    }
    output = _open_review("BrowserGym model review", max_bytes)
    _review_metrics(output, report["coverage"])
    frames = sum(_case(output, row, models, native) for row in report["cases"])
    return _finish_review(output, destination, report, case_id, frames)
