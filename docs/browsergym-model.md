# Run a model inside sealed BrowserGym cases

Model runs use the same fixture plans, registrations, action inventory and
seeded native reward lifecycle as scripted BrowserGym runs. Inference gets the
declared goal, typed DOM values, bounded accessibility names and finite action
IDs. Add `--visual` to also send the exact native viewport PNG. The browser
stays inside the offline fixture context. The Chat Completions endpoint runs
in the transport outside that context.

## Capture a run

Use the [BrowserGym extra](../README.md#run-sealed-local-browsergym-registrations)
and the corresponding Chromium installation. Run a model endpoint that accepts
the typed JSON decision protocol described in the
[browser policy guide](../README.md#run-and-replay-browser-policy-decisions).

```sh
agentlab benchmark browsergym-model-http examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/policy-suite.json model.json \
  --endpoint http://127.0.0.1:8001/v1/chat/completions --model fixture-policy \
  --visual --record-usage --max-calls 20 --max-case-calls 4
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

## Replay and compare

```sh
agentlab benchmark browsergym-model-replay model.json
agentlab benchmark browsergym-model-replay model.json --rerun
agentlab benchmark browsergym-model-export model.json model-trace.json
agentlab benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/policy-suite.json reference.json
agentlab benchmark browsergym-compare reference.json model-trace.json --details
```

The model replay command checks every request against its preceding native
observation, recompiles the chosen sequence, and verifies the native trace and
optional usage ledger. `--rerun` drives Chromium using the archived decisions
without contacting the endpoint. Export the native trace to use the existing
[BrowserGym comparison](browsergym-comparison.md) tools with a matched
reference suite. The report displays dataset grades alongside native status so
the expected recorded result remains visible.

For Python integration, `run_browsergym_model` accepts the existing
`BrowserPolicyProvider` contract. A saved `BrowserGymModelRun` can generate a
`response_provider()` for exact lookup or write the table with
`response_provider().to_dict()`. The recorded `browsergym-model` CLI takes this
table as `--responses FILE`. A recorded lookup needs the same suite, settings
and native observations as the original execution.
