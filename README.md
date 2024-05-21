# AgentLab v2

AgentLab v2 runs reproducible experiments against local sample data. A JSON manifest defines the samples and parameter matrix. AgentLab expands them into trials, records each outcome in a SQLite database, and checks that the saved results match the plan.

## Try it

Use Python 3.11 or later. The runtime uses the standard library.

```sh
python -m pip install -e .
agentlab plan examples/numeric.json --preview 3
agentlab init examples/numeric.json experiment.sqlite
agentlab run experiment.sqlite --limit 3
agentlab run experiment.sqlite
agentlab query experiment.sqlite --sample pair --state completed
agentlab report experiment.sqlite
agentlab verify experiment.sqlite --recompute
```

You can run from a checkout by setting `PYTHONPATH=src` and calling `python -m agentlab`. Each run processes pending trials in plan order. A stopped process leaves either a complete committed outcome or a pending trial. `run --retry-failed` puts failed executions back in the queue and retains their attempt counts. Reusing a database with the same plan is safe. A different plan requires a new database.

## Manifest and output

All manifests declare `schema_version: 2`, a name, an evaluator, a matrix, and samples. Each sample has a unique ID, nonempty values, and an expected output. Matrix entries are lists and expand as a Cartesian product. Axis names are sorted. Options and samples retain the order in the manifest.

| Evaluator | Accepted values | Parameter axes |
| --- | --- | --- |
| `numeric` | Finite numbers | `method` (`sum`, `mean`, `median`), `scale`, `tolerance` |
| `label` | Nonempty text labels | `method` (`majority`, `first`), `casefold` |

The numeric evaluator defaults to `sum` with unit scale and zero absolute tolerance. The label evaluator defaults to case-sensitive majority voting and resolves ties by first appearance. Arithmetic errors produce a failed execution. A valid result that differs from the expected output is completed with `passed: false`.

`query` emits JSON Lines. `report` gives totals and per-configuration counts. `verify` checks SQLite integrity, the saved plan, trial identities, and outcome checksums. The `--recompute` option also runs each completed or failed evaluation again against its stored sample.

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

v2 uses a new Python API, CLI, and result format. Its built-in evaluators consume local JSON samples. The earlier implementation, notebooks, workflows, and browser study tools are preserved in the pre-v2 Git archive.

AgentLab was developed by [ServiceNow Research and contributors](https://github.com/ServiceNow/AgentLab). This checkout uses the [Apache-2.0 license](LICENSE).
