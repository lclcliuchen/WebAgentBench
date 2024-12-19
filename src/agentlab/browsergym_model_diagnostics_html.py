"""Render archived BrowserGym decision differences in a standalone review."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from typing import TextIO

from .browser_html import _STYLE, _write_fields
from .browser_visual_report import _MAX_REPORT_BYTES, _image, _ReportBuffer
from .browsergym_model import BrowserGymModelRun
from .browsergym_model_diagnostics import diagnose_browsergym_model_runs
from .browsergym_runtime import _HEIGHT, _WIDTH
from .model import json_text

DEFAULT_MODEL_DIAGNOSTICS_HTML_BYTES = 20 << 20
_DIAGNOSTIC_STYLE = """
.arms { display: grid; gap: 1rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr)); }
.arm { padding: .8rem; border: 1px solid var(--line); border-radius: .3rem; min-width: 0; }
figure { margin: .6rem 0; }
img { display: block; max-width: 100%; height: auto; border: 1px solid var(--line); }
figcaption { margin-top: .25rem; color: var(--muted); }
"""


def _label(value):
    return value.replace("_", " ").capitalize()


def _frame(output, trace, observation, caption):
    output.write("<figure>")
    _image(output, trace.png(observation["image_id"]), _WIDTH, _HEIGHT, caption)
    output.write(f"<figcaption>{escape(caption)}</figcaption></figure>")
    output.write("<details><summary>Observed values</summary>")
    _write_fields(output, ((key, json_text(value)) for key, value in observation["values"].items()))
    output.write("</details>")


def _window(trace_case, position):
    steps = trace_case["steps"]
    preceding = steps[:position]
    before = preceding[-1]["observation"] if preceding else trace_case["reset"]
    after = steps[position]["observation"] if position < len(steps) else None
    return before, after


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
    style = _STYLE + _DIAGNOSTIC_STYLE
    css_hash = b64encode(sha256(style.encode("utf-8")).digest()).decode("ascii")
    output = _ReportBuffer(max_bytes)
    output.write(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        f"img-src data:; style-src 'sha256-{css_hash}'; base-uri 'none'; form-action 'none'\">"
        f"<title>BrowserGym model review</title><style>{style}</style>"
        "</head><body><main><h1>BrowserGym model review</h1>\n"
    )
    coverage = report["coverage"]
    _write_fields(
        output,
        (
            ("Paired cases", coverage["matched_cases"]),
            ("Behavior changed", coverage["differing_cases"]),
            ("Excluded cases", coverage["selected_cases"] - coverage["matched_cases"]),
        ),
        css="metrics",
    )
    frames = sum(_case(output, row, models, native) for row in report["cases"])
    output.write(
        f"<p>Diagnostics ID <code>{report['diagnostics_id']}</code></p></main></body></html>\n"
    )
    destination.writelines(output.parts)
    return {
        "diagnostics_id": report["diagnostics_id"],
        "case_id": case_id,
        "cases": len(report["cases"]),
        "embedded_frames": frames,
        "html_bytes": output.byte_count,
    }
