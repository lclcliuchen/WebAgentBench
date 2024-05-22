# AgentLab v2

AgentLab v2 runs reproducible experiments against local sample data. A JSON manifest defines the samples and parameter matrix. AgentLab expands them into trials, records each outcome in a SQLite database, and checks that the saved results match the plan.

## Try it

Use Python 3.11 or later. The runtime uses the standard library.

```sh
python -m pip install -e .
agentlab plan examples/numeric.json --preview 3
agentlab init examples/numeric.json experiment.sqlite
agentlab run experiment.sqlite --limit 3
agentlab schedule experiment.sqlite
agentlab run experiment.sqlite
agentlab query experiment.sqlite --sample pair --state completed
agentlab report experiment.sqlite
agentlab verify experiment.sqlite --recompute
```

You can run from a checkout by setting `PYTHONPATH=src` and calling `python -m agentlab`. Reusing a database with the same plan is safe. A different plan requires a new database.

## Run with local workers

Each `run` command processes the oldest available pending trial first. Separate `run` processes can share one SQLite store on a local filesystem. Workers claim a trial in a brief write transaction, evaluate it outside the transaction, and commit its outcome only if they still own the claim.

Use `agentlab schedule experiment.sqlite` to inspect counts of pending trials that are queued, leased, or eligible for reclamation after a lease expires. A worker exits when no trial is available to claim. If a process exits abruptly, rerun the command after the lease expires. The default lease is 60 seconds and `--lease-seconds` sets its duration. When another worker reclaims a trial, any late result from its earlier worker is discarded.

`run --retry-failed` puts failed executions back in the queue and retains their attempt counts. Older AgentLab v2 stores continue to work. Their first new `run` creates the table for worker leases.

## Manifest and output

All manifests declare `schema_version: 2`, a name, an evaluator, a matrix, and samples. Each sample has a unique ID, nonempty values, and an expected output. Matrix entries are lists and expand as a Cartesian product. Axis names are sorted. Options and samples retain the order in the manifest.

| Evaluator | Accepted values | Parameter axes |
| --- | --- | --- |
| `numeric` | Finite numbers | `method` (`sum`, `mean`, `median`), `scale`, `tolerance` |
| `label` | Nonempty text labels | `method` (`majority`, `first`), `casefold` |

The numeric evaluator defaults to `sum` with unit scale and zero absolute tolerance. The label evaluator defaults to case-sensitive majority voting and resolves ties by first appearance. Arithmetic errors produce a failed execution. A valid result that differs from the expected output is completed with `passed: false`.

`query` emits JSON Lines. `report` gives totals and per-configuration counts. `verify` checks SQLite integrity, the saved plan, trial identities, and outcome checksums. The `--recompute` option also runs each completed or failed evaluation again against its stored sample.

## Compare configurations

Compare two configurations from one store or from separate stores with the same evaluator and sample definitions. A configuration selector is a JSON object. Specify a value for each axis with more than one choice. Sample order can differ between stores.

```sh
agentlab compare experiment.sqlite experiment.sqlite \
  --baseline-config '{"method":"sum","scale":1}' \
  --candidate-config '{"method":"mean","scale":1}' \
  --details --recompute
```

The JSON report includes each plan's checksum, the shared dataset checksum, and counts for pending, failed, and completed trials. Only samples completed on both sides contribute to the paired pass rates and the candidate-minus-baseline delta. The paired rates are `null` if there are no completed pairs. `--details` lists samples whose pass status changed. The comparison checks both plans and the selected trials' checksums. `--recompute` also verifies their outcomes with the current evaluator.

For programmatic use, call `agentlab.compare_experiments` with the two store paths and optional `baseline_config` and `candidate_config` dictionaries.

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

v2 uses a new Python API, CLI, and result format. Its built-in evaluators consume local JSON samples. The earlier implementation, notebooks, workflows, and browser study tools are preserved in the pre-v2 Git archive.

AgentLab was developed by [ServiceNow Research and contributors](https://github.com/ServiceNow/AgentLab). This checkout uses the [Apache-2.0 license](LICENSE).
