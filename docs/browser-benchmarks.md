# Run local browser benchmarks

Run the commands from the repository root.

Use the browser extra to replay a fixed sequence of actions in fresh headless Chromium contexts. The checkout includes an order-review benchmark with a form, numeric calculation, input value, checkbox state, and navigation between local pages.

```sh
python -m pip install -e '.[browser]'
python -m playwright install --only-shell chromium
webagentbench benchmark browser examples/browser/dataset.json examples/browser/plan.json > predictions.json
webagentbench benchmark evaluate examples/browser/dataset.json predictions.json --details --require-complete
```

The browser install selects Playwright's Chromium headless shell. CI and Linux environments can add `--with-deps` to install system packages as well. [Playwright browser setup](https://playwright.dev/python/docs/browsers#chromium-headless-shell)

## Define a fixed-action browser plan

A browser plan has `schema_version: 1` and the `dataset_id` from `webagentbench benchmark describe`. Its `fixtures` list gives each file's relative `path` and lowercase `sha256` digest. Use the plan directory or pass `--fixture-root` to specify another local directory. Include each HTML page and its linked JavaScript, stylesheet, and image files. WebAgentBench verifies the bytes at load time and serves those snapshots from memory in an offline browser context. Use HTML and scripts you control. See the [example plan](../examples/browser/plan.json).

Each task binds a dataset case `id` to a starting `page`, an ordered list of `actions`, and a final `observation`. The plan can select a subset of dataset cases. The scorer counts other cases as missing. Both actions and observations target elements by their `data-testid` attribute.

| Action `type` | Behavior |
| --- | --- |
| `click` | Activate a unique target, including a link to a listed HTML page |
| `fill` | Set an input to the provided string `value` |
| `select` | Choose the option whose value matches the provided string `value` |
| `check`, `uncheck` | Set a checkbox state. `check` also selects a radio option. |

| Observation `type` | Recorded answer |
| --- | --- |
| `text` | A visible element's rendered text |
| `value` | An input, select, or textarea's value |
| `number` | A finite JSON number parsed from rendered text |
| `checked` | The integer 1 when checked and 0 when unchecked |

Fixtures accept exact GET requests for listed local paths and the expected resource type. The context blocks service workers, WebSockets, and requests for other resources, and disables downloads. The browser starts with a fresh context for every case. Timed-out actions and invalid observations become abstentions, preserving the other results. A case can run up to 32 actions and has a 10-second default deadline, configurable through `--timeout-ms`.

Pass `--trace` to get a JSON record with the plan digest, Chromium version, per-case observed values, number of completed actions, and any failed stages. Use the trace's `predictions` field for scoring. The plan digest reflects changes to fixture bytes and action order. In Python, call `run_browser_benchmark(dataset, BrowserPlan.load(path))` and pass the returned `predictions` to `evaluate_predictions`.

## Run and replay observation-driven episodes

A plan with `schema_version: 2` uses a finite-state policy for each case. Every step observes named DOM values and chooses an action based on those observations. The example copies a reference into a form, counts to a numeric goal, and navigates to a detail view. [Example episode plan](../examples/browser/episodes/plan.json)

```sh
webagentbench benchmark browser examples/browser/episodes/dataset.json examples/browser/episodes/plan.json --trace > episodes.json
webagentbench benchmark browser-replay examples/browser/episodes/dataset.json examples/browser/episodes/plan.json episodes.json
webagentbench benchmark browser-replay examples/browser/episodes/dataset.json examples/browser/episodes/plan.json episodes.json --rerun
```

An episode declares its starting `page`, an action budget `max_steps` from 1 to 32, and `observations` with unique `name` fields. An observation with `optional: true` yields null when its target is absent or hidden. The `result` names the observation to score when the episode succeeds.

The `policy` declares an `initial_state` and ordered rules within each state. A rule selects an `action` and a `next_state` when all its `when` conditions match. The first matching rule wins. A final rule with `when: []` is a fallback. Conditions reference an observation and an `op`. Use `eq` or `ne` for typed equality, `lt`, `le`, `gt`, or `ge` for numbers, `contains` for text, or `present` and `missing` to test availability. A `fill` or `select` action can use `value_from` to take its value from a named observation.

The runner checks the optional `failure` conditions, then the `success` conditions, on each observation frame. These checks include the initial frame and the frame after the final allowed action. Terminal success earns reward 1 and emits the observed answer. Terminal failure, exhausted budgets, unavailable action values, unmatched policy rules, and browser errors earn reward 0 and emit an abstention. The dataset scorer evaluates successful answers independently. Per-case trace steps include the state, fixture page, values, and resolved action, plus `terminated` and `truncated` flags at the episode level.

