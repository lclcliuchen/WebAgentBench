# Recover a stalled Chromium worker

Use `--worker-timeout` on Linux or macOS to bound time spent starting Chromium
and waiting for each case. The coordinator opens the browser in its own
process group and reuses it for subsequent cases within the same run.
Each case opens a fresh offline context using the saved fixture bytes.

## Run and resume an individual store

```sh
webagentbench benchmark browser-init examples/browser/dataset.json \
  examples/browser/plan.json browser.sqlite
webagentbench benchmark browser-work browser.sqlite --worker-timeout 30 --limit 2
webagentbench benchmark browser-status browser.sqlite
webagentbench benchmark browser-work browser.sqlite --worker-timeout 30
webagentbench benchmark browser-verify browser.sqlite
webagentbench benchmark browser-export browser.sqlite --trace > browser.json
```

`--worker-timeout` counts elapsed time in the coordinator. It applies once
to Chromium startup and separately to every case. The browser's per-case
action budget comes from `browser-init --timeout-ms`. Give the worker time to
open and close the context in addition to the planned case budget. Each
supervised Chromium worker uses one renderer and disables GPU acceleration.

When a worker exceeds its deadline, the coordinator terminates that process
group and releases its own claim. `browser-status` shows the interrupted case
as queued and `browser-work` can pick it up immediately. Completed outcomes
and recorded abstentions remain available. A browser action timeout observed
inside a responsive worker is a saved abstention and follows `--retry-failed`.

The coordinator verifies the captured configuration and Chromium version
before claiming work. It verifies the case identity and typed outcome before
publishing a result with the existing SQLite lease. During supervised
execution, the coordinator renews the claim while it waits for the child.
`--lease-seconds` controls how long a stalled or interrupted coordinator can
hold the job after its last renewal. `--worker-timeout` controls how long a
responsive coordinator waits for the child. With inline execution, choose a
lease long enough to cover the case.

If the coordinator process is killed, a dedicated watcher terminates its
supervised worker group, including Chromium and the driver. The queue keeps
the interrupted claim until its last lease expires. After expiry,
`browser-status` shows the case as eligible for reclamation. Run the worker
again to finish it with a fresh context. The same recovery applies to the
[BrowserGym Core queue](browsergym-queue.md) and
[official MiniWoB queue](miniwob-validation.md#supervise-a-local-miniwob-worker).

## Use a deadline in a study

```sh
webagentbench benchmark study init examples/browser/study-dag.json browser-study
webagentbench benchmark study prepare browser-study
webagentbench benchmark study run browser-study --workers 2 --worker-timeout 30
webagentbench benchmark study report browser-study --details
```

The study's worker count still limits concurrent members, and `--limit`
still limits aggregate case claims. An interrupted member releases its
current claim. Resuming checks verified prerequisite results before running
dependent members. The deadline affects orchestration only. Completed traces
have the same format and can be compared or replayed normally.
