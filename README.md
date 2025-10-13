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
fields, shared workers, [regression checks in CI](docs/local-experiments.md#check-for-regressions-in-ci),
and recorded predictions.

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
- [Seeded BrowserGym protocols and task holdouts](docs/browsergym-protocol.md)
- [Paired inference for BrowserGym studies](docs/browsergym-inference.md)

## Run official MiniWoB tasks locally

Use the pinned BrowserGym adapter to evaluate all 125 official MiniWoB task
families in fresh Chromium contexts. The trace retains typed actions, raw
validator rewards, and budget cutoffs.

- [Supported tasks, action types, and runnable suites](docs/miniwob-reference.md)
- [Fixture preflight, queue recovery, and matched-run verification](docs/miniwob-validation.md)

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
AGENTLAB_TEST_BROWSER=1 PYTHONPATH=src python -m unittest discover -s tests -p 'test_browser*.py' -v
AGENTLAB_MINIWOB_ASSETS="$MINIWOB_HTML" PYTHONPATH=src python -m unittest discover -s tests -p 'test_miniwob*.py' -v
```

v2 uses a new Python API, CLI, and result format. Its evaluators consume local JSON samples, browser fixtures, and pinned MiniWoB pages. The earlier implementation, notebooks, workflows, and additional BrowserGym integrations are preserved in the pre-v2 Git archive.

AgentLab was developed by [ServiceNow Research and contributors](https://github.com/ServiceNow/AgentLab). This checkout uses the [Apache-2.0 license](LICENSE).
