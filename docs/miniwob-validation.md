# Validate pinned MiniWoB fixtures

The MiniWoB adapter executes local, seeded cases against the installed
BrowserGym task classes and their original validators. A coverage check uses
the installed registry, the fixture digests in WebAgentBench, and actual episode
results. Use the asset audit to find configuration problems before spending
time on browser runs.

## Prepare the runtime and fixture directory

Install the MiniWoB extra in a dedicated Python environment. The extra pins
the compatible BrowserGym, Gymnasium, and Playwright versions. Install
Chromium for that Playwright environment.

```sh
python -m pip install '.[miniwob]'
python -m playwright install chromium
```

Keep the pinned MiniWoB HTML and shared assets under one local directory. Its
`miniwob` subdirectory holds the task pages. Its `common` subdirectory holds
the supporting scripts, styles, and images. `miniwob-audit` reports the exact
revision expected by the runner and the expected SHA-256 for each file. Use
the asset bytes from that revision.

```sh
export MINIWOB_HTML=/path/to/miniwob/html
mkdir -p scratch
webagentbench benchmark miniwob-audit --assets "$MINIWOB_HTML" > scratch/miniwob-preflight.json
```

For a catalog-only check, run `miniwob-audit` with the MiniWoB Python extra
installed. Include `--assets` when verifying which registered classes can
open their pinned files on this machine. The preflight reads each distinct
file once and uses its recorded digest across all the tasks that require it.

## Read the audit

`registry_classes` counts the installed official BrowserGym registrations.
`supported_classes` counts official classes with matching WebAgentBench adapters.
`ready_classes` counts supported tasks with all expected files present and
verified. It contains a count when the user supplies an asset directory.

| File status | Meaning |
| --- | --- |
| `verified` | The bytes match the expected digest |
| `missing` | The task needs a path absent from the supplied root |
| `digest_mismatch` | The file exists, and its bytes differ from the pinned revision |
| `unreadable` | The path fails the local fixture file and size checks |

Each task lists the names of its fixture issues. Several tasks can point to
the same shared asset. Verify that asset once, rerun the audit, and inspect
the resulting ready-class count. Keep the report with the environment details
when moving a benchmark to a different machine.

```python
import json
from pathlib import Path

from webagentbench import audit_miniwob_registry

catalog = audit_miniwob_registry()
print(catalog["registry_classes"], catalog["supported_classes"])
saved = json.loads(Path("scratch/miniwob-preflight.json").read_text(encoding="utf-8"))
for name, task in saved["tasks"].items():
    if task["fixture_issues"]:
        print(name, task["fixture_issues"])
```

`registry_report_id` identifies the canonical report, including the recorded
runtime and fixture readiness. An audit proves the declared registrations
and fixture identities at the time of inspection. Open the runtime to
measure episode outcomes.

## Run success and failure controls

The [starter suite](../examples/miniwob/suite.json) includes ordinary successful
cases and a deliberately short action budget for the two-button sequence.
That budget case exercises a separate terminal path in replay. For a positive
two-button check, allow both actions in the manifest. Keep the original
short-budget case when checking how the runner records interrupted work.

```sh
webagentbench benchmark miniwob examples/miniwob/suite.json \
  --assets "$MINIWOB_HTML" > scratch/miniwob-run.json
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/miniwob-run.json
```

An episode's `raw_reward` comes from the task's validator. `reward` is the
runner's binary success value. `reason`, `terminated`, and `truncated` capture
the outcome alongside the reward. A terminal task failure and an exhausted
action budget can have identical numeric scores and different terminal
records. Evaluate both when tracking regression coverage.

```python
import json
from pathlib import Path

from webagentbench import MiniWoBSuite, replay_miniwob

manifest = MiniWoBSuite.load(Path("examples/miniwob/suite.json"))
trace = json.loads(Path("scratch/miniwob-run.json").read_text(encoding="utf-8"))
receipt = replay_miniwob(manifest, trace)
assert receipt["episodes"] == len(manifest.cases)
for episode in trace["episodes"]:
    print(episode["id"], episode["seed"], episode["reason"], episode["raw_reward"])
```

For a live replay, supply the same assets and request `--rerun`. This check
uses the recorded runtime versions and compares the complete trace identity.
The stable identity includes observations, actions, case outcomes, and asset
digests. The runtime records Chromium separately from the Python packages.