`browser-replay` recomputes decisions, terminal reasons, rewards, and predictions from the saved steps. `--rerun` also opens fresh Chromium contexts and compares the recorded values, actions, and terminal outcomes with a new execution on the same browser version. In Python, use `replay_browser_trace(dataset, plan, trace, rerun=True)` with the saved JSON object. The SQLite worker, verification, export, and scoring commands also support episode plans.

## Compare two browser runs

Save a trace for each policy with `browser --trace` or `browser-export --trace`.
Use the same dataset, fixture contents, Chromium version, and timeout for both
runs.

```sh
webagentbench benchmark browser examples/browser/dataset.json examples/browser/plan.json \
  --trace > baseline-trace.json
webagentbench benchmark browser examples/browser/dataset.json examples/browser/study-candidate-plan.json \
  --trace > candidate-trace.json
webagentbench benchmark browser-compare examples/browser/dataset.json \
  examples/browser/plan.json baseline-trace.json \
  examples/browser/study-candidate-plan.json candidate-trace.json --details
```

The candidate uses a different order quantity. The report includes the
resulting change to the calculated total and the unchanged cases.

The report verifies both runs and counts improvements and regressions overall
and within each task group. It keeps runtime errors and terminal failures
visible alongside dataset scores. Use `--allow-partial` for exports with
pending cases. Missing outcomes are excluded from paired statistics, and the
exact McNemar test assumes independent pairs. The Python equivalent is
`compare_browser_runs(dataset, baseline_plan, baseline_trace, candidate_plan, candidate_trace)`.

## Resume or shard a browser run

Initialize a SQLite browser store to save the dataset, manifest, timeout, and exact fixture contents together. A worker can run from that store after the original files move.

```sh
webagentbench benchmark browser-init examples/browser/dataset.json examples/browser/plan.json browser.sqlite
webagentbench benchmark browser-work browser.sqlite --limit 1
webagentbench benchmark browser-status browser.sqlite
webagentbench benchmark browser-work browser.sqlite
webagentbench benchmark browser-verify browser.sqlite
webagentbench benchmark browser-export browser.sqlite > predictions.json
webagentbench benchmark browser-score browser.sqlite --details --require-complete
```

