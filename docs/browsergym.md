# Run sealed local BrowserGym registrations

Run the commands from the repository root.

Install the `browsergym` extra in an environment for BrowserGym Core and
Gymnasium. A suite binds its case IDs to a version-2 fixture plan and declares
the registration, seed, goal, action IDs, and step and time budgets for each
case. The runner registers only WebAgentBench's local environment implementation.
Each seed starts a fresh browser context and is available in the fixture URL
fragment for deterministic task initialization. [Example BrowserGym suite](../examples/browsergym/suite.json)

```sh
python -m pip install -e '.[browsergym]'
python -m playwright install chromium
webagentbench benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/suite.json browsergym.json
webagentbench benchmark browsergym-replay browsergym.json --rerun
```

The example handles stock intake and parcel dispatch. The same stock task has
different requested quantities at different seeds. The suite measures
successful work, an incorrect route, and a step-limit cutoff. It keeps
`terminated` and `truncated` separately, including a success on the final
permitted step where both flags are true. [Gymnasium environment step contract](https://gymnasium.farama.org/api/env/)

The adapter uses BrowserGym Core's observation and reward lifecycle with
discrete actions applied directly within the sealed browser context. Evidence
includes typed DOM values, bounded accessibility names, PNGs from BrowserGym's
viewport observation, and the exact runtime. The replay command verifies the
archive without launching Chromium. Use `--rerun` to repeat the sealed tasks
and compare complete trace identities.

For longer suites, the [durable BrowserGym queue](browsergym-queue.md)
seals the inputs and retains each verified case as it finishes. Resume an
interrupted worker from the SQLite store and export an archive that opens with
the same replay and comparison commands.
Use the [shard and recovery commands](browsergym-shards.md) to distribute
one suite across separate queues, merge trace fragments, and restore missing
work from an archive.

The [keyboard intake suite](browsergym-keyboard.md) runs Enter and Escape
against a local form. It verifies accepted and rejected references, cancellation,
fresh seeded resets, and Gymnasium step-limit flags.

The [Python task authoring example](browsergym-study.md#author-a-local-task-in-python)
defines a local book-return task, resumes a paired policy study, and exports its
trace and standalone failure review.

To select actions through a recorded provider or a Chat Completions endpoint,
follow the [native BrowserGym model guide](browsergym-model.md). Model runs
save the exact typed observations, chosen actions, native rewards and verified
screenshots together for offline replay.

## Choose BrowserGym actions from observed state

A case declares either `script` or a versioned `policy` with ordered `rules`.
Each rule names an allowed action ID. Its `when` conditions must all
match the current observation, and the first matching rule wins. An empty
`when` can serve as the final fallback. If no rule matches, the case stops
with `policy_no_match`.

DOM predicates use the typed values declared in the fixture plan. For example,
`{"source":"dom","observation":"count","op":"lt","value_from":"requested"}`
compares two numeric observations from the same frame. A `value` operand
compares against a literal. Accessibility predicates use `present` or
`missing` with an exact role and accessible name, such as
`{"source":"accessibility","role":"button","name":"Record count","op":"present"}`.
Policies use the captured DOM values and accessible names. PNGs remain part of
the verified observation record.

```sh
webagentbench benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/policy-suite.json policy-trace.json
webagentbench benchmark browsergym-replay policy-trace.json --rerun
```

The [matched policy suite](../examples/browsergym/policy-suite.json) runs stock
and routing cases on held-out seeds using both the fixed script and the
observation policy. The trace binds each decision to the policy, matching rule,
and checksum of the preceding observation. Offline verification recomputes each
decision before accepting the recorded action.

Compare two portable archives with `webagentbench benchmark browsergym-compare`.
The report pairs identical seeded resets and records native environment success,
dataset grading, and action counts. See the [paired comparison guide](browsergym-comparison.md)
for a patched routing example and offline verification commands.

Use a [matched BrowserGym study](browsergym-study.md) to run several
policies on identical task seeds in one recoverable queue. The bundled study
compares fixed scripts, observation rules, and an omitted-confirmation control.
Its report verifies the recorded resets and includes results for each pair.
A [seeded protocol](browsergym-protocol.md) builds development and
evaluation studies from shared templates and audits observed reset reuse.

## Review and correct a BrowserGym decision locally

Generate a standalone review page from a verified archive and open it locally
in a browser. Choose a case and step to see the preceding screenshot, DOM
values, accessibility names, and allowed actions. Select an alternative action,
add any continuation steps in order, and enter a rationale. Save each label in
the page, then download the label file for the feedback command. The page also
accepts label files it exported for the same trace and selected review scope.

```sh
webagentbench benchmark browsergym-review-ui policy-trace.json review.html
```

For a single decision, `--case` and `--step` narrow the page. The step index
is zero-based. A trace that stops with unused steps can offer a review point
when its fixture remains in progress. For JSON and an individual PNG, use
`browsergym-review`:

```sh
webagentbench benchmark browsergym-review policy-trace.json \
  --case heldout-routing-script --step 1 --png before.png > review.json
```

Create a feedback JSON object with `schema_version` set to `1`, the
`source_trace_id` and `source_suite_id` from the review, and a `labels` array.
Copy each selected decision's `label_template` into the array. For the routing
example, set `alternative_action` to `select-east`, give a short `rationale`,
and set `continuation` to `["confirm","send"]`. An empty continuation ends the
script after the replacement. Each label creates an independent corrected case
with the original seed, fixture and action budget.

```sh
webagentbench benchmark browsergym-feedback policy-trace.json feedback.json corrected-117.json
webagentbench benchmark browsergym-feedback-replay policy-trace.json corrected-117.json --rerun
```

The runner checks the original prefix and exact preceding observation before
executing the replacement. Keep the source archive with the corrected result
to verify lineage, rationale, and outcome offline. The feedback record stores
declared action IDs and the reviewer’s rationale as data.

## Learn rules from reviewed decisions

Use [`policy-fit.json`](../examples/browsergym/policy-fit.json) to declare the task,
typed DOM features, applicability guards, minimum distinct seed support and
fallback policy. The fitter checks that every labeled correction succeeded and
matched the dataset. It adds an equality rule over the selected feature values
for each supported alternative action. Conflicting actions and rules that would
change an unreviewed decision in the supplied training traces are rejected.

The routing example uses the seed 117 decision reviewed above and a second
review at seed 119 from the [training suite](../examples/browsergym/fit-training-suite.json).

```sh
webagentbench benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/fit-training-suite.json source-119.json
webagentbench benchmark browsergym-review-ui source-119.json review-119.html \
  --case training-routing-119 --step 1
```

Open `review-119.html` and choose `select-east`, followed by `confirm` and
`send`. Enter the reason, save the label, and download it as
`feedback-119.json`. Keep each source trace with its correction.

```sh
webagentbench benchmark browsergym-feedback source-119.json feedback-119.json corrected-119.json
webagentbench benchmark browsergym-feedback-fit examples/browsergym/policy-fit.json fit.json \
  --training policy-trace.json corrected-117.json --training source-119.json corrected-119.json

webagentbench benchmark browsergym-feedback-eval fit.json examples/browsergym/dataset.json \
  examples/browsergym/heldout/plan.json examples/browsergym/heldout/suite.json evaluation.json \
  --training policy-trace.json corrected-117.json --training source-119.json corrected-119.json

webagentbench benchmark browsergym-feedback-verify fit.json evaluation.json \
  --training policy-trace.json corrected-117.json --training source-119.json corrected-119.json
```

Evaluation pairs each baseline and learned case on the exact same reset. It
requires unused seeds and distinct DOM/accessibility reset states, with the same
dataset, typed task contract and action table. The report records native rewards,
dataset grades, decision counts and learned rule use. A pass requires reward 1
and a matching dataset answer. The example uses a separate sealed fixture and
checks seeds 121, 122 and 123. Verification recomputes the scores and fits from
the archived evidence offline. Add `--rerun` to reproduce both policies in the
pinned local BrowserGym runtime.