```sh
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/miniwob-run.json \
  --assets "$MINIWOB_HTML" --rerun
```

Use `--case` to inspect a particular episode or repeat just that case. The
receipt includes the original run ID, a one-case run ID, and the episode's
goal, observations, actions, termination reason, and raw reward. Replay
verifies the entire source trace before selecting the episode. Live replay
uses the selected case's original task, seed, policy, time budget, action
budget, and pinned assets.

```sh
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/miniwob-run.json \
  --case text-failure
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/miniwob-run.json \
  --case text-failure --assets "$MINIWOB_HTML" --rerun
```

## Compile planned seed cohorts

Use a regular suite as a template when the same policies and budgets
should run across several seeds. Each expanded case keeps its task and
policy and receives the selected seed in its case ID. Use an explicit
development and evaluation split before running the browser.

```sh
mkdir -p scratch/cohorts
template=examples/miniwob/cohort-template.json
webagentbench benchmark miniwob-compile-cohort "$template" --seed 42 --seed 73 \
  > scratch/cohorts/development.json
webagentbench benchmark miniwob-compile-cohort "$template" --seed 95713 --seed 242531 \
  > scratch/cohorts/evaluation.json
webagentbench benchmark miniwob-verify-cohort "$template" scratch/cohorts/evaluation.json \
  --seed 95713 --seed 242531
webagentbench benchmark miniwob-audit-cohorts scratch/cohorts/development.json \
  scratch/cohorts/evaluation.json --details --require-disjoint-task-seeds \
  > scratch/cohorts/audit.json
webagentbench benchmark miniwob-verify-cohort-audit scratch/cohorts/development.json \
  scratch/cohorts/evaluation.json scratch/cohorts/audit.json
webagentbench benchmark miniwob scratch/cohorts/evaluation.json --assets "$MINIWOB_HTML" \
  > scratch/cohorts/evaluation-run.json
```

The compiler produces up to 256 cases per suite. The overlap audit lists
shared task families, shared seed values, and shared task-and-seed pairs.
When a task appears several times at one seed, the audit counts a single
task-and-seed pair and gives the corresponding case IDs with `--details`.
`--require-disjoint-task-seeds` returns status 1 if either suite plans a
task and seed combination also planned in the other suite. The audit
checks the manifests, and comparison of run records verifies actual resets.

The template gives each seed a reference success, a budget cutoff, and an
incorrect text submission. [Cohort template](../examples/miniwob/cohort-template.json)

## Create a representative corpus

Start with the official registry. Assign a manifest case to each supported
class and keep the source of every case declaration. Previously verified
positive cases make useful regression controls. For a first evaluation of a
class, freeze its seed, policy, action budget, and timeout before running it.
Retain failures and terminal reasons in the result record.

Record the manifest and audit with the trace. Use these files when reproducing
a previous run, comparing runtime versions, or testing an adapter update.
Keep repeated outcomes and trace identities when reporting deterministic
behavior. For timing-sensitive fixtures, report any changes in observed
frames or action counts as well as the task's final reward.

When reporting family coverage, give the number of official registrations,
the number of supported classes, and the number of classes exercised. A corpus
with one seed per class demonstrates positive coverage for that fixed corpus.
Evaluate additional seeds and explicit negative cases for a broader reliability
statement. Use independently driven BrowserGym interactions when checking
whether a new adapter's observations and actions reproduce official behavior.

## Resume a workload

For a run that will span multiple work sessions, initialize a SQLite store
with the suite and pinned assets. The store contains the original manifest,
verified fixture bytes, and exact package versions. The first worker records
its Chromium version. Future workers use that same runtime with the sealed
fixtures in the database.

```sh
webagentbench benchmark miniwob-init examples/miniwob/suite.json scratch/miniwob.sqlite \
  --assets "$MINIWOB_HTML"
webagentbench benchmark miniwob-work scratch/miniwob.sqlite --limit 2
webagentbench benchmark miniwob-status scratch/miniwob.sqlite
webagentbench benchmark miniwob-work scratch/miniwob.sqlite
webagentbench benchmark miniwob-verify scratch/miniwob.sqlite
webagentbench benchmark miniwob-export scratch/miniwob.sqlite > scratch/resumed-run.json
webagentbench benchmark miniwob-export scratch/miniwob.sqlite --suite > scratch/sealed-suite.json
webagentbench benchmark miniwob-replay scratch/sealed-suite.json scratch/resumed-run.json
```