Run `browser-work` from two terminals on the same machine to share work. Each process starts one headless browser and uses a fresh context for each case. The first worker binds the store to its Chromium version. Other workers use the same version. Each worker holds a brief SQLite write transaction for its claim and result, and runs the browser between those transactions. [SQLite transactions](https://sqlite.org/lang_transaction.html)

Workers can share the whole queue or claim disjoint shards. For two fixed shards, start one worker with `--shard 0/2` and the other with `--shard 1/2`. Each case belongs to the shard whose index equals its zero-based position modulo the shard count. Positions use sorted case IDs, so reordering a manifest preserves assignment. Export combines committed results from all shards in the same canonical order as a serial run.

A worker stops when its shard has no claimable work or when it reaches `--limit`. A graceful interruption releases the current claim. If a worker exits abruptly, another worker can reclaim its task after the lease expires. The default lease is 90 seconds and `--lease-seconds` changes it. Once a task has been reclaimed, any result from the older claim is discarded. Use `browser-work --retry-failed` to requeue saved failures in the selected shard. Retry attempts retain their original counts.

Pass `--worker-timeout SECONDS` on POSIX to supervise Chromium startup and
each claimed case in a separate process group. A stalled worker leaves its
current case pending. See [recovering a stalled worker](browser-workers.md).

`browser-verify` checks the SQLite file, snapshot, task identities, and outcome hashes. Export and scoring verify the saved results and ordinarily require all planned cases to finish. Pass `--allow-partial` to include the results currently committed. Pending cases are missing and failed cases are abstentions when scored. `browser-export --trace` writes the same trace schema as a direct browser run.

## Inspect a saved trace in HTML

```sh
webagentbench benchmark browser examples/browser/episodes/dataset.json \
  examples/browser/episodes/plan.json --trace > episode-trace.json
webagentbench benchmark browser-html examples/browser/episodes/dataset.json \
  examples/browser/episodes/plan.json episode-trace.json episode-report.html
```

Open the report locally to see scoring coverage and expand individual cases to inspect expected values, actual values, stop reasons, and ordered observations and decisions. The command verifies the trace against the original dataset and fixture snapshot before replacing the output file. Pass `--allow-partial` to display missing cases from a partial export. The report has no scripts or external assets. Use `write_browser_report(dataset, plan, trace, stream)` to write it from Python.

## Capture visual evidence from local episodes

```sh
webagentbench benchmark browser-capture examples/browser/visual/dataset.json \
  examples/browser/visual/plan.json examples/browser/visual/spec.json visual.zip
webagentbench benchmark browser-visual-frame visual.zip put-toggle 0 first-frame.png
webagentbench benchmark browser-replay-visual visual.zip
```

Capture the same inputs a second time to check repeatability, then compare
the two archives in an offline review with paired screenshots and target
bounds.

```sh
webagentbench benchmark browser-capture examples/browser/visual/dataset.json \
  examples/browser/visual/plan.json examples/browser/visual/spec.json visual-repeat.zip
webagentbench benchmark browser-visual-html visual.zip visual-repeat.zip visual-review.html \
  --case put-toggle
```

The report includes each frame that changed or lacks a comparable partner.
Pixel comparisons require the same dataset, runtime, viewport, and fixture
page. Geometry reports use CSS pixels. Omit `--only-changes` to include matched
frames that replay identically. Select one or more cases with repeated `--case`
arguments when a large review exceeds the HTML byte limit. Use
`write_browser_visual_report` to render to a text stream from Python.

The visual specification sets the viewport and names fixture controls by
`data-testid` and optional role. An archive binds lossless PNGs and visible
geometry to recorded episode steps, the runtime, and captured fixture bytes.
Replay uses those verified inputs and compares the new screenshots and target
geometry. Use `browser-compare-visual` to compare two saved archives. It
reports pixel and geometry changes and identifies runtime, viewport, or step
differences that affect the comparison.

The Python API includes `BrowserVisualSpec`, `capture_browser_visual`, and
`BrowserVisualEvidence.load`. Use `.png(case_id, step)` to read an original
image, with step numbers starting at zero.

## Run and replay browser policy decisions

Browser policies receive typed observations from sealed local fixtures and a
finite set of action IDs. Each decision chooses one declared action or abstains.
The recorded provider looks up the exact request ID, which binds the observation
values, available choices, and call position.

```sh
webagentbench benchmark browser-policy examples/browser/visual/dataset.json \
  examples/browser/visual/plan.json examples/browser/policy/spec.json \
  examples/browser/policy/responses.json policy.json
webagentbench benchmark browser-replay-policy policy.json --rerun
```

Use `browser-policy-http` with an explicit Chat Completions endpoint that supports
JSON-object responses and `max_completion_tokens`. Set the bearer token in the
environment variable named by `--api-key-env`, or omit that flag for a local
endpoint that accepts unauthenticated requests. Plain HTTP requires a literal
loopback address. Network endpoints use verified HTTPS. [Chat Completions request and response fields](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)

```sh
webagentbench benchmark browser-policy-http examples/browser/visual/dataset.json \
  examples/browser/visual/plan.json examples/browser/policy/spec.json policy.json \
  --endpoint http://127.0.0.1:8000/v1/chat/completions --model local-model
```

The HTTP adapter sends typed fixture observations and allowed action IDs to the
configured model. It validates one complete JSON decision, enforces response
size and request deadlines, and leaves the browser within the same local fixture
scope. Use `--request-timeout-ms` to set the request deadline and `--timeout-ms`
for the whole case. Each request uses the earlier deadline.
Set `--max-completion-tokens 64` to request a shorter response for each
decision. The default is 256, and accepted settings range from 1 to 256.

Add `--visual-viewport WIDTHxHEIGHT` to send one lossless viewport PNG with each
model decision. Use a vision-capable endpoint. The screenshot is sent as an
inline image input. The request ID binds its SHA-256, dimensions, and byte
count to the typed observations and allowed actions. The runner checks the same
fixture page and observations during capture, then checks the screenshot again
before applying the selected action. Viewports allow up to 307,200 pixels and
each PNG can contain up to 256 KiB. [Chat Completions image inputs](https://developers.openai.com/api/docs/guides/images-vision?api-mode=chat)

```sh
webagentbench benchmark browser-policy-http examples/browser/policy-visual/dataset.json \
  examples/browser/policy-visual/plan.json examples/browser/policy-visual/spec.json palette.json \
  --endpoint http://127.0.0.1:8000/v1/chat/completions --model local-vision-model \
  --visual-viewport 320x200
```

The portable archive stores fixture bytes, typed requests and decisions, and
the verified trace. Visual archives also contain the PNGs by checksum. The
bearer token stays in the HTTP transport.
`browser-replay-policy` reconstructs the action sequence and verifies the
trace. Use `--rerun` to exercise the captured decisions in local Chromium
offline and match the screenshot bytes for visual runs.

Use `--record-usage` to save provider-reported token counts with each verified
decision. [Model usage reports](browser-policy-usage.md) show case outcomes,
explicit price estimates, and usage differences on matched browser resets.
