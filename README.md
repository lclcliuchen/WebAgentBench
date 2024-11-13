# AgentLab v2

AgentLab v2 runs reproducible experiments against local sample data. A JSON manifest defines the samples and parameter matrix. AgentLab expands them into trials, records each outcome in a SQLite database, and checks that the saved results match the plan.

## Try it

Use Python 3.11 or later. Run these commands from the checkout.

```sh
python -m pip install -e .
agentlab init examples/numeric.json experiment.sqlite
agentlab run experiment.sqlite
agentlab report experiment.sqlite
agentlab verify experiment.sqlite --recompute
```

The [local experiment guide](docs/local-experiments.md) also covers manifest
fields, shared workers, configuration comparisons, and recorded predictions.

## Run local browser benchmarks

Run fixed action plans or observation-driven policies against sealed HTML
fixtures in headless Chromium. Save typed traces, replay decisions, compare
results, and resume interrupted cases from a SQLite queue.

- [Browser benchmarks, traces, and visual evidence](docs/browser-benchmarks.md)
- [Recovering a stalled browser worker](docs/browser-workers.md)
- [Reporting model token usage](docs/browser-policy-usage.md)

### Run sealed local BrowserGym registrations

Install the `browsergym` extra in an environment for BrowserGym Core and
Gymnasium. A suite binds its case IDs to a version-2 fixture plan and declares
the registration, seed, goal, action IDs, and step and time budgets for each
case. The runner registers only AgentLab's local environment implementation.
Each seed starts a fresh browser context and is available in the fixture URL
fragment for deterministic task initialization. [Example BrowserGym suite](examples/browsergym/suite.json)

```sh
python -m pip install -e '.[browsergym]'
python -m playwright install chromium
agentlab benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/suite.json browsergym.json
agentlab benchmark browsergym-replay browsergym.json --rerun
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

For longer suites, the [durable BrowserGym queue](docs/browsergym-queue.md)
seals the inputs and retains each verified case as it finishes. Resume an
interrupted worker from the SQLite store and export an archive that opens with
the same replay and comparison commands.
Use the [shard and recovery commands](docs/browsergym-shards.md) to distribute
one suite across separate queues, merge trace fragments, and restore missing
work from an archive.

The [keyboard intake suite](docs/browsergym-keyboard.md) runs Enter and Escape
against a local form. It verifies accepted and rejected references, cancellation,
fresh seeded resets, and Gymnasium step-limit flags.

The [Python task authoring example](docs/browsergym-study.md#author-a-local-task-in-python)
defines a local book-return task, resumes a paired policy study, and exports its
trace and standalone failure review.

To select actions through a recorded provider or a Chat Completions endpoint,
follow the [native BrowserGym model guide](docs/browsergym-model.md). Model runs
save the exact typed observations, chosen actions, native rewards and verified
screenshots together for offline replay.

#### Choose BrowserGym actions from observed state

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
agentlab benchmark browsergym examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/policy-suite.json policy-trace.json
agentlab benchmark browsergym-replay policy-trace.json --rerun
```

The [matched policy suite](examples/browsergym/policy-suite.json) runs stock
and routing cases on held-out seeds using both the fixed script and the
observation policy. The trace binds each decision to the policy, matching rule,
and checksum of the preceding observation. Offline verification recomputes each
decision before accepting the recorded action.

Compare two portable archives with `agentlab benchmark browsergym-compare`.
The report pairs identical seeded resets and records native environment success,
dataset grading, and action counts. See the [paired comparison guide](docs/browsergym-comparison.md)
for a patched routing example and offline verification commands.

Use a [matched BrowserGym study](docs/browsergym-study.md) to run several
policies on identical task seeds in one recoverable queue. The bundled study
compares fixed scripts, observation rules, and an omitted-confirmation control.
Its report verifies the recorded resets and includes results for each pair.
A [seeded protocol](docs/browsergym-protocol.md) builds development and
evaluation studies from shared templates and audits observed reset reuse.

#### Review and correct a BrowserGym decision locally