Each worker uses one Chromium browser with a fresh context for each case.
`--limit` bounds the number of claimed cases. A completed episode is saved
atomically with its official raw reward and termination reason. After an
abrupt worker exit, its claim remains reserved until its lease expires.
Run `miniwob-status` to see queued, leased, expired, and completed counts.
The default lease lasts 180 seconds. `--lease-seconds` changes that duration
for new claims and renewals. A coordinator using `--worker-timeout` renews its
claim while it waits for the supervised episode. When a worker takes over an
expired claim, its result is the only one authorized for that case.

`miniwob-verify` checks the fixture digests, case order, and recorded episodes.
By default, trace export requires a completed suite and emits its episodes in
the original canonical order, ready for replay and comparison. In Python, open
`MiniWoBRunStore(path)` and call `run(limit=...)`, `status()`, `verify()`, or
`export()`.

## Hand off an unfinished workload

Start a separate queue and stop after two cases. Its checkpoint is a regular
trace for the recorded subset, including any negative rewards and budget
cutoffs. Carry the full planned manifest alongside it. Partial replay checks
the recorded cases against that manifest and gives both the recorded and
planned episode counts.

```sh
webagentbench benchmark miniwob-init examples/miniwob/suite.json scratch/handoff.sqlite \
  --assets "$MINIWOB_HTML"
webagentbench benchmark miniwob-work scratch/handoff.sqlite --limit 2
webagentbench benchmark miniwob-export scratch/handoff.sqlite --suite > scratch/planned-suite.json
webagentbench benchmark miniwob-export scratch/handoff.sqlite --allow-partial > scratch/checkpoint.json
webagentbench benchmark miniwob-replay scratch/planned-suite.json scratch/checkpoint.json --allow-partial
webagentbench benchmark miniwob-init scratch/planned-suite.json scratch/replacement.sqlite --assets "$MINIWOB_HTML"
webagentbench benchmark miniwob-import scratch/replacement.sqlite scratch/checkpoint.json
webagentbench benchmark miniwob-work scratch/replacement.sqlite
```

Import and replay use the original case contracts and recorded runtime. After
import, the replacement worker claims the remaining cases. In Python, use
`store.export(allow_partial=True)` and `replay_miniwob(suite, trace, allow_partial=True)`.

## Capture a live queue checkpoint

Use a SQLite checkpoint to carry committed episodes, elapsed timings,
worker failures, and cancellation history. A checkpoint also retains the
sealed suite and official fixture bytes. It clears copied claims so the
new queue can resume them immediately.

```sh
webagentbench benchmark miniwob-checkpoint scratch/handoff.sqlite scratch/checkpoint.sqlite \
  > scratch/checkpoint-receipt.json
webagentbench benchmark miniwob-verify-checkpoint scratch/checkpoint.sqlite scratch/checkpoint-receipt.json
webagentbench benchmark miniwob-work scratch/checkpoint.sqlite --worker-timeout 30
webagentbench benchmark miniwob-export scratch/checkpoint.sqlite > scratch/checkpoint-run.json
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/checkpoint-run.json
```

The source queue stays active. The command verifies the copied database
before publishing it to an unused path and returns its SHA-256 and inventory.
The checkpoint uses a single SQLite file that can be moved after capture.
In Python, open `MiniWoBRunStore(path, readonly=True)` and call
`store.checkpoint(destination)`. Open the copy and use
`store.verify_checkpoint(receipt)` before resuming its pending cases.

## Transfer a sealed workload

A portable workload contains the suite, its required package versions, and
the SHA-locked official fixtures. Pack a queue before sending the workload
to another local execution directory. Transfer a verified trace separately
if completed cases should carry over.

```sh
webagentbench benchmark miniwob-pack scratch/miniwob.sqlite scratch/official.workload.json
webagentbench benchmark miniwob-unpack scratch/official.workload.json scratch/portable.sqlite
webagentbench benchmark miniwob-work scratch/portable.sqlite --dry-run
webagentbench benchmark miniwob-work scratch/portable.sqlite --worker-timeout 30
webagentbench benchmark miniwob-export scratch/portable.sqlite > scratch/portable-run.json
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/portable-run.json
```

