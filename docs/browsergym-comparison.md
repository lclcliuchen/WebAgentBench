# Compare seeded BrowserGym runs

Use two trace archives from the same local fixture plan to measure how changed
actions or rules affect the task outcome. A suite can keep a fixed script as
the reference and use a different script or an observation policy for its
candidate. The runner records the native Gymnasium termination flags alongside
typed DOM observations, accessibility entries, and the PNG for each step.

## Run a paired comparison

Install the BrowserGym extra and Chromium as shown in the [setup guide](browsergym.md#run-sealed-local-browsergym-registrations).
From the repository root, save the supplied example as the reference run.
Keep the same shell for the next block, which uses the saved directory.

```sh
fixtures=examples/browsergym
work=$(mktemp -d)
webagentbench benchmark browsergym "$fixtures/dataset.json" "$fixtures/plan.json" \
  "$fixtures/suite.json" "$work/baseline.json" > /dev/null
```

This candidate records an incorrect stock total sooner and corrects the
dispatch action in the intentionally wrong routing case. Preserve both case
IDs and their task parameters so the outcomes can be paired.

```sh
python - "$fixtures/suite.json" "$work/candidate-suite.json" <<'PY'
import json
import sys
from pathlib import Path

suite = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
cases = {case["id"]: case for case in suite["cases"]}
cases["stock-success"]["script"] = ["record"]
cases["routing-wrong"]["script"] = cases["routing-success"]["script"]
Path(sys.argv[2]).write_text(json.dumps(suite), encoding="utf-8")
PY
webagentbench benchmark browsergym "$fixtures/dataset.json" "$fixtures/plan.json" \
  "$work/candidate-suite.json" "$work/candidate.json" > /dev/null
webagentbench benchmark browsergym-compare "$work/baseline.json" "$work/candidate.json" \
  --details > "$work/comparison.json"
webagentbench benchmark browsergym-verify-comparison "$work/baseline.json" \
  "$work/candidate.json" "$work/comparison.json"
```

All five cases pair successfully. Three pass in each run, so the case-weighted
pass delta is zero. Stock seed `42` loses its only success. Routing seed `90`
gains one pass across two cases, and both outcomes for seed `43` hold steady.
Giving each seed an equal vote in the mean yields a net change of `-1/6`.
The candidate uses two fewer actions overall because one run fails earlier.
For cases that pass in both runs, the action count stays the same.

## Read and reproduce the evidence

The verifier requires a shared dataset, fixture plan, viewport, and runtime.
Cases on both sides must agree on task registration, task ID, seed, goal,
allowed action IDs and their meanings, step budget, and timeout. The reset
must also agree on typed values, accessible names, and screenshot checksum.
A case missing from either suite has an explicit coverage reason. A changed
case contract or reset is listed in the report and omitted from paired counts.
Use `--details` to include both per-case outcomes and the exclusion reason.

`transitions` counts native BrowserGym success, which requires reward `1.0`
and a terminated environment. A successful case at the final permitted action
can also be truncated. `dataset_transitions` scores the captured answer
against the benchmark dataset. A missing answer counts as a non-pass, and a
fixture can return a successful environment reward while its answer fails the
dataset check.

The seed-weighted mean gives the same weight to each distinct numeric seed
after computing that seed's mean pass delta. The exact sign test and
`--confidence` interval use only non-tied seed directions. Treat the interval
as inferential evidence when the seeds are independent units that represent
the population of interest. Keep the matched pair count and exclusions with
any reported effect. Repeated cases under one seed contribute a single
direction and a shared seed weight.

The Python API exposes `compare_browsergym_traces` and
`verify_browsergym_comparison`. Both commands check fixture and observation
evidence in the archives without launching a browser. The comparison ID is a
content checksum and verification independently recomputes the saved report
with its original options. Use `browsergym-replay --rerun` when you need to
repeat Chromium execution against the sealed fixture bytes.

## Audit repeated executions

Repeat the original suite with its unchanged policies to check whether
the same seeds reproduce the same starting screenshots, actions, and
outcomes. The audit counts native outcomes and benchmark dataset grades
using the sealed dataset in each verified trace.

```sh
webagentbench benchmark browsergym "$fixtures/dataset.json" "$fixtures/plan.json" \
  "$fixtures/suite.json" "$work/repeated-baseline.json" > /dev/null
webagentbench benchmark browsergym-audit-repeats "$work/baseline.json" "$work/repeated-baseline.json" \
  --details > "$work/repeatability.json"
webagentbench benchmark browsergym-verify-repeat-audit "$work/repeatability.json" \
  "$work/repeated-baseline.json" "$work/baseline.json"
```

Give `--suite` with the complete original suite when auditing partial
archives. Cases pending in any archive count toward missing episodes.
Reapplying the audit to the same archives in a different order preserves
the audit ID. Identical trace IDs and input occurrences have separate
counts, and the report identifies reset variation separately from
different outcomes or trajectories at one observed reset.

## Apply declared quality requirements

The example criteria require all five cases and three seeds in the shared
cohort. They check native success and dataset grades independently and cap
added actions among cases that passed in both runs. [Example criteria](../examples/browsergym/quality.json)

```sh
webagentbench benchmark browsergym-assess-quality "$fixtures/quality.json" \
  "$work/baseline.json" "$work/candidate.json" --suite "$fixtures/suite.json" \
  --details > "$work/quality.json"
webagentbench benchmark browsergym-verify-quality "$fixtures/quality.json" \
  "$work/baseline.json" "$work/candidate.json" "$work/quality.json" \
  --suite "$fixtures/suite.json"
```

The candidate above loses the `stock-success` case and gains
`routing-wrong`. Its aggregate pass count stays at three, while the
assessment records one native regression and one dataset regression.
Use `--enforce` to return status 1 for missed requirements and still
write the full report. Invalid inputs return status 2.

`--suite` preserves the original case contracts and counts cases missing
from either archive as pending. Use the same suite during verification.
The Python API exposes `BrowserGymQualityCriteria`, `assess_browsergym_quality`,
and `verify_browsergym_quality`. These operations verify existing evidence
and run with the standard library.

## Find the first behavioral difference

```sh
webagentbench benchmark browsergym-diagnose "$work/baseline.json" "$work/candidate.json" \
  > "$work/diagnostics.json"
webagentbench benchmark browsergym-verify-diagnostics "$work/baseline.json" \
  "$work/candidate.json" "$work/diagnostics.json"
```

The diagnostic uses the same case contracts and reset checks as the outcome
comparison. For a matched case it reports how many transitions agree, then
which fields first change. A difference may come from the action, reward or
termination flags, observed state, screenshot, or the end of a transition
sequence. It records the action index starting at zero and links both sides
to their before and after observation and screenshot checksums.

The example changes the first action in two of five matched cases.
`stock-success` changes from `add` to `record`, and `routing-wrong` changes
from `select-east` to `select-west`. The other three cases have the same
behavior. Use `--case stock-success` to retain one case in a saved diagnostic.

```sh
webagentbench benchmark browsergym-diagnostics-html "$work/baseline.json" \
  "$work/candidate.json" "$work/trajectory-review.html"
```

Open `trajectory-review.html` in a browser. For each changed case, it shows
the shared viewport immediately before the difference and the two archived
viewports after it. The final outcome and the reward at the changed step are
listed separately. This example embeds six screenshots. The page works
offline and keeps each case and observation panel accessible from the keyboard.

## Export observations and decisions

```sh
webagentbench benchmark browsergym-export-steps "$work/baseline.json" "$work/steps.jsonl" \
  --case stock-cutoff
webagentbench benchmark browsergym-verify-steps "$work/baseline.json" "$work/steps.jsonl" \
  --case stock-cutoff
```

The table starts each case at observation index zero, including cases that stop
without an action. Each following row gives the declared action, recorded
reward and termination flags, observed state, and both observation checksums.
The final row carries the native end reason. For an observation policy, the
decision records the selected rule and the checksum of the prior observation.
The screenshot checksum refers to a PNG in the source archive.

Omit `--case` to export all recorded cases. The supplied `stock-cutoff` trace
exports one reset and two transitions. Verification recomputes the same
selection and checks every row. In Python, use `write_browsergym_steps` and
`verify_browsergym_steps` for the same JSON Lines format.
