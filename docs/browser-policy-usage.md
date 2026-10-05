# Measure model usage for sealed browser policies

Record token usage alongside the typed decisions from a Chat Completions
endpoint. WebAgentBench retains the provider-reported prompt, completion, and cached
prompt token counts when present. The portable archive binds each entry to its
request ID and accepted response. An endpoint that omits usage leaves a visible
missing record. [Chat Completions usage fields](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create#response-usage)

## Record and score a run

```sh
webagentbench benchmark browser-policy-http examples/browser/visual/dataset.json \
  examples/browser/visual/plan.json examples/browser/policy/spec.json baseline.json \
  --endpoint http://127.0.0.1:8000/v1/chat/completions --model local-model \
  --record-usage
webagentbench benchmark browser-policy-usage baseline.json
```

The report includes how many calls supplied usage and cache details, the sums
of the reported counts, and the dataset grade for each case. A call that
explicitly abstains still contributes any reported tokens. If an endpoint
supplies incompatible usage, the recorded run fails before replacing its
archive. Offline replay keeps the original provider entries and verifies the
same action sequence.

## Estimate costs from explicit rates

Write a JSON file with decimal strings in currency units per one million
tokens. For example, these illustrative rates set separate prices for ordinary
prompt, cached prompt, and completion tokens.

```json
{
  "currency": "USD",
  "prompt_per_million": "2.50",
  "cached_prompt_per_million": "0.50",
  "completion_per_million": "8.00"
}
```

Pass `--prices rates.json` during capture to include the rate card with the
ledger, or provide it to the offline usage command. Omitting the cached rate
applies the prompt rate to all prompt tokens. With different cached and
ordinary prompt rates, an unreported cache split leaves that call unpriced.
The subtotal covers the priced calls. `complete` indicates whether every call
could be priced. These are estimates for archived exchanges under the selected
flat token rates. Rates come from the caller and each amount uses exact
fixed-point arithmetic.

## Compare different model runs

```sh
webagentbench benchmark browser-policy-compare-usage baseline.json candidate.json \
  --baseline-prices baseline-rates.json --candidate-prices candidate-rates.json \
  > comparison.json
webagentbench benchmark browser-policy-verify-usage-comparison baseline.json \
  candidate.json comparison.json
```

Both archives must share their dataset, fixture plan, policy specification,
Chromium version, timeout, and viewport. A paired case needs the same initial
page, typed observations, and screenshot when using a visual policy. Cases
without comparable resets appear with an exclusion reason. Token and cost
changes use candidate minus baseline on the matched cases. Cost differences
require complete estimates and a shared currency. The verifier recomputes all
grades, totals, and estimates using the rate cards embedded in the comparison.

Python callers can use `BrowserPolicyPrices`, `summarize_browser_policy_usage`,
and `compare_browser_policy_usage` with in-memory verified archives.