Packing, unpacking, and structural replay require the Python standard
library. Starting a worker requires the package versions recorded in the
workload and a local copy of Chromium. The worker loads fixtures from the
new queue. Use `miniwob-import` to carry a checkpoint forward after unpacking.
In Python, call `store.workload()`, load the file with
`MiniWoBWorkload.load(path)`, and pass it to
`store.initialize_from_workload(workload)` on the destination.

## Supervise a local MiniWoB worker

On POSIX, `--worker-timeout` runs one Chromium worker in a separate process
group. The timeout applies to startup and separately to each case. A worker
that exits or exceeds this limit is stopped and its current claim is released.
Use `miniwob-status` to inspect the retained cases, then run the worker again
to resume the pending case. The supervision deadline is independent of each
official task's action and time budgets. Choose a deadline that allows the
task's full budget plus browser overhead.

```sh
webagentbench benchmark miniwob-work scratch/handoff.sqlite --worker-timeout 30
webagentbench benchmark miniwob-status scratch/handoff.sqlite
```

The same option is available through `MiniWoBRunStore.run(worker_timeout=30)`.
When a verified import supersedes an active claim, the supervisor stops that
worker and the imported episode remains the completed result. Completed traces use
the same replay commands for either backend.

## Preview and bound a MiniWoB batch

```sh
webagentbench benchmark miniwob-work scratch/handoff.sqlite --limit 3 --dry-run
webagentbench benchmark miniwob-work scratch/handoff.sqlite --run-timeout 60 --worker-timeout 20
webagentbench benchmark miniwob-work scratch/handoff.sqlite --retry-order fewest-failures --limit 3 --dry-run
webagentbench benchmark miniwob-work scratch/handoff.sqlite --retry-order fewest-failures --worker-timeout 20
```

The dry run reports the current eligible cases, in claim order, from the
chosen shard. It checks recorded deadline and exit counts and indicates
which jobs would reclaim an expired lease. The command opens the queue
read-only. `MiniWoBRunStore.preview()` provides the same query in Python.

On POSIX, `--run-timeout` shares one elapsed budget across startup and episode
execution. At the batch deadline, the supervisor releases the active claim
and reports `run_deadline_reached`. Already verified episodes stay committed.
A later worker can reclaim the released case. The per-worker limit still
applies independently to startup and each episode. With only
`--run-timeout`, its value also applies as the worker deadline.

Choose `--retry-order fewest-failures` to prefer eligible cases with fewer
recorded worker deadlines or exits. Suite position breaks ties. The default
uses suite order. Both policies export completed episodes in the original
suite order.

Use `--max-attempts 2` to defer a case after two recorded worker failures.
The dry run reports how many otherwise eligible cases the attempt limit
deferred. A later invocation can raise the limit and resume those cases.

## Cancel and requeue an official case

Use the sealed `job_id` shown by `miniwob-jobs` with `miniwob-cancel` to
remove an unfinished case from worker selection. Cancellation revokes its
claim and stops a supervised worker that is still executing it. The queue
records the case as `cancelled`, and the attempt history retains its prior
verified activity.

Run `miniwob-jobs STORE --state cancelled` to find the held cases. Pass the
same job ID to `miniwob-requeue STORE JOB_ID` to make the original case and
seed eligible again. Cancelled cases remain part of the sealed suite, and
partial exports contain the verified episodes completed so far.

## Measure local execution attempts

```sh
webagentbench benchmark miniwob-execution-report scratch/handoff.sqlite --details > scratch/miniwob-timing.json
webagentbench benchmark miniwob-verify-execution-report scratch/handoff.sqlite scratch/miniwob-timing.json
```

The report groups actual elapsed microseconds by official task. Completed
episodes and worker failures each have measured counts, percentiles, and
coverage. A verified import or an older queue contributes its recorded
outcomes to `without_timing`. `--details` lists each measured attempt and
its evidence identity. `--cases` includes every planned case, its last
control and worker failure, and any recorded outcome or completion
measurement. Use `--shard INDEX/COUNT` for the same case positions as a
shard worker. Verification recomputes the saved report from the original
queue and compares its complete contents.

