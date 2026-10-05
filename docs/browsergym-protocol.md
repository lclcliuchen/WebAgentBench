# Predeclare BrowserGym development and evaluation cohorts

Use a single protocol to freeze the fixture plan, task templates, policy
variants, and phase seeds. Each phase expands every task template across its
assigned seeds. Both phases inherit the same action inventory, budgets,
goals, and policy overrides. A change to either seed assignment or a
template changes the protocol identity and the resulting study schedules.

The [stock and routing protocol](../examples/browsergym/protocol.json) uses
development seeds 100 and 101 and evaluation seeds 102 and 103. Run it with
the installed BrowserGym extra and Chromium.

```sh
for phase in development evaluation
do
  webagentbench benchmark browsergym-protocol-compile examples/browsergym/protocol.json \
    "$phase" > "$phase-study.json"
  webagentbench benchmark browsergym-study-init examples/browsergym/dataset.json \
    examples/browsergym/plan.json "$phase-study.json" "$phase.db"
  webagentbench benchmark browsergym-work "$phase.db" --limit 4
  webagentbench benchmark browsergym-work "$phase.db"
  webagentbench benchmark browsergym-export "$phase.db" "$phase-trace.json"
done

webagentbench benchmark browsergym-protocol-audit examples/browsergym/protocol.json \
  development-trace.json evaluation-trace.json --details > reset-audit.json
webagentbench benchmark browsergym-protocol-verify-audit examples/browsergym/protocol.json \
  development-trace.json evaluation-trace.json reset-audit.json
```

The audit validates the schedule and pinned runtime for both archives. It
compares within-task resets using the typed DOM values, accessible names,
status, and answer. Each detailed row shows matching development seeds
and repeated resets at other evaluation seeds. The report counts evaluation
cases with any arm matching a development state. Compile, audit, and report
verification run offline.

All four evaluation cases in the stock and routing example repeat observed
development states because both fixtures vary by seed parity. Inspect the
audit before interpreting a seed-disjoint comparison as evidence about unseen
observations. The [paired inference workflow](browsergym-inference.md) measures
policy effects within a phase on the common verified reset cohort.

## Split larger phases into bounded studies

Version 2 protocols declare `seeds_per_block`. Each block keeps every task
and policy arm for its assigned seeds, and uses the normal BrowserGym suite
limits. Blocks follow the order of the seed list and start at index zero.

```sh
fixtures=examples/browsergym
work=$(mktemp -d)
python - "$fixtures/protocol.json" "$work/protocol.json" <<'PY'
import json
import sys
from pathlib import Path

protocol = json.loads(Path(sys.argv[1]).read_text())
protocol.update(schema_version=2, seeds_per_block=2)
protocol["seeds"]["evaluation"] = [241, 257, 271, 281, 313, 331, 349]
Path(sys.argv[2]).write_text(json.dumps(protocol), encoding="utf-8")
PY
webagentbench benchmark browsergym-protocol-blocks "$work/protocol.json" evaluation
```

Compile the named block, then use the [study queue](browsergym-study.md) to
run it. This example schedules 12 cases in the development block and 12, 12,
12, and six cases in the four evaluation blocks.

```sh
webagentbench benchmark browsergym-protocol-compile "$work/protocol.json" evaluation \
  --block 0 > "$work/evaluation-0-study.json"
webagentbench benchmark browsergym-study-init "$fixtures/dataset.json" \
  "$fixtures/plan.json" "$work/evaluation-0-study.json" "$work/evaluation-0.db"
webagentbench benchmark browsergym-work "$work/evaluation-0.db" --worker-timeout 20
webagentbench benchmark browsergym-export "$work/evaluation-0.db" "$work/evaluation-0.json"
```

After exporting the remaining blocks, pass their archives in block order.
The audit checks the complete schedules, then searches for reused semantic
resets across all blocks and both phases.

```sh
webagentbench benchmark browsergym-protocol-audit "$work/protocol.json" \
  "$work/development-0.json" "$work/evaluation-0.json" \
  --evaluation-block "$work/evaluation-1.json" --evaluation-block "$work/evaluation-2.json" \
  --evaluation-block "$work/evaluation-3.json" --details > "$work/block-audit.json"
```

## Analyze the verified evaluation phase

```sh
webagentbench benchmark browsergym-protocol-infer "$work/protocol.json" evaluation \
  "$work/evaluation-0.json" --block "$work/evaluation-1.json" \
  --block "$work/evaluation-2.json" --block "$work/evaluation-3.json" \
  --development-archive "$work/development-0.json" --cluster seed-and-reset \
  --details > "$work/phase-analysis.json"
webagentbench benchmark browsergym-protocol-verify-inference "$work/protocol.json" \
  "$work/evaluation-0.json" "$work/phase-analysis.json" --block "$work/evaluation-1.json" \
  --block "$work/evaluation-2.json" --block "$work/evaluation-3.json" \
  --development-archive "$work/development-0.json"
```

The default calculation groups paired outcomes by seed. `--cluster
seed-and-reset` also groups seeds connected by a shared semantic reset on a
task. It averages the seed effects within each resulting group and flips each
group's sign once in the paired test. The report records the group membership.

In the example, the observation policy passes all 14 evaluation cases and
the fixed policy passes none. The seven seeds form one connected group, so
the two-sided paired probability for this comparison is 1. All 14 cases also
reuse a development reset. Adding `--novel-only` excludes them and reports
zero matched cases. The analysis keeps these measured outcomes and exclusions
in the evidence.

## Resume a complete phase from one workspace

