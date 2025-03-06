"""Render the first changed native BrowserGym transitions as offline HTML."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from typing import TextIO

from .browser_html import _STYLE, _write_fields
from .browser_visual_report import _MAX_REPORT_BYTES, _image, _ReportBuffer
from .browsergym import BrowserGymTrace
from .browsergym_diagnostics import diagnose_browsergym_traces
from .browsergym_runtime import _HEIGHT, _WIDTH
from .model import json_text

DEFAULT_BROWSERGYM_DIAGNOSTICS_HTML_BYTES = 20 << 20
_DIAGNOSTIC_STYLE = """
.arms { display: grid; gap: 1rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr)); }
.arm { padding: .8rem; border: 1px solid var(--line); border-radius: .3rem; min-width: 0; }
figure { margin: .6rem 0; }
img { display: block; max-width: 100%; height: auto; border: 1px solid var(--line); }
figcaption { margin-top: .25rem; color: var(--muted); }
"""
_NATIVE_REVIEW_STYLE = """
@media (max-width: 35rem) {
  .metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .metrics div { padding: .5rem; }
  .fields { grid-template-columns: repeat(auto-fit, minmax(min(100%, 7rem), 1fr)); }
}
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


def _open_review(title, max_bytes, *, extra_style=""):
    style = _STYLE + _DIAGNOSTIC_STYLE + extra_style
    css_hash = b64encode(sha256(style.encode("utf-8")).digest()).decode("ascii")
    output = _ReportBuffer(max_bytes)
    title = escape(title)
    output.write(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        f"img-src data:; style-src 'sha256-{css_hash}'; base-uri 'none'; form-action 'none'\">"
        f"<title>{title}</title><style>{style}</style>"
        f"</head><body><main><h1>{title}</h1>\n"
    )
    return output


def _review_metrics(output, coverage):
    _write_fields(
        output,
        (
            ("Paired cases", coverage["matched_cases"]),
            ("Behavior changed", coverage["differing_cases"]),
            ("Excluded cases", coverage["selected_cases"] - coverage["matched_cases"]),
        ),
        css="metrics",
    )


def _finish_review(output, destination, report, case_id, frames):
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


def _arm(output, title, trace, step, outcome, after):
    output.write(f'<section class="arm"><h3>{title}</h3>')
    _write_fields(
        output,
        (
            ("Final status", _label(outcome["status"])),
            ("Final reward", outcome["reward"]),
            ("Case end", _label(outcome["end"])),
            ("Actions", outcome["actions"]),
        ),
    )
    if step is not None:
        _write_fields(
            output,
            (
                ("Action", step["action_id"]),
                ("Step reward", step["reward"]),
                ("Terminated", step["terminated"]),
                ("Truncated", step["truncated"]),
            ),
        )
        _frame(output, trace, after, f"{title} viewport after the action")
    output.write("</section>")
    return int(step is not None)


def _case(output, row, traces, records):
    key = row["case_id"]
    change = row["first_difference"]
    if row["exclusion"] is not None:
        heading = _label(row["exclusion"])
    elif change is None:
        heading = f"{row['common_prefix_steps']} shared transitions"
    elif change["reason"] == "end_changed":
        heading = _label(change["reason"])
    else:
        heading = f"{_label(change['reason'])} at action {change['action_index'] + 1}"
    opened = " open" if change is not None else ""
    output.write(
        f"<details{opened}><summary><strong>{escape(key)}</strong>{escape(heading)}</summary>"
    )
    _write_fields(output, (("Task", row["task_id"]), ("Seed", row["seed"])))
    frames = 0
    if change is not None:
        _write_fields(output, (("Changed fields", ", ".join(change["changed_fields"])),))
        index = change["action_index"]
        before, left_after = _window(records["baseline"][key], index)
        _, right_after = _window(records["candidate"][key], index)
        caption = (
            "Final shared viewport"
            if change["reason"] == "end_changed"
            else "Shared viewport before the change"
        )
        _frame(output, traces["baseline"], before, caption)
        output.write('<div class="arms">')
        frames = 1 + _arm(
            output, "Baseline", traces["baseline"], change["baseline"], row["baseline"], left_after
        )
        frames += _arm(
            output,
            "Candidate",
            traces["candidate"],
            change["candidate"],
            row["candidate"],
            right_after,
        )
        output.write("</div>")
    output.write("</details>\n")
    return frames


def write_browsergym_diagnostics_html(
    baseline: BrowserGymTrace,
    candidate: BrowserGymTrace,
    destination: TextIO,
    *,
    case_id: str | None = None,
    max_bytes: int = DEFAULT_BROWSERGYM_DIAGNOSTICS_HTML_BYTES,
) -> dict:
    """Write a standalone browser review of verified native transition differences."""
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_REPORT_BYTES:
        raise ValueError(f"BrowserGym review byte budget must be between 1 and {_MAX_REPORT_BYTES}")
    report = diagnose_browsergym_traces(baseline, candidate, case_id=case_id)
    traces = {"baseline": baseline, "candidate": candidate}
    records = {
        arm: {case["id"]: case for case in run.to_dict()["cases"]} for arm, run in traces.items()
    }
    output = _open_review(
        "BrowserGym transition review", max_bytes, extra_style=_NATIVE_REVIEW_STYLE
    )
    _review_metrics(output, report["coverage"])
    frames = sum(_case(output, row, traces, records) for row in report["cases"])
    return _finish_review(output, destination, report, case_id, frames)
