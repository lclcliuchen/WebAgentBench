# Run local experiments and score predictions

## Try it

Use Python 3.11 or later and run the commands from the repository root.
Experiment planning and recorded-prediction scoring use the standard library.

```sh
python -m pip install -e .
webagentbench plan examples/numeric.json --preview 3
webagentbench init examples/numeric.json experiment.sqlite
webagentbench run experiment.sqlite --limit 3
webagentbench schedule experiment.sqlite
webagentbench run experiment.sqlite
webagentbench query experiment.sqlite --sample pair --state completed
webagentbench report experiment.sqlite
webagentbench verify experiment.sqlite --recompute
```

You can run from a checkout by setting `PYTHONPATH=src` and calling `python -m webagentbench`. Reusing a database with the same plan is safe. A different plan requires a new database.

## Run with local workers

Each `run` command processes the oldest available pending trial first. Separate `run` processes can share one SQLite store on a local filesystem. Workers claim a trial in a brief write transaction, evaluate it outside the transaction, and commit its outcome only if they still own the claim.

Use `webagentbench schedule experiment.sqlite` to inspect counts of pending trials that are queued, leased, or eligible for reclamation after a lease expires. A worker exits when no trial is available to claim. If a process exits abruptly, rerun the command after the lease expires. The default lease is 60 seconds and `--lease-seconds` sets its duration. When another worker reclaims a trial, any late result from its earlier worker is discarded.

`run --retry-failed` puts failed executions back in the queue and retains their attempt counts. Older WebAgentBench v2 stores continue to work. Their first new `run` creates the table for worker leases.

`run --batch N` claims up to N pending trials in one write transaction and commits their outcomes together. The default is 1, which keeps one transaction per trial. Larger batches cut commit overhead on local stores while keeping the same lease rules: a trial is still claimed before it is evaluated, and the whole batch is released if an evaluation stops early.

## Manifest and output

Experiment manifests declare `schema_version: 2`, a name, an evaluator, a matrix, and samples. Each sample has a unique ID, nonempty values, and an expected output. Matrix entries are lists and expand as a Cartesian product. Axis names are sorted. Options and samples retain the order in the manifest.

| Evaluator | Accepted values | Parameter axes |
| --- | --- | --- |
| `numeric` | Finite numbers | `method` (`sum`, `mean`, `median`), `scale`, `tolerance` |
| `label` | Nonempty text labels | `method` (`majority`, `first`), `casefold` |

The numeric evaluator defaults to `sum` with unit scale and zero absolute tolerance. The label evaluator defaults to case-sensitive majority voting and resolves ties by first appearance. Arithmetic errors produce a failed execution. A valid result that differs from the expected output is completed with `passed: false`.

`query` emits JSON Lines. `report` gives totals and per-configuration counts, plus `failed_errors` grouping failed outcomes by error message. `verify` checks SQLite integrity, the saved plan, trial identities, and outcome checksums. The `--recompute` option also runs each completed or failed evaluation again against its stored sample.

## Resume a query

Use the last JSON record's `position` to continue a large export. For the
completed numeric example, these commands return positions 0 and 2, then 4 and 6.

```sh
webagentbench query experiment.sqlite --sample pair --limit 2
webagentbench query experiment.sqlite --sample pair --limit 2 --after-position 2
webagentbench query experiment.sqlite --config '{"method":"sum","scale":2}'
```

The `--config` selector follows the same rules as a comparison selector:
specify each axis with more than one choice. Other filters and position
paging still apply to the selected configuration cell. Python callers pass
the dictionary as `store.query(configuration=...)`.

Use `--passed true` or `--passed false` to select completed outcomes by their
stored pass flag; pending trials are excluded. Python callers pass
`passed=True` or `passed=False` to `store.query`. Use `--error` with an exact
error message from `report`'s `failed_errors` to select the failed trials that
recorded that message; Python callers pass `error="..."` to `store.query`.

Python callers can pass `after_position=page[-1]["position"]` to `store.query`
after each nonempty page. Keep the filters and database the same. Each page
reads the current database, and a store instance validates its plan once for
repeated page reads. If workers are still running, an earlier trial can
change state after you have passed its position. For a complete export by state,
query after the run finishes.

## Detach a verified copy

