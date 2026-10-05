# Run BrowserGym shards and recover from portable evidence

Pack the dataset, fixture bytes, suite, and package versions before dispatch.
Every worker can initialize its own SQLite queue from that package. A
positional shard selects case positions modulo the shard count. Keep the
same shard index and count when restarting a worker.

Run the examples from the repository root in the same shell.

```sh
dataset=examples/browsergym/dataset.json
plan=examples/browsergym/plan.json
suite=examples/browsergym/suite.json

webagentbench benchmark browsergym-init "$dataset" "$plan" "$suite" dispatch.db
webagentbench benchmark browsergym-pack dispatch.db workload.json

for index in 0 1
do
  webagentbench benchmark browsergym-unpack workload.json "part-$index.db"
  webagentbench benchmark browsergym-partitions "part-$index.db" --count 2
  webagentbench benchmark browsergym-work "part-$index.db" --shard "$index/2"
  webagentbench benchmark browsergym-export "part-$index.db" "part-$index.json" --shard "$index/2"
done

webagentbench benchmark browsergym-merge "$suite" merged.json part-1.json part-0.json
webagentbench benchmark browsergym-replay merged.json
```

Partitions expose the workload ID and each assigned case, seed, and job ID.
Packing and unpacking work with the base package. Execution uses the versions
recorded in the package and binds the Chromium version on the first run.
Export succeeds when the chosen shard finishes. Use `--allow-partial` to
checkpoint recorded cases before the shard completes. Merge verifies the
plan, case contracts, package and browser versions, screenshots, and outcome
evidence. Identical repeated fragments contribute each case once. A conflicting
record or a missing case causes complete merge to fail. Use `--allow-partial`
to combine only the available evidence.

## Recover a queue using an archive and the suite

```sh
webagentbench benchmark browsergym-restore "$suite" part-0.json recovered.db
webagentbench benchmark browsergym-work recovered.db
webagentbench benchmark browsergym-export recovered.db recovered.json
```

Restore reads the fixture bytes and completed observations from the portable
archive. Its suite supplies the full declared case order. You can run restore
offline with the base package and start Chromium later to finish the remaining
cases. To retain another shard's evidence in an existing queue, use
`webagentbench benchmark browsergym-import recovered.db part-1.json`.

Import commits the whole fragment in one transaction. It accepts identical
evidence again without a duplicate result. It revokes a lease when it fills
that job from verified evidence, so a late worker cannot overwrite the result.
Requeue a cancelled job before importing its evidence. The destination keeps its
current cancellation and failure history. [Queue and retry behavior](browsergym-queue.md)