Generate a standalone review page from a verified archive and open it locally
in a browser. Choose a case and step to see the preceding screenshot, DOM
values, accessibility names, and allowed actions. Select an alternative action,
add any continuation steps in order, and enter a rationale. Save each label in
the page, then download the label file for the feedback command. The page also
accepts label files it exported for the same trace and selected review scope.

```sh
agentlab benchmark browsergym-review-ui policy-trace.json review.html
```

For a single decision, `--case` and `--step` narrow the page. The step index
is zero-based. A trace that stops with unused steps can offer a review point
when its fixture remains in progress. For JSON and an individual PNG, use
`browsergym-review`:

```sh
agentlab benchmark browsergym-review policy-trace.json \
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
agentlab benchmark browsergym-feedback policy-trace.json feedback.json corrected.json
agentlab benchmark browsergym-feedback-replay policy-trace.json corrected.json --rerun
```

The runner checks the original prefix and exact preceding observation before
executing the replacement. Keep the source archive with the corrected result
to verify lineage, rationale, and outcome offline. The feedback record stores
declared action IDs and the reviewer’s rationale as data.

### Learn rules from reviewed decisions

Use [`policy-fit.json`](examples/browsergym/policy-fit.json) to declare the task,
typed DOM features, applicability guards, minimum distinct seed support and
fallback policy. The fitter checks that every labeled correction succeeded and
matched the dataset. It adds an equality rule over the selected feature values
for each supported alternative action. Conflicting actions and rules that would
change an unreviewed decision in the supplied training traces are rejected.

The routing example uses the seed 117 decision reviewed above and a second
review from [`fit-training-suite.json`](examples/browsergym/fit-training-suite.json)
at seed 119. Review step 1 in `training-routing-119`, select `select-east`, and
continue with `confirm` and `send`. Keep each source trace with its correction.

```sh
agentlab benchmark browsergym-feedback-fit examples/browsergym/policy-fit.json fit.json \
  --training source-117.json corrected-117.json --training source-119.json corrected-119.json

agentlab benchmark browsergym-feedback-eval fit.json examples/browsergym/dataset.json \
  examples/browsergym/heldout/plan.json examples/browsergym/heldout/suite.json evaluation.json \
  --training source-117.json corrected-117.json --training source-119.json corrected-119.json

agentlab benchmark browsergym-feedback-verify fit.json evaluation.json \
  --training source-117.json corrected-117.json --training source-119.json corrected-119.json
```

Evaluation pairs each baseline and learned case on the exact same reset. It
requires unused seeds and distinct DOM/accessibility reset states, with the same
dataset, typed task contract and action table. The report records native rewards,
dataset grades, decision counts and learned rule use. A pass requires reward 1
and a matching dataset answer. The example uses a separate sealed fixture and
checks seeds 121, 122 and 123. Verification recomputes the scores and fits from
the archived evidence offline. Add `--rerun` to reproduce both policies in the
pinned local BrowserGym runtime.

### Compare variants across a browser study

Use a study manifest to assign local datasets and browser plans to named variants and seeds. Each entry records a seed label for matching related runs. The plan defines the browser actions and fixture inputs. An optional baseline names the variant to pair with the others.

```sh
agentlab benchmark study init examples/browser/study.json browser-study
agentlab benchmark study prepare browser-study
agentlab benchmark study run browser-study --limit 3
agentlab benchmark study report browser-study
agentlab benchmark study run browser-study
agentlab benchmark study report browser-study --details
agentlab benchmark study export browser-study control 42 > control-42.json
```

Initialization snapshots the dataset, plan, and exact fixture bytes. Prepare creates a resumable store for each variant and seed. Its optional limit counts new member stores. The run limit counts case claims across all prepared stores. Repeating the command resumes pending cases on the Chromium version recorded in the study.

The report distinguishes unprepared runs, missing cases, execution failures, and scoring outcomes. It pairs a candidate and baseline on shared seeds and compatible datasets, and records how many matched cases were scored. Export returns a verified browser trace for one variant and seed. Use `--allow-partial` when exporting before all its cases finish. The Python entry points are `BrowserStudy`, `BrowserStudyRun`, and `BrowserStudyStore`.