Use `checkpoint` to copy an experiment database while workers may be active.
The copy is verified, has no worker leases, and is written as a standalone
SQLite file. The printed receipt records the database SHA-256, byte length,
plan identity, trial count and cleared lease count. Keep the receipt with the
detached copy.

```sh
webagentbench checkpoint experiment.sqlite snapshot.sqlite > receipt.json
webagentbench verify-checkpoint snapshot.sqlite receipt.json
```

`verify-checkpoint` rejects an active lease, a changed database file, or a
receipt whose inventory differs from the verified store. In Python call
`store.checkpoint(path)` and `store.verify_checkpoint(receipt)`.

## Compare configurations

Compare two configurations from one store or from separate stores with the same evaluator and sample definitions. A configuration selector is a JSON object. Specify a value for each axis with more than one choice. Sample order can differ between stores.

```sh
webagentbench compare experiment.sqlite experiment.sqlite \
  --baseline-config '{"method":"sum","scale":1}' \
  --candidate-config '{"method":"mean","scale":1}' \
  --details --recompute
```

The JSON report includes each plan's checksum, the shared dataset checksum, and counts for pending, failed, and completed trials. Only samples completed on both sides contribute to the paired pass rates and the candidate-minus-baseline delta. The paired rates are `null` if there are no completed pairs. `--details` lists samples whose pass status changed. The comparison checks both plans and the selected trials' checksums. `--recompute` also verifies their outcomes with the current evaluator.

For programmatic use, call `webagentbench.compare_experiments` with the two store paths and optional `baseline_config` and `candidate_config` dictionaries.

### Check for regressions in CI

Add `--max-regressions 0` to the comparison above to require every previously
correct sample to stay correct. The numeric example has two regressions, so
the command prints the report and exits with status 1. Use
`--max-regressions 2` to allow those two changes. Improvements on other
samples never cancel regressions.

With a limit set, either a pending or a failed trial on either side also
causes exit 1. Use `--details` to find the sample IDs and both states in
`unpaired_samples`. A complete comparison within the limit exits 0. Invalid
input exits 2. In Python, pass `max_regressions=0` and read
`report["regression_check"]["passed"]`.

## Score recorded predictions

Evaluate predictions that a system has already recorded locally. The benchmark reads two JSON files and evaluates their contents without calling the recorded system.

```sh
webagentbench benchmark describe examples/benchmark-dataset.json
webagentbench benchmark evaluate examples/benchmark-dataset.json examples/benchmark-predictions.json --details
```

A dataset declares `schema_version: 1`, a name, and a list of cases. Every case has a unique `id` and an `expected` answer. The optional `group` field defaults to `default`. Text answers use exact matching, with optional Unicode case folding. Numeric answers use an absolute tolerance that defaults to zero. Numeric matching uses the decimal rendering of parsed numbers.

A prediction artifact declares `schema_version: 1`, the dataset's `dataset_id`, a `source` with its declared `name` and `version`, and records with an `id` and `value`. Use `null` to record an abstention and omit a case to record no prediction. Evaluation rejects a mismatched dataset hash or an unknown case ID. Reordering cases or prediction records leaves their SHA-256 identities unchanged.

The report includes overall and per-group results. Coverage is the fraction of cases with a non-null answer. Overall accuracy divides passing answers by all cases. Answered accuracy uses only cases with a non-null answer, including wrong-type answers, and is `null` when nothing was answered. `--details` includes per-case statuses and answers. `--require-complete` rejects a run with missing cases or abstentions.

In Python, load the files with `BenchmarkDataset.load` and `RecordedPredictions.load`, then pass the resulting objects to `evaluate_predictions`.

## Check evaluation semantics

Run `PYTHONPATH=src:tests python -m unittest test_evaluation_vectors` from
the checkout. Each line of `tests/evaluation_vectors.jsonl` contains the
sample values, requested options, target, observed answer and pass flag.
The test resolves the method through a partial selector and compares direct
position lookup with iteration before checking both outputs. A failing
subtest names the row by its unique ID.

Numeric rows cover sums, means and medians. The stored answers use exact
rational arithmetic rounded to a float, with a separate absolute tolerance
for the verdict. Boundary cases include cancellation, negative scale and
ties at the tolerance limit.

Label rows exercise first choice and majority vote with and without case
folding. Ties go to the earliest winning label. Case folding can merge
votes. It preserves whitespace and does not normalize Unicode. For example,
a single accented character and a letter plus a combining accent can still
compare unequal.