## Compare verified execution times

Unpack the same workload into two fresh queues. Each queue keeps its own
measured attempt durations. Use the same Chromium version and run the
workers sequentially under comparable local load.

```sh
webagentbench benchmark miniwob-unpack scratch/official.workload.json scratch/timing-baseline.sqlite
webagentbench benchmark miniwob-unpack scratch/official.workload.json scratch/timing-candidate.sqlite
webagentbench benchmark miniwob-work scratch/timing-baseline.sqlite --worker-timeout 30
webagentbench benchmark miniwob-work scratch/timing-candidate.sqlite --worker-timeout 30
webagentbench benchmark miniwob-compare-execution scratch/timing-baseline.sqlite \
  scratch/timing-candidate.sqlite --details > scratch/timing-comparison.json
webagentbench benchmark miniwob-verify-execution-comparison scratch/timing-baseline.sqlite \
  scratch/timing-candidate.sqlite scratch/timing-comparison.json
```

The comparison pairs measurements for identical recorded episodes with an
observed reset and the same runtime. Its signed microseconds show the
candidate duration minus the baseline for each qualifying case. The report
provides workload coverage, outcomes and worker failures for each queue,
and paired summaries overall and by official task. Completed imports,
incomplete cases, changed traces, and mismatched runtimes each have
explicit exclusions. Durations describe the local attempt. Browser
startup and batch throughput require separate measurements.

Use `compare_miniwob_execution(baseline, candidate, details=True)` and
`verify_miniwob_execution_comparison(baseline, candidate, report)` with
read-only stores to run the same checks from Python.

## Inspect queue jobs and worker interruptions

Use `miniwob-jobs` to find a case's queue state, lease expiry, and verified
outcome. The supported state filters are `queued`, `leased`, `expired`, and
`completed`.

```sh
webagentbench benchmark miniwob-jobs scratch/miniwob.sqlite --state queued
webagentbench benchmark miniwob-jobs scratch/miniwob.sqlite --state completed
```

For a supervised deadline or process exit, `worker_failure` stores the count,
latest failure kind, and recording time in Unix milliseconds. The case is
available to a replacement worker. A successful retry supplies its official
`outcome` while retaining the worker failure information. Task-level cutoffs
and rewards appear in `outcome`.

Existing version-1 SQLite queues acquire the failure table on the first
recorded worker interruption. `miniwob-verify` checks failure-record
identities along with retained episodes. Python callers can use
`store.jobs(state="queued")` on a read-only store.

## Dispatch separate MiniWoB shards

Use one manifest and a fixed shard count to give separate workers disjoint
case lists. The zero-based case position in canonical case-ID order, modulo
the count, selects the shard. Each generated manifest retains the original
suite name, task, seed, policy, and budgets. Supply the pinned fixture root
and the same runtime versions to each worker.

```sh
mkdir -p scratch/miniwob-shards
for index in 0 1; do
  shard="scratch/miniwob-shards/part-$index"
  webagentbench benchmark miniwob-shard examples/miniwob/suite.json "$index/2" > "$shard.json"
  webagentbench benchmark miniwob-init "$shard.json" "$shard.sqlite" --assets "$MINIWOB_HTML"
  webagentbench benchmark miniwob-work "$shard.sqlite" --limit 2
  webagentbench benchmark miniwob-work "$shard.sqlite"
  webagentbench benchmark miniwob-export "$shard.sqlite" > "$shard.trace.json"
done
webagentbench benchmark miniwob-merge examples/miniwob/suite.json scratch/merged-miniwob.json \
  scratch/miniwob-shards/part-1.trace.json scratch/miniwob-shards/part-0.trace.json
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/merged-miniwob.json
```

After database initialization, a replacement worker can resume from the
same SQLite file using its sealed fixtures. As each shard finishes, keep
its exported trace with the original full manifest. `miniwob-merge` verifies
each trace against the declared cases, checks the runtime and fixture hashes,
and restores the original suite order. An identical retransmission is safe.
Missing cases, conflicting outcomes, and changed runtimes fail before the
output is replaced. Merge and structural replay require only the Python
standard library. In Python, use `partition_miniwob_suite(suite, (index, count))`
and `merge_miniwob_traces(suite, fragments)`.

