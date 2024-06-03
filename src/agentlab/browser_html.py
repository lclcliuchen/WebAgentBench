"""Render verified browser traces as self-contained, offline HTML."""

from html import escape
from typing import TextIO

from .benchmark import BenchmarkDataset
from .browser import BrowserPlan
from .browser_episode import EpisodeTask
from .browser_report import _arm_stats, _case_result, _read_run, _validated_plan
from .model import json_text

_STYLE = """
:root {
  color-scheme: light dark;
  font: 16px/1.55 system-ui, sans-serif;
  --ink: #18262b;
  --paper: #f4f7f5;
  --panel: #fff;
  --line: #cfdad6;
  --muted: #485c61;
  --pass: #0d6344;
  --fail: #9c2c36;
}
@media (prefers-color-scheme: dark) {
  :root {
    --ink: #edf5f1;
    --paper: #142124;
    --panel: #1c2c31;
    --line: #465a5e;
    --muted: #b7c9c9;
    --pass: #a4dfbe;
    --fail: #ffc1c4;
  }
}
* { box-sizing: border-box; }
body { color: var(--ink); background: var(--paper); margin: 0; }
main { width: min(70rem, 100%); margin: auto; padding: clamp(1rem, 4vw, 3rem); }
h1, h2, h3 { line-height: 1.15; overflow-wrap: anywhere; }
h1 { font-size: clamp(1.8rem, 5vw, 3rem); margin: 0 0 1rem; }
h2 { margin: 2rem 0 .7rem; }
h3 { margin: .5rem 0 .2rem; }
dl { margin: .4rem 0; overflow-wrap: anywhere; }
dt { font-size: .85rem; font-weight: 600; color: var(--muted); }
dd { margin: 0 0 .6rem; }
code, pre { overflow-wrap: anywhere; }
pre { white-space: pre-wrap; margin: .4rem 0 0; }
.metrics, .fields { display: grid; gap: .65rem; }
.metrics { grid-template-columns: repeat(auto-fit, minmax(8rem, 1fr)); }
.fields { grid-template-columns: repeat(auto-fit, minmax(12rem, 1fr)); }
.metrics div, details { padding: .75rem; background: var(--panel); border: 1px solid var(--line); }
.metrics dd { font-size: 1.4rem; font-weight: 700; }
details { margin: .4rem 0; border-radius: .4rem; }
summary { cursor: pointer; overflow-wrap: anywhere; }
summary strong, .status { margin-inline-end: .45rem; }
.passed { color: var(--pass); }
.issue { color: var(--fail); }
.muted { color: var(--muted); }
ol { padding-left: 1.6rem; }
li { border-top: 1px solid var(--line); padding: .4rem 0; }
"""

_STATUS = {
    "not_planned": ("Not planned", "muted"),
    "missing": ("Missing", "muted"),
    "passed": ("Passed", "passed"),
    "incorrect": ("Incorrect", "issue"),
    "invalid": ("Invalid answer", "issue"),
    "terminal_failure": ("Terminal failure", "issue"),
    "timeout": ("Timeout", "issue"),
    "failed": ("Execution failed", "issue"),
}


def _write_fields(stream, fields, *, css="fields"):
    stream.write(f'<dl class="{css}">')
    for name, value in fields:
        stream.write(f"<div><dt>{escape(name)}</dt><dd>{escape(str(value))}</dd></div>")
    stream.write("</dl>\n")


def _write_steps(stream, episode):
    stream.write("<h3>Episode</h3>\n")
    _write_fields(
        stream,
        (
            ("Stop reason", episode.reason),
            ("Steps", len(episode.steps)),
            ("Reward", episode.reward),
        ),
    )
    if not episode.steps:
        return
    stream.write("<ol>\n")
    for step in episode.steps:
        stream.write("<li>\n")
        _write_fields(stream, (("State", step.state), ("Page", step.page)))
        stream.write("<h4>Observed values</h4>\n")
        _write_fields(stream, ((name, json_text(value)) for name, value in step.observations))
        if step.decision is not None:
            stream.write("<h4>Decision</h4>\n")
            stream.write(f"<pre>{escape(json_text(step.decision.to_dict()))}</pre>\n")
        stream.write("</li>\n")
    stream.write("</ol>\n")


def _write_case(stream, case, task, outcome, result):
    label, css = _STATUS[result["status"]]
    stream.write(
        f"<details><summary><strong>{escape(case.id)}</strong>"
        f'<span class="status {css}">{label}</span>'
        f'<span class="muted">{escape(case.group)}</span></summary>\n'
    )
    fields = [("Expected value", json_text(case.expected))]
    if "value" in result:
        fields.append(("Observed value", json_text(result["value"])))
    if "score" in result:
        fields.append(("Observed value score", _STATUS[result["score"]][0]))
    if task is not None:
        fields.append(("Planned page", task.page))
    if outcome is not None:
        fields.extend(
            (("Final page", outcome.page), ("Completed actions", outcome.completed_actions))
        )
        if outcome.error is not None:
            fields.extend((("Error", outcome.error), ("Stage", outcome.stage)))
    _write_fields(stream, fields)
    if outcome is not None and outcome.episode is not None:
        _write_steps(stream, outcome.episode)
    elif isinstance(task, EpisodeTask):
        _write_fields(stream, (("Episode step limit", task.max_steps),))
    stream.write("</details>\n")


def write_browser_report(
    dataset: BenchmarkDataset, plan: BrowserPlan, trace, stream: TextIO, *, allow_partial=False
):
    """Verify and write an HTML inspection report for a saved browser trace.

    Args:
        dataset: Dataset used by the recorded run.
        plan: Browser plan with the original fixture snapshot.
        trace: Recorded browser run or decoded trace document.
        stream: Writable text stream for the self-contained HTML report.
        allow_partial: Accept missing planned cases and mark them in the report.

    Returns:
        The verified run identity and summary metrics.
    """
    dataset = BenchmarkDataset.from_dict(dataset.to_dict())
    plan = _validated_plan(dataset, plan)
    run, run_id, outcomes = _read_run(plan, trace, role="Report", allow_partial=allow_partial)
    tasks = {task.case_id: task for task in plan.tasks}
    rows = [(case, tasks.get(case.id), outcomes.get(case.id)) for case in dataset.cases]
    results = [_case_result(case, task, outcome) for case, task, outcome in rows]
    stats = _arm_stats(results)

    stream.write(
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
        "form-action 'none'\">\n"
        f"<title>{escape(dataset.name)} | Browser report</title><style>{_STYLE}</style></head>\n"
        f"<body><main><h1>{escape(dataset.name)}</h1>\n"
    )
    _write_fields(
        stream,
        (
            ("Run", run_id),
            ("Plan", run.plan_id),
            ("Dataset", run.dataset_id),
            ("Chromium", run.browser_version),
            ("Case timeout", f"{run.timeout_ms} ms"),
        ),
    )
    _write_fields(
        stream,
        (
            ("Planned cases", stats["planned"]),
            ("Attempted", stats["attempted"]),
            ("Scored", stats["scored"]),
            ("Passed", stats["passed"]),
            ("Missing", stats["missing"]),
        ),
        css="metrics",
    )
    stream.write("<h2>Cases</h2>\n")
    for (case, task, outcome), result in zip(rows, results, strict=True):
        _write_case(stream, case, task, outcome, result)
    stream.write("</main></body></html>\n")
    return {"run_id": run_id, "plan_id": run.plan_id, "dataset_id": run.dataset_id, **stats}
