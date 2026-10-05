# Analyze browser study cases

A case report is a reproducible table of the results observed in a single
study snapshot. Use it to explain missing scores, locate a failure in a large
study, and join the result with the exact run that produced it. The report
works from a live study store and from its portable archive.

## Produce a study and its report

Install the browser extra and its matching Chromium build in the Python
environment that runs the study.

```sh
python -m pip install '.[browser]'
python -m playwright install chromium
```

The following commands run from the repository root. The manifest declares a
control, a repeat control, and a policy that selects a larger order. Each arm
runs the four dataset cases under seeds 42 and 73. The fixture HTML and scoring
data are local.

```sh
mkdir -p scratch
webagentbench benchmark study init examples/browser/study-variants.json scratch/study
webagentbench benchmark study prepare scratch/study
webagentbench benchmark study run scratch/study --workers 1
webagentbench benchmark study case-report scratch/study > scratch/study-cases.json
```

The complete report contains 24 case rows. The larger-order arm has two
incorrect totals because the fixed dataset expects a three-item order. The
other 22 results pass. Use `--variant` and `--seed` to inspect a specific member
of this study.

```sh
webagentbench benchmark study case-report scratch/study --variant larger-order --seed 42 \
  > scratch/order-42.json
```

Each filter matches the stored member definition. A filter combination with
zero matching members is an error. A matching member with pending work still
produces a report. Use a single variant or seed for reports that approach the
analysis document size limit.

## Read an individual row

Use `variant`, `seed`, and `case_id` as the row key. `member_id`, `dataset_id`,
and `plan_id` identify the inputs. `run_id` and `browser_version` identify the
captured outcome set when a trace exists. `timeout_ms` is the member's declared
per-case timeout. `prepared` records whether its runtime store was created.

The runtime fields describe the execution. The `mode` is `script` for a fixed
action list and `episode` for a policy that reads observations. `status` describes
an unplanned, pending, successful, or failed case. A non-null `error` gives the
typed runtime error. `stage` locates that error in navigation, action, policy,
or observation. `completed_actions` counts actions that completed. Its value
can be zero for an attempted case.

`grade` comes from the dataset's typed scoring rule. A recorded answer can pass,
be incorrect, or have an invalid type. An episode terminal failure can carry
enough information for that same dataset rule to produce a grade. Use
`episode_reward` and `episode_reason` to inspect the episode's termination
contract on those rows. For example, a policy can reach an explicit terminal
failure, receive reward zero, and record a typed numeric answer the dataset can
grade. The runtime and grade fields preserve both observations.

The report uses identifiers, status codes, scores, and counts. Inspect the
original trace to see an observed answer or the action chosen at an episode
step.

```sh
webagentbench benchmark study export scratch/study larger-order 42 > scratch/order-42-trace.json
```

### Reconcile the summary with the rows

`case_slots` counts the dataset cases for the selected members. `planned` counts
the slots with browser tasks. `attempted` counts recorded outcomes, including
timeouts and errors. `graded` counts the rows graded `passed` or `incorrect`,
and `passed` counts the successful grades. `statuses` and `grades` expose the
underlying counts. `errors` reports the count for each typed error and stage.

For the per-grade success rate, divide `passed` by `graded`. For coverage of the
plan, divide `attempted` by `planned`. Treat a zero denominator as an unavailable
rate. A high per-grade success rate can occur alongside low attempt coverage.
Use both figures when explaining an interrupted study.

The same count definitions apply to `groups`, which use the variant, dataset,
and declared case group. Sum `episode_reward` across counted `episodes` for
cumulative fixture reward. Divide by `episodes` to get mean fixture reward.
Use `completed_actions` and `attempted` for mean completed actions per attempt.

This Python check reads the generated document and independently tests the
accounting for the full order study.

```python
import json
from pathlib import Path

report = json.loads(Path("scratch/study-cases.json").read_text(encoding="utf-8"))
rows = report["cases"]
counts = report["totals"]

assert counts["case_slots"] == len(rows) == 24
assert counts["attempted"] == sum(row["completed_actions"] is not None for row in rows)
assert counts["passed"] == sum(row["grade"] == "passed" for row in rows) == 22
assert counts["graded"] == sum(row["grade"] in ("passed", "incorrect") for row in rows)

for row in rows:
    if row["grade"] == "incorrect":
        print(row["variant"], row["seed"], row["case_id"], row["run_id"])
```

Use the matched variant comparison for an effect estimate about policy changes.
It pairs the same dataset case and seed, requires a common eligible cohort,
and records the exclusion reasons. These deterministic fixtures demonstrate
the paired calculation. Conclusions about a broader population require
sampling and repeat runs appropriate to that population.

```sh
webagentbench benchmark study compare-variants scratch/study repeat-control larger-order --details
```

## Preserve and verify the evidence

Keep the portable archive, the case report, and the verification receipt. The
archive carries the precise fixture and trace snapshots. The report carries
the snapshot identity and its canonical `case_report_id`. The receipt confirms
recomputation of the entire report, including the filters and summary counts.

```sh
webagentbench benchmark study archive scratch/study scratch/study.zip
webagentbench benchmark study verify-case-report scratch/study.zip scratch/study-cases.json --archive
```

Use `case-report` with `--archive` for further queries on the same snapshot.
The report and receipt remain reproducible after moving the source study
directory. An independently edited report fails verification even when its
author provides a new digest.

### Review work in progress

Snapshot a paused or incomplete study with `archive --allow-partial`. Prepared
members can have both attempted and missing cases. Members with no prepared
store still contribute the dataset slots and planned cases. Once the study is
resumed, a fresh report from the live store reflects its new outcomes. Keep the
original partial archive to verify the earlier report.

```sh
webagentbench benchmark study init examples/browser/study-variants.json scratch/partial
webagentbench benchmark study prepare scratch/partial
webagentbench benchmark study run scratch/partial --workers 1 --limit 1
webagentbench benchmark study case-report scratch/partial > scratch/partial-cases.json
webagentbench benchmark study archive scratch/partial scratch/partial.zip --allow-partial
webagentbench benchmark study run scratch/partial --workers 1
webagentbench benchmark study verify-case-report scratch/partial.zip scratch/partial-cases.json --archive
```

### Use the Python interface

The same case-report functions work from a verified archive or a read-only
store. Use `verify_browser_study_cases` when accepting a previously saved
report into an analysis pipeline.

```python
import json
from pathlib import Path

from webagentbench import BrowserStudyArchive, browser_study_cases, verify_browser_study_cases

archive = BrowserStudyArchive.load(Path("scratch/study.zip"))
subset = browser_study_cases(archive, variant="larger-order", seed=42)
assert subset["totals"]["graded"] == 4

saved = json.loads(Path("scratch/study-cases.json").read_text(encoding="utf-8"))
receipt = verify_browser_study_cases(archive, saved)
assert receipt["case_report_id"] == saved["case_report_id"]
```