To transfer separate shards from a sealed queue, use the same shard
position with `miniwob-pack --shard INDEX/COUNT`. Each package contains
the selected cases and the fixture bytes they require. Its receipt includes
the original full workload ID and the shard workload ID. Keep the original
full manifest for merging.

```sh
mkdir -p scratch/miniwob-shards
for index in 0 1; do
  shard="scratch/miniwob-shards/portable-$index"
  webagentbench benchmark miniwob-pack scratch/miniwob.sqlite "$shard.workload.json" --shard "$index/2"
  webagentbench benchmark miniwob-unpack "$shard.workload.json" "$shard.sqlite"
  webagentbench benchmark miniwob-work "$shard.sqlite"
  webagentbench benchmark miniwob-export "$shard.sqlite" > "$shard.trace.json"
done
webagentbench benchmark miniwob-merge examples/miniwob/suite.json scratch/merged-portable.json \
  scratch/miniwob-shards/portable-1.trace.json scratch/miniwob-shards/portable-0.trace.json
```

`workload.partition((index, count))` returns the same dispatch package in Python.

To finish a partially completed split in a single queue, initialize it from
the full suite and import the available traces. The import checks the
fixture bytes and runtime, retains results atomically, and revokes any old
claim for an imported case. A late worker result from that claim is discarded.
Identical results already in the queue are counted separately. Use the normal
worker command to claim the outstanding cases.

```sh
webagentbench benchmark miniwob-init examples/miniwob/suite.json scratch/recover.sqlite \
  --assets "$MINIWOB_HTML"
webagentbench benchmark miniwob-import scratch/recover.sqlite scratch/miniwob-shards/part-0.trace.json
webagentbench benchmark miniwob-work scratch/recover.sqlite
webagentbench benchmark miniwob-export scratch/recover.sqlite > scratch/recovered-miniwob.json
webagentbench benchmark miniwob-replay examples/miniwob/suite.json scratch/recovered-miniwob.json
```

After initialization, import and export can run with the Python standard
library. In Python, call `MiniWoBRunStore.import_trace(trace)` with the decoded
trace.

## Share one queue across local shard workers

Workers on one machine can claim disjoint shards from the same sealed SQLite
queue. Use a common shard count. A case's position in the original suite fixes
its shard for the whole run. Each invocation's claim limit applies to the
selected shard.

```sh
webagentbench benchmark miniwob-init examples/miniwob/suite.json scratch/shared.sqlite --assets "$MINIWOB_HTML"
webagentbench benchmark miniwob-work scratch/shared.sqlite --shard 0/2 --worker-timeout 30
webagentbench benchmark miniwob-work scratch/shared.sqlite --shard 1/2 --worker-timeout 30
webagentbench benchmark miniwob-export scratch/shared.sqlite --shard 0/2 > scratch/shared-part-0.json
webagentbench benchmark miniwob-export scratch/shared.sqlite --shard 1/2 > scratch/shared-part-1.json
webagentbench benchmark miniwob-merge examples/miniwob/suite.json scratch/shared-result.json \
  scratch/shared-part-0.json scratch/shared-part-1.json
```

Use the same `--shard` with `miniwob-export --suite` to print that shard's
manifest or with `--allow-partial` to checkpoint its completed cases. An
unscoped export covers the whole queue. In Python, pass `shard=(index, count)`
to `MiniWoBRunStore.run` or `MiniWoBRunStore.export`.

To assemble the results available so far, add `--allow-partial` to
`miniwob-merge` and provide the original planned suite. The receipt reports
the planned and recorded counts. Replay the subset with `--allow-partial`,
or import it into a compatible queue and resume the remaining cases. Both
merge modes check every source trace and reject conflicting results.

## Export one row per planned case

`miniwob-cases` writes JSON Lines in canonical case order. Each row carries
the task, seed, budgets, policy type, case and reset identities, and binary
and raw rewards. Recorded cases keep their termination reason and action
count. Pending rows carry `null` rewards and action counts. Use
`--allow-partial` with an unfinished checkpoint to include every case from
the planned manifest.