#### Compile a matched parameter grid

Define a base plan, a dataset, seed labels, and named axes with two or more
levels. Every combination runs on the same cases and captured fixtures. An
optional baseline selects one complete set of levels. The example crosses two
step budgets with two stopping thresholds and repeats each variant across two
seed labels. [Example parameter grid](examples/browser/episodes/study-matrix.json)

```sh
agentlab benchmark study init-matrix examples/browser/episodes/study-matrix.json sweep
agentlab benchmark study prepare sweep
agentlab benchmark study run sweep --workers 2
agentlab benchmark study report sweep --details
```

An axis can set an episode's `max_steps` or an existing action or condition
`value`. Bindings name a case and give the path to its value using field names
and zero-based list indices. All bindings on an axis receive the same level
value. The compiler rejects conflicting bindings, indistinguishable plans, and
combinations that fail plan validation before initializing the study. It prints
the settings, plan IDs, and the matrix fingerprint. Seed labels pair repeated
runs across variants. Fixture randomness, if any, is determined by the fixture.
In Python, `BrowserStudyMatrix.load(path).study` gives the compiled study.

#### Schedule dependent runs

Each study run can declare `depends_on` with predecessor objects containing `variant`, `seed`, and `requires`. A `completed` dependency requires recorded outcomes for every planned case. A `passed` dependency also requires all the planned cases to pass. One failed required predecessor blocks the dependent and its downstream runs.

```sh
agentlab benchmark study init examples/browser/study-dag.json browser-graph
agentlab benchmark study prepare browser-graph
agentlab benchmark study run browser-graph --limit 5
agentlab benchmark study run browser-graph --workers 2
agentlab benchmark study report browser-graph --details
```

The graph report lists execution order, readiness, and predecessor run IDs. The store records the verified predecessor IDs before the next run starts so a restart can check the same prerequisites. Existing manifests without dependencies retain their original identity and execution order.

`--workers` runs up to eight ready members concurrently in separate browser
processes. The default is one. Each worker uses the captured Chromium identity.
The coordinator applies `--limit` to the total number of claimed cases and
releases dependents only after verifying their prerequisites. If a worker stops,
committed outcomes remain available for the next run.

`study run` also accepts `--worker-timeout SECONDS`. Every supervised member
uses the same sealed fixtures and Chromium checks as a normal run.

#### Save and verify a portable study

```sh
agentlab benchmark study archive browser-graph comparison.zip
agentlab benchmark study archive-report comparison.zip --details
```

The archive contains the captured definitions, fixture bytes, saved traces, and
dependency records. Reporting verifies them and reconstructs the study summary
without starting a browser or opening the source study directory. Use
`--allow-partial` to include studies with pending, blocked, or unprepared runs.
The Python API is
`write_browser_study_archive` and `BrowserStudyArchive.load`.

#### Split a study across independent workers

Initialize the same manifest and fixtures in separate directories. Each
partition owns whole member runs. Dependency-connected runs stay together,
and the partitioner balances planned cases across workers. Use the same
Chromium version on each worker.

```sh
for index in 0 1
do
  agentlab benchmark study init-matrix examples/browser/episodes/study-matrix.json "worker-$index"
  agentlab benchmark study prepare "worker-$index" --shard "$index/2"
  agentlab benchmark study run "worker-$index" --shard "$index/2"
  agentlab benchmark study archive "worker-$index" "worker-$index.zip" --allow-partial
done
agentlab benchmark study merge-archives sweep.zip worker-0.zip worker-1.zip
agentlab benchmark study archive-report sweep.zip
```

`study partitions DIRECTORY --count 2` shows membership before execution.
Workers can retry their own local catalogs and export updated archives.
Merge checks the study identity, Chromium version, traces, and prerequisite
evidence. Identical overlapping outcomes appear once. Conflicting overlaps
cause merge to fail before replacing its destination. Pass `--allow-partial`
to keep known outcomes in a study that still has missing cases. The Python
entry points are `BrowserStudy.partitions` and `merge_browser_study_archives`.

