# Resume a sealed BrowserGym suite

Use the local queue to run a scripted or observation-policy suite in batches.
Each worker runs one headless Chromium process and opens a fresh browser context
for each case. The store copies the dataset, case order, seeds, action budgets,
fixture byte hashes, and fixture files at initialization. The first worker also
records the Chromium version. Later workers require the same package and browser
versions.

```sh
python -m pip install -e '.[browsergym]'
python -m playwright install chromium

webagentbench benchmark browsergym-init examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/suite.json workload.db
webagentbench benchmark browsergym-work workload.db --limit 2
webagentbench benchmark browsergym-status workload.db
webagentbench benchmark browsergym-verify workload.db
webagentbench benchmark browsergym-work workload.db
webagentbench benchmark browsergym-export workload.db trace.json
webagentbench benchmark browsergym-replay trace.json
```

You can move the original fixture directory after initialization. Chromium
loads the copied fixtures through the local route interceptor. Each case
publishes its complete actions, outcomes, and referenced screenshots in one
transaction. `--limit` counts claimed cases. If a worker exits abruptly, its
claim becomes available when the lease expires. The lease defaults to 90
seconds and can be set with `--lease-seconds`. A reclaimed case starts from
its original seed, and the old claim can no longer publish a result.

An execution error records its category in the queue and discards the incomplete
case evidence. If Chromium is still connected, the worker continues with the next
case. The queue records failure entries separately from native task results.

```sh
webagentbench benchmark browsergym-status workload.db
webagentbench benchmark browsergym-work workload.db --retry-failed --max-attempts 3
```

Each invocation tries a case at most once. The attempt limit counts recorded
execution failures across invocations. An expired lease becomes available again
without recording an execution failure. Status reports queued, leased, expired,
failed, and completed cases and shows the latest error category for each
affected case. Verification checks the failure entries, fixture hashes, runtime
bindings, and the relationship between screenshots, actions, and native rewards.
`browsergym-status` and `browsergym-verify` work without installing the optional
browser packages.

## Take a live queue checkpoint

Create a single SQLite file while the original queue is running. It retains
the sealed workload, committed cases and screenshots, worker failures,
control transitions, and attempt timings. Active claims are cleared from
the checkpoint and stay valid in the original queue.

```sh
webagentbench benchmark browsergym-checkpoint workload.db checkpoint.db > checkpoint-receipt.json
webagentbench benchmark browsergym-verify-checkpoint checkpoint.db checkpoint-receipt.json
webagentbench benchmark browsergym-work checkpoint.db --retry-failed --worker-timeout 30
webagentbench benchmark browsergym-export checkpoint.db checkpoint-trace.json
webagentbench benchmark browsergym-replay checkpoint-trace.json
```

The destination must be unused. The receipt records the verified inventory,
the file SHA-256, and the number of copied leases cleared during capture.
Checkpoint creation and verification use the Python standard library.
The copied queue can run on its own with the recorded package and Chromium
versions. A running original queue can continue to commit cases after
the snapshot.

In Python, open `BrowserGymRunStore(path, readonly=True)` and call
`store.checkpoint(destination)`. Call `store.verify_checkpoint(receipt)`
on the detached copy before resuming work there.

With a small claim limit, use `--retry-order fewest-failures` to admit untried
cases ahead of retries. Cases with the same number of failures keep their
relative suite order, and `--max-attempts` still caps eligible retries. The
default is suite order. Both settings export verified results in the order of
the sealed suite.

```sh
webagentbench benchmark browsergym-work workload.db --limit 2 --retry-failed \
  --retry-order fewest-failures --max-attempts 3 --dry-run
webagentbench benchmark browsergym-work workload.db --limit 2 --retry-failed \
  --retry-order fewest-failures --max-attempts 3
```

`--dry-run` uses the same retry, shard, and limit rules as the worker. The
report gives the number of eligible cases, the selected job IDs and seeds, and
the prior failure count for each job. It reads the current queue without
reserving jobs or starting Chromium. Use `BrowserGymRunStore.preview()` for
the same selection in Python.

On POSIX, set a worker deadline to supervise Chromium in a separate process
group. The limit applies independently to startup and each case.

```sh
webagentbench benchmark browsergym-init examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/suite.json supervised.db
webagentbench benchmark browsergym-work supervised.db --worker-timeout 20 --limit 4
webagentbench benchmark browsergym-work supervised.db --worker-timeout 20 --retry-failed
```

When the child exceeds the deadline, the parent terminates the child's process group
and logs `worker_deadline`. A child that closes its connection early records
`worker_exited`. A later worker starts with fresh browser state. Verified
cases keep their existing outcomes and restart uses the original seed.
The parent renews each supervised claim while it waits for a response. The
lease controls when another process can reclaim the case after renewals stop.
The deadline still applies even if another SQLite connection holds a write lock.

