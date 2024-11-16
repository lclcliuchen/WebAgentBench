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

## Run sealed local BrowserGym registrations

Run scripted or observation-driven cases with BrowserGym Core. Inspect
native rewards, accessibility observations, and screenshots. Review a saved
decision, test a correction, and evaluate rules on separate seeded resets.

- [BrowserGym setup, policies, and decision review](docs/browsergym.md)
- [Queues and portable workloads](docs/browsergym-queue.md)
- [Shards and recovery](docs/browsergym-shards.md)
- [Native model runs and comparison](docs/browsergym-model.md)
- [Paired BrowserGym studies and Python task authoring](docs/browsergym-study.md)

## Compare variants across a browser study

Build a matched parameter grid, schedule dependent runs, move shards as
verified archives, and compare effects on a shared set of case and seed pairs.

- [Browser studies, parameter grids, and portable archives](docs/browser-studies.md)
- [Case-level reports and verification](docs/study-case-analysis.md)
- [Seeded BrowserGym protocols](docs/browsergym-protocol.md)
- [Paired inference for BrowserGym studies](docs/browsergym-inference.md)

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
