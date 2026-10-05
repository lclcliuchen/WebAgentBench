# Run a model inside sealed BrowserGym cases

Model runs use the same fixture plans, registrations, action inventory and
seeded native reward lifecycle as scripted BrowserGym runs. Inference gets the
declared goal, typed DOM values, bounded accessibility names and finite action
IDs. Add `--visual` to also send the exact native viewport PNG. The browser
stays inside the offline fixture context. The Chat Completions endpoint runs
in the transport outside that context.

## Capture a run

Use the [BrowserGym extra](browsergym.md#run-sealed-local-browsergym-registrations)
and the corresponding Chromium installation. Run a model endpoint that accepts
the typed JSON decision protocol described in the
[browser policy guide](browser-benchmarks.md#run-and-replay-browser-policy-decisions).

```sh
webagentbench benchmark browsergym-model-http examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/policy-suite.json model.json \
  --endpoint http://127.0.0.1:8001/v1/chat/completions --model fixture-policy \
  --visual --record-usage --max-calls 20 --max-case-calls 4 --checkpoint decisions.sqlite
```

The model controls the suite's sequence by choosing one declared action ID or
sending a null action to abstain. Before applying a selection, the environment
captures another observation and requires the same DOM values, accessibility
rows and viewport hash. A stale response stops the run before its action is
applied. The model cannot submit selectors, scripts, URLs or action arguments.

An exchange uses the earlier of its request deadline and the case deadline.
Each accepted response, including an abstention, consumes one call. A case can
also stop at its declared step limit, a native task termination, or a model
call limit. The archive records each stop reason alongside the native trace.
`--prices` accepts the same [rate card](browser-policy-usage.md) as ordinary
browser policy runs. It captures provider-reported token usage and totals for
the completed archive under those rates.

## Set reported-token thresholds

Add `--max-reported-tokens 45` to the HTTP capture command to stop starting
requests once the run reaches 45 reported tokens. Set
`--max-case-reported-tokens 35` to give each case its own threshold. Either
option enables usage capture. A value of zero skips all requests in that
scope.

Use `--max-completion-tokens 64` to set the requested completion limit for
each response. Keep this setting with the checkpoint when resuming the same
model run.

The provider reports usage after each response, so the last accepted
exchange can cross the threshold. Three exchanges reporting 22 tokens each
reach 66 tokens with a reported overage of 21 under a 45-token threshold.
The summary records that overage and calls without usage. Missing usage
stops requests in the affected budget scope after recording the decision.
When the run also has a total threshold, missing usage stops further requests
throughout the run.

Checkpoint recovery reapplies the usage from accepted decisions before
admitting another request. Paired comparisons check the token allowance
available at the start of each case, which can change as earlier cases
consume the run budget. Python callers can pass
`BrowserGymTokenBudget(total_tokens=45, case_tokens=35)` as `token_budget`.

## Set estimated cost thresholds

Supply a [rate card](browser-policy-usage.md#estimate-costs-from-explicit-rates)
with `--prices rates.json`, then set `--max-estimated-cost 0.00005` for
the run or `--max-case-estimated-cost 0.00005` for each case. The amounts use
the rate card's currency and are stored as exact decimal strings.

Each estimate uses the prompt, completion, and cached token counts from the
provider. A required count that is unavailable stops further requests in
the budgeted scope. The summary records each priced subtotal and the
estimated overage from the final accepted call. Checkpoint recovery
recalculates those values with the same archived rates.

When comparing quota-bound runs, the report uses each case's original
available cost allowance. A price override for comparison changes the
retrospective estimate. Python callers can pass
`BrowserGymCostBudget(prices, total_cost="0.00005")` as `cost_budget`.

## Resume an interrupted model run

Rerun the same command with the same `--checkpoint` file. Chromium starts
fresh fixture contexts and reconstructs the saved decision sequence in order.
Each cached decision is reused only when the complete observed request
matches. The checkpoint binds the model, endpoint, suite, call budgets,
usage options, and native runtime. An altered input or observation stops
the run before applying the corresponding action.

The file contains checksums, action IDs, and reported token counts. Each
accepted decision is committed before its browser action. A model request
interrupted before that commit can be sent again. A concurrent writer using
the same checkpoint receives a SQLite locking error while a decision is in
progress. A successful run writes the regular verified model archive.

The [keyboard example](../examples/browsergym/keyboard/model-checkpoint.py)
uses a direct Python policy with five local fixture cases and
[stable text-caret capture](browsergym-keyboard.md#stabilize-screenshots-of-focused-text).
Use a fresh output directory when changing a case's capture choice. From the
repository root, pause the run after four decisions. This invocation returns
status 75 and leaves a checkpoint.

```sh
python examples/browsergym/keyboard/model-checkpoint.py scratch/keyboard-model --pause-after 4
```

Resume the remaining five decisions and verify the portable archive.

```sh
python examples/browsergym/keyboard/model-checkpoint.py scratch/keyboard-model
webagentbench benchmark browsergym-model-replay scratch/keyboard-model/model.json --rerun
```

Run the first command in the second block again to reconstruct the same
archive with zero new policy calls. The Python API accepts the checkpoint
path as `run_browsergym_model(..., checkpoint=path)`.

## Replay and compare

```sh
webagentbench benchmark browsergym-model-replay model.json
webagentbench benchmark browsergym-model-replay model.json --rerun
webagentbench benchmark browsergym-model-export model.json model-trace.json
webagentbench benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/policy-suite.json reference.json
webagentbench benchmark browsergym-compare reference.json model-trace.json --details
```

The model replay command checks every request against its preceding native
observation, recompiles the chosen sequence, and verifies the native trace and
optional usage ledger. `--rerun` drives Chromium using the archived decisions
without contacting the endpoint. Export the native trace to use the existing
[BrowserGym comparison](browsergym-comparison.md) tools with a matched
reference suite. The report displays dataset grades alongside native status so
the expected recorded result remains visible.

## Audit individual model calls

Export the keyboard run's decision sequence and check it against the original
archive with the same selection.

```sh
webagentbench benchmark browsergym-model-export-calls scratch/keyboard-model/model.json \
  scratch/keyboard-model/rejected-calls.jsonl --case enter-rejects
webagentbench benchmark browsergym-model-verify-calls scratch/keyboard-model/model.json \
  scratch/keyboard-model/rejected-calls.jsonl --case enter-rejects
```

The first JSON Lines record identifies the archive, provider, selected cases,
and the reason each case stopped. It also records which cases made zero model
calls and whether usage capture was enabled. Each following record joins the
accepted decision to its original call position, observation checksum, and
resulting native transition. An abstention has a null action and transition.
When captured, provider token counts and a visual request's image checksum
come from the verified archive.

Omit `--case` to export all accepted exchanges in call order. Verification
recomputes the full table offline and checks the exact bytes and selection.
The keyboard example has nine decisions across five cases, including two
for the rejected reference. Python callers can use
`write_browsergym_model_calls` and `verify_browsergym_model_calls`.

## Find where paired model runs diverge

Run the [two dispatch policies](../examples/browsergym/compare-model-decisions.py)
on three seeded local cases. One chooses a fixed depot or abstains. The other
chooses the requested depot from the native observation.

```sh
python examples/browsergym/compare-model-decisions.py scratch/dispatch-diagnostics
webagentbench benchmark browsergym-model-verify-diagnostics \
  scratch/dispatch-diagnostics/baseline.json scratch/dispatch-diagnostics/candidate.json \
  scratch/dispatch-diagnostics/diagnostics.json
webagentbench benchmark browsergym-model-diagnose \
  scratch/dispatch-diagnostics/baseline.json scratch/dispatch-diagnostics/candidate.json \
  --case shipment-123
```

The report checks the same native reset, case contract, and effective call
budget used by the model comparison. It records the length of the shared
behavioral prefix and the first differing action, native transition, call,
or model stop. Both policies follow the same sequence on one dispatch.
Their choices differ at the first decision on the other two.

An excluded case retains its reason. A paired case without a behavioral
difference keeps the shared prefix length. The diagnostic uses the archived
decisions and transition identities, and verification runs offline.

Generate a visual review from the same archives.

```sh
webagentbench benchmark browsergym-model-diagnostics-html \
  scratch/dispatch-diagnostics/baseline.json scratch/dispatch-diagnostics/candidate.json \
  scratch/dispatch-diagnostics/review.html
```

Open the HTML file to inspect the archived viewports and typed values at the
first differing decision. The page shows the shared viewport once when both
policies saw it. The post-action views show each arm's native transition.
Use `--case shipment-123` to inspect the abstention and the candidate's
continued action, or `--max-bytes` to set a local file size limit.

## Compare model runs with usage and costs

Pass two complete model archives to pair native outcomes with model exchanges.
Both comparison and verification run offline.

```sh
webagentbench benchmark browsergym-model-compare baseline.json candidate.json > comparison.json
webagentbench benchmark browsergym-model-verify-comparison baseline.json candidate.json comparison.json
```

Both runs must share the dataset, sealed fixture plan, viewport and browser
runtime. The report includes every case planned by either run. A case pairs
when its contract, seed, exact native reset and effective call limit agree. The
effective limit accounts for preceding calls in the same run. The report lists
unmatched cases, records abstentions as exchanges, and identifies paired cases
where neither arm made a call. It preserves each model's visual input setting.

Matched cases drive the reward and dataset-grade comparisons, grouped results,
and token and cost deltas. Tokens refer to provider-reported counts. Usage may
be absent for an entire run, a particular case or an individual exchange. A
token delta requires reported counts for every matched exchange in both runs.
A cost delta requires complete pricing in the same currency. Both arms also
show their all-case totals and visible coverage. The comparison uses each
archive's captured rate card unless you provide `--baseline-prices` or
`--candidate-prices` with an explicit card.

Verification recomputes the case mask, outcomes and totals from the original
archives, including every request and response binding. The receipt includes
both model run IDs and the comparison ID. Save those IDs with the archives when
checking that a comparison still describes the same runs.

For Python integration, `run_browsergym_model` accepts the existing
`BrowserPolicyProvider` contract. A saved `BrowserGymModelRun` can generate a
`response_provider()` for exact lookup or write the table with
`response_provider().to_dict()`. The recorded `browsergym-model` CLI takes this
table as `--responses FILE`. A recorded lookup needs the same suite, settings
and native observations as the original execution.
Use `compare_browsergym_model_runs` and `verify_browsergym_model_comparison` to
produce and verify the same report from Python.