```sh
webagentbench benchmark miniwob-cases scratch/planned-suite.json scratch/checkpoint.json \
  scratch/miniwob-cases.jsonl --allow-partial
webagentbench benchmark miniwob-verify-cases scratch/planned-suite.json scratch/checkpoint.json \
  scratch/miniwob-cases.jsonl --allow-partial
```

The receipt gives the table hash, number of rows, and recorded and pending
counts. Verification reconstructs the table from the verified trace. In
Python, use `write_miniwob_cases(suite, trace, path, allow_partial=True)` and
`verify_miniwob_cases(suite, trace, path, allow_partial=True)`.

## Export the action and observation chain

`miniwob-steps` writes a JSON Lines row for each verified action. The first
row of an episode includes its goal and initial observation. Every row gives
the action, the preceding observation's hash, and the resulting observation
with its raw reward. The final row records the episode's reason for stopping.

```sh
webagentbench benchmark miniwob-steps examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/text-failure-steps.jsonl --case text-failure
webagentbench benchmark miniwob-verify-steps examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/text-failure-steps.jsonl --case text-failure
```

Omit `--case` to export the action chains of the entire trace. Use
`--allow-partial` for a checkpoint and supply the planned suite. A recorded
episode with zero actions contributes to `cases_without_actions` in the
receipt. Pending cases are visible in the per-case table. Verification
streams the expected rows in order and checks their exact bytes. In Python,
use `write_miniwob_steps` and `verify_miniwob_steps` with the same options.

## Explain a recorded policy decision

The example uses a built-in reference policy, a fixed script, and typed
observation rules. Its rule-based case fills the requested text while the
field is empty and submits when the field matches. [Decision suite](../examples/miniwob/decision-suite.json)

```sh
mkdir -p scratch/decisions
suite=examples/miniwob/decision-suite.json
webagentbench benchmark miniwob "$suite" --assets "$MINIWOB_HTML" > scratch/decisions/run.json
webagentbench benchmark miniwob-explain-decision "$suite" scratch/decisions/run.json \
  rule-enter 1 > scratch/decisions/submit.json
webagentbench benchmark miniwob-verify-decision "$suite" scratch/decisions/run.json \
  scratch/decisions/submit.json
webagentbench benchmark miniwob-steps "$suite" scratch/decisions/run.json \
  scratch/decisions/steps.jsonl --decisions
webagentbench benchmark miniwob-verify-steps "$suite" scratch/decisions/run.json \
  scratch/decisions/steps.jsonl --decisions
```

Each explanation records the policy identity, the selected action, and
the observation hashes around the action. For rules it lists the evaluated
conditions in order and the first matching rule. Step and rule indices
start at zero. Add `--allow-partial` to review completed actions in
a checkpoint. Explanation, verification, and table export use existing
records and run with the Python standard library.

## Compare matched runs

Compare two saved run records with their original suite manifests. The
following example compares the direct run with the resumed queue. Structural
replay verifies each trace from disk before the comparison.

```sh
webagentbench benchmark miniwob-compare \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json \
  --details > scratch/miniwob-comparison.json
webagentbench benchmark miniwob-compare-verify \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json \
  scratch/miniwob-comparison.json
```

Pairs share the official task, seed, maximum action count, timeout, runtime,
goal, and initial observation. Shared case IDs align repetitions of the same
task contract. A single remaining case per arm can match under a different
ID. The report lists ambiguous contracts, changed budgets, and unavailable or
different resets as exclusions. Use `--details` to include the source case
IDs and reset fingerprints for each match or exclusion.

Whole-run and per-task totals include every source episode and distinguish
missing raw rewards, negative terminal scores, partial positive scores, and
truncation. Matched statistics show changes in raw reward and completed
actions alongside binary success and terminal outcome transitions.

All matched cases with the same seed belong to one cluster, including cases
from different tasks. The report gives both the case-weighted mean reward
change and the mean that weights measured seed clusters equally. The exact
sign test and interval apply to independent, non-tied cluster directions.
Use `--confidence` to change the interval level. Verification recomputes the
report with its saved options and checks the comparison and source IDs.

To compare checkpoints while either arm has pending cases, add
`--allow-partial` and supply both original planned manifests. The comparison
aligns the plans first. A planned pair with missing evidence gets a pending
reason for the affected arm. A pair contributes to reward and action changes
when both episodes are recorded under the same runtime and their observed
resets match.