#### Measure effects across matched runs

```sh
agentlab benchmark study analyze sweep budget-short__goal-correct --details > effect.json
agentlab benchmark study verify-analysis sweep effect.json
```

Analysis pairs the same case, dataset, and seed across the designated baseline
and candidate. It reports both equal-weight seed effects and case-weighted
effects, with coverage and reasons for excluding pairs. The exact sign test
and directional confidence interval assume independent, non-tied seed
clusters. With repeated deterministic fixtures, use the observed effects and
coverage to assess repeatability. Inference is unavailable when all seeds tie
or have no eligible pairs.

Use `--baseline` to select another reference or `--archive` to read a portable
study file. Verification recomputes the analysis from its original snapshot.
The Python functions are `analyze_browser_study` and `verify_browser_study_analysis`.

#### Compare multiple variants on the same cohort

```sh
agentlab benchmark study init examples/browser/study-variants.json variants-study
agentlab benchmark study prepare variants-study
agentlab benchmark study run variants-study
agentlab benchmark study compare-variants variants-study --details > variants.json
agentlab benchmark study verify-variants variants-study variants.json
```

Every ranking uses exactly the case slots measured in the baseline and every
selected candidate. Coverage counts show eligible slots before the intersection,
and `--details` identifies which candidates excluded each slot. A study with no
common measured slots yields no ranking. Tied variants share a tier.

The [order review example](examples/browser/study-variants.json) compares a repeat
of the control with a variant that changes the order quantity. Each arm uses
the same fixtures and grading rules.

The ranking gives each measured seed cluster equal weight. Directional p-values
use Holm adjustment across the declared candidate family. Confidence intervals
describe each individual candidate, and group-level tests are exploratory.
Declare the candidate family before inspecting the outcomes. Use `--archive`
to compare a portable study, or `compare_browser_variants` from Python.

#### Inspect case-level results

Export case IDs, grades, completed actions, and runtime diagnostics from one
verified snapshot. The report retains planned and pending cases so coverage
can be checked against the intended study. Use [the case analysis guide](docs/study-case-analysis.md)
to reproduce the sample study and verify its report after archiving.

## Run official MiniWoB tasks locally

Use the [MiniWoB validation guide](docs/miniwob-validation.md) to audit the
installed registry, verify fixture hashes, and reproduce representative browser runs.

The optional MiniWoB adapter calls BrowserGym 0.14.2's task setup and validator on the original MiniWoB++ pages. The adapter serves SHA-256-verified assets from memory in a fresh offline Chromium context for each case. [BrowserGym MiniWoB setup](https://github.com/ServiceNow/BrowserGym/blob/b9e68945ef28dfbdae6304a19a39f1fc977c9d63/browsergym/miniwob/README.md)