## Bound a complete worker batch

```sh
webagentbench benchmark browsergym-work supervised.db --run-timeout 60 --worker-timeout 20
webagentbench benchmark browsergym-status supervised.db
webagentbench benchmark browsergym-work supervised.db --worker-timeout 20
```

On POSIX, `--run-timeout` gives all Chromium workers in the batch one elapsed
time budget. When it expires, the coordinator stops supervised browser work
and reports `run_deadline_reached`. Completed cases remain committed. An
interrupted case returns to the queue without recording a case failure, so a
later worker can start that case from its original seed. A shorter
`--worker-timeout` still applies independently to startup and each case.
If you supply only `--run-timeout`, its value also becomes the worker deadline.
Database work and process cleanup can finish after the browser deadline.

## Inspect elapsed execution

```sh
webagentbench benchmark browsergym-execution-report workload.db
webagentbench benchmark browsergym-execution-report workload.db --shard 0/2 --details --cases > timings.json
```

The report reads verified queue records without launching Chromium. It groups
completed cases and execution failures by task and shows how many recorded
outcomes have measured durations. `without_timing` counts imported results and
older outcomes without local measurements. The summaries show totals, the
range, and nearest-rank p50 and p95 in microseconds for measured attempts.
`--details` includes timed attempts in case order, with their seeds, attempt
numbers, outcome checksums, and failure categories when applicable.
`--cases` includes every planned case in the shard, with the recorded outcome
and separate timing coverage for completion and failed attempts. It also shows
pending and cancelled cases. Imported outcomes keep their native reward and
dataset grade and leave the completion timing empty.

Each duration measures case execution through its returned outcome or error.
It includes IPC for supervised workers. Browser startup, outcome verification,
database writes, and gaps between cases happen outside that interval. Durations
add across attempts, including overlapping attempts from separate workers.
Completion means a verified native case result was saved. The portable trace
still carries the native grade and step-limit outcome.

Use `BrowserGymRunStore.execution_report(include_cases=True)` in Python. The
[execution timing example](../examples/browsergym/execution-timing.py) runs a
queue in two batches and restores its exact trace into a second queue, where
imported results are reported with no local duration.

## Coordinate and cancel jobs on one machine

`--workers 2` starts at most two supervised Chromium processes on POSIX. They
use separate SQLite connections to the same local queue. The claim limit covers
both workers and each job is attempted at most once per invocation. When you
omit `--worker-timeout`, a two-worker run uses a 60-second deadline per startup
and case.

```sh
webagentbench benchmark browsergym-init examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/suite.json parallel.db
webagentbench benchmark browsergym-jobs parallel.db
job_id=$(webagentbench benchmark browsergym-jobs parallel.db | python -c \
  'import json, sys; print(next(item["job_id"] for item in json.load(sys.stdin)["jobs"] if item["case_id"] == "stock-limit-success"))')
webagentbench benchmark browsergym-cancel parallel.db "$job_id"
webagentbench benchmark browsergym-work parallel.db --workers 2 --limit 2
webagentbench benchmark browsergym-requeue parallel.db "$job_id"
webagentbench benchmark browsergym-work parallel.db --workers 2
```

The job ID binds the position and case to the sealed workload. Cancelling a job
revokes its lease and records a control event. A supervised worker sees the
revocation, terminates its child, and discards that attempt. Other workers can
continue. A worker running in the same process discards any late result when
its case returns. Requeue uses the original seed, and a job with an earlier
execution failure still follows `--retry-failed`.

`browsergym-jobs` shows each state and last control event. `browsergym-verify`
checks the control history and counts its events. The complete benchmark archive
contains committed case evidence in suite order.

Export requires every planned case by default. Use `--allow-partial` to export
the completed cases from a queue with at least one recorded outcome. The
portable archive preserves suite order. Successes, incorrect actions,
and step-limit cutoffs include their original observations and flags. Use
`browsergym-replay` to verify the archive offline or `--rerun` to compare it
with a fresh BrowserGym run. [BrowserGym comparison guide](browsergym-comparison.md)

The equivalent Python entry point is `BrowserGymRunStore`.

```python
from pathlib import Path

from webagentbench import BenchmarkDataset, BrowserGymRunStore, BrowserGymSuite, BrowserPlan

examples = Path("examples/browsergym")
with BrowserGymRunStore(Path("workload.db"), create=True) as store:
    store.initialize(
        BenchmarkDataset.load(examples / "dataset.json"),
        BrowserPlan.load(examples / "plan.json"),
        BrowserGymSuite.load(examples / "suite.json"),
    )
    store.run()
    store.verify()
    store.export().save(Path("trace.json"))
```