The progress report gives planned, recorded, and pending case counts for each
arm. With `--details`, each row gives the planned case IDs alongside recorded
outcomes. `miniwob-compare-verify` reads the saved partial selection from the
report and recomputes it against the same four source files.

## Audit repeated runs

Run the same suite again with the same pinned runtime. The audit compares
the verified observations and outcomes at each seed. It reports changes to
the reset separately from outcome and trajectory changes at a shared reset.

```sh
webagentbench benchmark miniwob "$suite" --assets "$MINIWOB_HTML" > scratch/decisions/repeat.json
webagentbench benchmark miniwob-audit-repeats "$suite" scratch/decisions/run.json \
  scratch/decisions/repeat.json --details > scratch/decisions/repeat-audit.json
webagentbench benchmark miniwob-verify-repeat-audit "$suite" scratch/decisions/repeat-audit.json \
  scratch/decisions/repeat.json scratch/decisions/run.json
```

This walkthrough uses the policy decision suite and directory created in
the earlier decision example. The audit can read between two and 32 run
records in any order. It counts input occurrences and distinct trace IDs
separately, so two identical records have one trace ID. With
`--allow-partial`, each planned case includes an explicit count of missing
episodes. `--details` includes reset and outcome counts for every case.

## Find the first changed step

The diagnostic compares action and observation sequences after pairing
the cases on their observed resets. It reports the shared step prefix,
the first changed field, and the reward at that step. It also describes
a changed reset separately when the case cannot be paired.

```sh
webagentbench benchmark miniwob-diagnose \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json \
  --task enter-text > scratch/miniwob-diagnostics.json
webagentbench benchmark miniwob-verify-diagnostics \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json scratch/miniwob-diagnostics.json
```

Supply `--case` with a case ID from either run. With a selected case,
`--frames` includes the recorded observations around its first difference.
Action indices start at zero. A changed reset has no action index.
For unfinished runs, pass the original plans and add `--allow-partial`
to include pending cases. Verification reuses the recorded selection.

For an offline view with the two outcomes side by side, save an HTML
review. Selecting a case includes its observations around the first
change or the differing reset. The receipt gives the report ID and the
HTML file checksum.

```sh
webagentbench benchmark miniwob-diagnostics-html \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json scratch/trajectory-review.html \
  --case text-failure
```

## Check a candidate against declared quality requirements

Record the comparison requirements before evaluating the candidate.
The eight-case example requires two matched seeds, six positive candidate
outcomes, complete coverage, and no success or raw-reward regressions.
Its task-specific limits retain the coverage for the deliberate budget
cutoff and incorrect text submission. [Example criteria](../examples/miniwob/quality.json)

```sh
webagentbench benchmark miniwob-assess-quality examples/miniwob/quality.json \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json \
  --details --enforce > scratch/miniwob-quality.json
webagentbench benchmark miniwob-verify-quality examples/miniwob/quality.json \
  examples/miniwob/suite.json scratch/miniwob-run.json \
  scratch/sealed-suite.json scratch/resumed-run.json scratch/miniwob-quality.json
```

Each configured scope includes a minimum paired case count. Additional
criteria can bound excluded rows and regressions or require a minimum
seed count and candidate success count. With `--details`, the assessment
includes the recorded cases behind exclusions and regressions. For a
partially completed suite, `--allow-partial` counts pending cases as
exclusions. The same criteria apply to the available evidence.

`--enforce` returns exit status 1 when a requirement fails and still writes
the full report to standard output. Invalid inputs return status 2. The
verifier recomputes the assessment with the same criteria and verifies a
recorded pass or failure. Both commands use the standard library.

## Update the fixture pin deliberately

Treat task HTML, common scripts, and supporting assets as one snapshot. Before
adopting a newer snapshot, update the declared checksums and run the asset
audit. If a task changes its controls or grading semantics, update the typed
adapter and run matched cases against both fixture versions. Publish the
manifest identities with the results so readers can locate the matching data.

The runner serves fixture resources from an isolated local context. Task
controls use the rendered fixture's document. Each case starts in its own
browser context. Synthetic task credentials and keyboard interactions belong
to that fixture context. Use the same pinned offline files for reference-driver
checks and installed-wheel verification.