| Task group | Supported tasks |
| --- | --- |
| Buttons, links, and choices | `choose-list`, `click-button`, `click-button-sequence`, `click-checkboxes`, `click-checkboxes-large`, `click-checkboxes-soft`, `click-checkboxes-transfer`, `click-link`, `click-option`, `click-scroll-list`, `click-test`, `click-test-2`, `click-test-transfer`, `click-widget` |
| Revealing content and navigation | `click-collapsible`, `click-collapsible-nodelay`, `click-collapsible-2`, `click-collapsible-2-nodelay`, `click-dialog`, `click-dialog-2`, `click-menu`, `click-menu-2`, `click-pie`, `click-pie-nodelay`, `click-tab`, `click-tab-2`, `click-tab-2-easy`, `click-tab-2-medium`, `click-tab-2-hard`, `navigate-tree`, `search-engine` |
| Text and forms | `choose-date`, `choose-date-easy`, `choose-date-medium`, `choose-date-nodelay`, `copy-paste`, `copy-paste-2`, `daily-calendar`, `enter-date`, `enter-text`, `enter-text-2`, `enter-text-dynamic`, `enter-time`, `find-word`, `focus-text`, `focus-text-2`, `form-sequence`, `form-sequence-2`, `form-sequence-3`, `highlight-text`, `highlight-text-2`, `multi-layouts`, `multi-orderings`, `read-table`, `read-table-2`, `resize-textarea`, `scroll-text`, `scroll-text-2`, `text-editor`, `unicode-test`, `use-autocomplete`, `use-autocomplete-nodelay` |
| Shapes, drawing, and color | `bisect-angle`, `circle-center`, `click-color`, `click-shades`, `click-shape`, `count-shape`, `count-sides`, `drag-box`, `drag-circle`, `drag-cube`, `drag-shapes`, `drag-shapes-2`, `drag-single-shape`, `draw-circle`, `draw-line`, `find-midpoint`, `grid-coordinate`, `identify-shape`, `right-angle`, `use-colorwheel`, `use-colorwheel-2` |
| Ordering, games, and numeric widgets | `ascending-numbers`, `drag-items`, `drag-items-grid`, `drag-sort-numbers`, `find-greatest`, `generate-number`, `guess-number`, `hot-cold`, `number-checkboxes`, `odd-or-even`, `simple-algebra`, `simple-arithmetic`, `tic-tac-toe`, `use-slider`, `use-slider-2`, `use-spinner`, `visual-addition` |
| Synthetic inbox and feed | `email-inbox`, `email-inbox-delete`, `email-inbox-forward`, `email-inbox-forward-nl`, `email-inbox-forward-nl-turk`, `email-inbox-important`, `email-inbox-nl-turk`, `email-inbox-noscroll`, `email-inbox-reply`, `email-inbox-star-reply`, `social-media`, `social-media-all`, `social-media-some` |
| Contact, agreement, and travel fixtures | `book-flight`, `book-flight-nodelay`, `buy-ticket`, `phone-book`, `sign-agreement` |
| Generated form values and offline widgets | `enter-password`, `login-user`, `login-user-popup`, `order-food`, `stock-market`, `terminal`, `text-transform` |

Install `.[miniwob]` in a separate Python 3.11 or 3.12 environment. The pinned BrowserGym release uses Playwright 1.44, so this extra and the regular `.[browser]` extra use separate environments. Point `--assets` at the official repository's `miniwob/html` directory at commit `7fd85d71a4b60325c6585396ec4f48377d049838`. [Pinned MiniWoB++ source](https://github.com/Farama-Foundation/miniwob-plusplus/tree/7fd85d71a4b60325c6585396ec4f48377d049838)

```sh
python -m pip install '.[miniwob]'
python -m playwright install chromium
agentlab benchmark miniwob examples/miniwob/suite.json --assets "$MINIWOB_HTML" > miniwob.json
agentlab benchmark miniwob-replay examples/miniwob/suite.json miniwob.json
agentlab benchmark miniwob-replay examples/miniwob/suite.json miniwob.json --assets "$MINIWOB_HTML" --rerun
agentlab benchmark miniwob examples/miniwob/observation-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/native-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/scene-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/widget-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/exploration-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/spatial-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/workflow-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/interaction-suite.json --assets "$MINIWOB_HTML"
agentlab benchmark miniwob examples/miniwob/fixture-workflows-suite.json --assets "$MINIWOB_HTML"
```

A suite's cases specify `id`, `task`, `seed`, `max_actions`, `timeout_ms`, and `policy`. A `reference` policy uses the task's goal and observations. A `script` policy supplies an ordered `actions` list. A `rules` policy evaluates its ordered rules after each observation and executes the first rule whose `when` conditions all match. The last rule may have an empty `when` for a fallback. With no match, the episode ends as `actions_exhausted`. The observation suite uses one rule set to take different tab paths on two seeds. [Reference and script suite](examples/miniwob/suite.json) [Observation suite](examples/miniwob/observation-suite.json)

| Condition `type` | Fields | Match |
| --- | --- | --- |
| `label` | `label` | Observed control has this exact label |
| `checked` | `label`, boolean `state` | The observed checkbox, radio, or multiple-select option has this state |
| `value` | `text` | The current input or selection equals this text |
| `context` | `text` | A task-specific observation such as a table cell, SVG description, or revealed card equals this text |
| `step` | zero-based `index` | The number of completed steps equals this index |