```sh
webagentbench benchmark browsergym-protocol-init "$work/protocol.json" evaluation \
  "$fixtures/dataset.json" "$fixtures/plan.json" "$work/phase-workspace"
webagentbench benchmark browsergym-protocol-work "$work/phase-workspace" --limit 13 --dry-run
webagentbench benchmark browsergym-protocol-work "$work/phase-workspace" \
  --limit 13 --run-timeout 60 --worker-timeout 20
webagentbench benchmark browsergym-protocol-status "$work/phase-workspace"
webagentbench benchmark browsergym-protocol-work "$work/phase-workspace" --worker-timeout 20

for block in 0 1 2 3
do
  webagentbench benchmark browsergym-protocol-export "$work/phase-workspace" \
    "$block" "$work/workspace-evaluation-$block.json"
done
```

The workspace stores the protocol, fixtures, and package versions in the
catalog. It prepares and runs one block at a time. The claim limit and batch
deadline apply across block boundaries. When a deadline interrupts a case,
the active claim returns to its block while earlier results stay committed.
Use `--block` to run one planned block alone.
An inline run reuses one Chromium process across ready blocks and opens a
fresh context for each case. If Chromium disconnects, the next eligible
block opens a fresh browser. Runs with a deadline supervise the worker
process group bound to each block.
`--dry-run` lists the jobs selected under the shared claim limit and retry
options without preparing any blocks or starting Chromium. For this new
workspace, the limit of 13 selects 12 cases from block zero and one from block
one.

Use `browsergym-protocol-import WORKSPACE BLOCK ARCHIVE` to continue from a
verified block archive created elsewhere. The importer checks the scheduled
case definitions, fixtures, and Chromium version before adopting evidence.
The exported traces have the same format as the inputs to protocol audit and
inference. `BrowserGymProtocolStore` provides the same operations in Python.

## Dispatch a sealed phase to separate workers

Pack the phase once and use the same file to create independent workspaces.
The package carries the fixtures, dataset, protocol, and expected runtime
versions. Each worker derives its block schedules from this definition.

```sh
webagentbench benchmark browsergym-protocol-pack "$work/phase-workspace" "$work/evaluation-workload.json"
webagentbench benchmark browsergym-protocol-init-workload "$work/evaluation-workload.json" "$work/worker-a"
webagentbench benchmark browsergym-protocol-init-workload "$work/evaluation-workload.json" "$work/worker-b"
webagentbench benchmark browsergym-protocol-work "$work/worker-a" --block 0 --worker-timeout 20
webagentbench benchmark browsergym-protocol-work "$work/worker-b" --block 1 --worker-timeout 20
```

Packing and initializing the workload use the standard package. Install the
BrowserGym dependencies on each machine that executes cases. The workload
contains planned work. Use a checkpoint to transfer completed cases.

## Merge verified phase progress

```sh
webagentbench benchmark browsergym-protocol-checkpoint "$work/worker-a" "$work/worker-a.jsonl"
webagentbench benchmark browsergym-protocol-checkpoint "$work/worker-b" "$work/worker-b.jsonl"
webagentbench benchmark browsergym-protocol-merge-checkpoints "$work/merged.jsonl" \
  "$work/worker-a.jsonl" "$work/worker-b.jsonl"
webagentbench benchmark browsergym-protocol-verify-checkpoint "$work/merged.jsonl"
webagentbench benchmark browsergym-protocol-restore "$work/merged.jsonl" "$work/converged"
webagentbench benchmark browsergym-protocol-work "$work/converged" --limit 1 --dry-run
```

This merges the 24 cases from the first two blocks. The other 18 cases are
available in the restored workspace. A checkpoint also works when a worker
stopped partway through a block. The receipt gives the planned and completed
case counts for every block. Merge preserves each verified case once and
rejects conflicting evidence before publishing the destination. Restoring a
checkpoint again reuses the same verified rows. Local lease state, execution
timings, and attempt histories stay in the original workspaces.

`BrowserGymProtocolWorkload` exposes the sealed phase and its block inputs.
`BrowserGymProtocolCheckpoint.load()` verifies a checkpoint offline.
`BrowserGymProtocolStore.checkpoint()` and `restore_checkpoint()` exchange
progress, and `merge_browsergym_protocol_checkpoints()` joins separate local
outputs.

## Hold out task families during development

Schema version 3 adds ordered `phase_tasks` lists to the seeded protocol.
The compiler keeps each task's original template identity and applies the
same predeclared policy overrides wherever that task runs. The task split
appears in `browsergym-protocol-blocks` before execution. The audit counts
evaluation-only task families separately from new reset states on shared
tasks.

```sh
heldout="$work/task-holdout"
python examples/browsergym/task-holdout.py "$heldout"
webagentbench benchmark browsergym-protocol-blocks "$heldout/protocol.json" evaluation
webagentbench benchmark browsergym-protocol-infer "$heldout/protocol.json" evaluation \
  "$heldout/evaluation-0.json" --block "$heldout/evaluation-1.json" \
  --task-scope held-out --cluster seed-and-reset --details
```

The bundled example runs six development episodes on the stock fixture and
12 evaluation episodes across stock and routing. Both routing pairs are
held out during development. Both stock pairs repeat a development reset.
The example's held-out report retains two pairs. Its report for `--task-scope
shared --novel-only` retains zero and records each exclusion. That reset
filter uses both original development archives, supplied with separate
`--development-archive` options.

To verify the saved held-out comparison with its original settings, run

```sh
webagentbench benchmark browsergym-protocol-verify-inference "$heldout/protocol.json" \
  "$heldout/evaluation-0.json" "$heldout/held-out-tasks.json" \
  --block "$heldout/evaluation-1.json" \
  --development-archive "$heldout/development-0.json" \
  --development-archive "$heldout/development-1.json"
```