Each rule has an `action`. Actions and observations are constrained to each task's declared controls.

| Action `type` | Other fields | Interaction |
| --- | --- | --- |
| `click`, `check`, `uncheck`, `select`, `focus` | exact `label` | Operate on one observed control |
| `hover` | exact `label` | Reveal a submenu through its visible parent control |
| `highlight` | exact paragraph `label` | Select the text in one observed paragraph |
| `fill` | `text` | Enter a value in the task's field, with ISO `YYYY-MM-DD` for date inputs and `HH:MM` for time inputs |
| `fill-field` | exact `label`, `text` | Fill one observed field in a labeled form |
| `submit` | none | Submit the task's form |
| `select-many` | array of exact `labels` | Set the options selected in a native list |
| `reorder` | zero-based `source` and `destination` indices | Drag an item to its new position in a list or grid |
| `adjust` | exact `label`, target integer `number` | Move a slider toward its target with at most 100 arrow-key steps |
| `mark` | integer `x` and `y` | Click a point in the task's bounded SVG plot |
| `stroke` | `points` with 2 to 37 integer `[x, y]` pairs | Draw one continuous stroke inside the declared SVG plot |
| `place` | observed `label`, integer `x` and `y` | Drag the center of a visible shape to a position in the declared SVG plot |
| `probe`, `point-click` | integer `x` and `y` | Read a heat signal at a position in the puzzle or click that position |
| `slot-range` | inclusive zero-based `start` and `end` half-hour slots | Drag across one to three half-hour slots in the local day planner |
| `orient` | integer `face` from 1 to 6 | Turn the cube using bounded drags and record the face shown at the end |
| `post-control` | zero-based `post` and control `label` | Click a control on one post in the synthetic feed |
| `format-text` | format `label` and exact visible `text` | Apply a supported editor toolbar style to one word or the full visible paragraph |
| `flight-query` | `label` of `From` or `To`, bounded `text` | Enter an airport search and read the rendered suggestion list |
| `buy-below` | upper limit `cents` | Click the market fixture's Buy control when a generated quote meets the inclusive limit |
| `list-mock-files` | none | List names in the terminal widget's generated file set |
| `remove-mock-file` | exact observed `name` | Remove one basename from the terminal widget's generated file set |
| `drag` | task-specific `direction` | Drag the declared shape left, right, up, down, or into the larger box |
| `resize` | `axis` of `width` or `height`, `direction` of `smaller` or `larger` | Drag the textarea's resize handle |
| `scroll-edge` | `direction` of `top` or `bottom` | Scroll the task's textarea with a native wheel action |

The native interaction suite includes a deliberate focus error and a sorting case that stops at its action budget. [Native interaction suite](examples/miniwob/native-suite.json)

The scene suite includes SVG shape attributes, newly visible tree and tab controls, per-field form values, and a parity case with a fractional raw reward. [Scene suite](examples/miniwob/scene-suite.json)

The widget suite includes multi-step date selection, visible autocomplete suggestions, card and number puzzles, and geometric pointer actions. The records include visible feedback and the geometric coordinates observed before and after movement. [Widget suite](examples/miniwob/widget-suite.json)

The exploration suite includes animated disclosures, nested menus, calendar paging, compound forms, and canvas polygon outlines. Polygon side counts come from the rotational symmetry of the visible raster outline. The number board records its initial visible values and uses rendered positions to identify the blank tiles that remain after the first move. [Exploration suite](examples/miniwob/exploration-suite.json)

The spatial suite covers native drawing strokes, two-dimensional sorting, SVG shape transfers, radial menus, a compound dropdown, color swatches, and a seeded tic-tac-toe board. It records the rendered SVG path and shape bounds, and retains fractional geometric scores and the board's raw draw reward. Angle marks stay clear of the submit button. Radial menu selections deliver the fixture widget's mouse-up event to the visible slice. The suite also includes a rejected stroke and an incomplete calendar episode. [Spatial and selection suite](examples/miniwob/spatial-suite.json)

The workflow suite draws a digit from its rendered reference, pages through synthetic search results, selects a free calendar range, and formats text with the editor toolbar. The copy tasks transfer the visible fixture text within Chromium while leaving the system clipboard available to other applications. The cube and heat puzzle policies use the visible face and temperature feedback to choose their next actions. [Local workflow suite](examples/miniwob/workflow-suite.json)

The interaction suite uses generated messages, posts, and contact cards inside the offline fixtures. It records a matching inbox row, the visible draft and star state, the selected post controls, the agreement form after scrolling, and the displayed ticket prices and durations. Phone-book rewards retain the official partial score for choosing the wrong field on the requested contact. [Local interaction suite](examples/miniwob/interaction-suite.json)

The fixture workflow suite exercises airport suggestions, calendar selection, menu quantities, generated form values, and the terminal widget's generated file set. The offline market widget updates generated quotes on a timer. The trace captures the symbol, action limit, and validator reward. A flight's duration is displayed to the minute, so equally short displayed results are resolved in page order. The suite includes rejected form inputs, a negative reward for accepting a quote above the task's target, and episodes that stop at their action limit. [Fixture workflow suite](examples/miniwob/fixture-workflows-suite.json)

The trace records the original goal, observations, completed actions, binary and raw task rewards, and whether BrowserGym ended the episode or the local budget or policy stopped it. Replay recomputes each action from the preceding observation and checks the trace and asset identities. Live replay repeats the cases and compares the full trace on the recorded runtime versions. In Python, use `run_miniwob(MiniWoBSuite.load(path), assets)` and `replay_miniwob(suite, trace)`.

Use `miniwob-compare` to measure paired raw rewards and outcome transitions across verified runs. See how to [compare and verify matched runs](docs/miniwob-validation.md#compare-matched-runs).
Use `miniwob-cases` for [verified per-case rows](docs/miniwob-validation.md#export-one-row-per-planned-case), including pending cases and recorded cutoff reasons.
Use `miniwob-steps` to [export a verified decision sequence](docs/miniwob-validation.md#export-the-action-and-observation-chain) with its goal, observations, actions, and rewards.

Use `miniwob-init` and `miniwob-work` for [resumable workloads](docs/miniwob-validation.md#resume-a-workload). Each completed episode is saved in the sealed SQLite store and exported in the regular trace format.
On POSIX, [supervise the worker process](docs/miniwob-validation.md#supervise-a-local-miniwob-worker)
to recover a pending case after a browser worker exits or stalls.
Use [queue job inspection](docs/miniwob-validation.md#inspect-queue-jobs-and-worker-interruptions)
to locate a case and read its lease, outcome, and recorded worker interruptions.
Use [checkpoint export and import](docs/miniwob-validation.md#hand-off-an-unfinished-workload)
to carry completed episodes to another queue while a suite is still running.

Use `miniwob-shard` and `miniwob-merge` to [dispatch independent stores and reassemble their verified traces](docs/miniwob-validation.md#dispatch-separate-miniwob-shards).
Use [shared-queue shards](docs/miniwob-validation.md#share-one-queue-across-local-shard-workers) when workers can use the same local SQLite file.

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
AGENTLAB_TEST_BROWSER=1 PYTHONPATH=src python -m unittest discover -s tests -p 'test_browser*.py' -v
AGENTLAB_MINIWOB_ASSETS="$MINIWOB_HTML" PYTHONPATH=src python -m unittest discover -s tests -p 'test_miniwob*.py' -v
```

v2 uses a new Python API, CLI, and result format. Its evaluators consume local JSON samples, browser fixtures, and pinned MiniWoB pages. The earlier implementation, notebooks, workflows, and additional BrowserGym integrations are preserved in the pre-v2 Git archive.

AgentLab was developed by [ServiceNow Research and contributors](https://github.com/ServiceNow/AgentLab). This checkout uses the [Apache-2.0 license](LICENSE).
