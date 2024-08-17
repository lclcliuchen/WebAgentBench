# Run BrowserGym shards and recover from portable evidence

Give each worker the same dataset, fixture plan, and suite. Each queue holds
the full sealed workload. A positional shard selects case positions modulo
the shard count. Keep the same shard index and count when restarting a worker.
Each worker can retain its own SQLite file.

```sh
dataset=examples/browsergym/dataset.json
plan=examples/browsergym/plan.json
suite=examples/browsergym/suite.json

for index in 0 1
do
  agentlab benchmark browsergym-init "$dataset" "$plan" "$suite" "part-$index.db"
  agentlab benchmark browsergym-partitions "part-$index.db" --count 2
  agentlab benchmark browsergym-work "part-$index.db" --shard "$index/2"
  agentlab benchmark browsergym-export "part-$index.db" "part-$index.json" --shard "$index/2"
done

agentlab benchmark browsergym-merge "$suite" merged.json part-1.json part-0.json
agentlab benchmark browsergym-replay merged.json
```

Partitions expose the workload ID and each assigned case, seed, and job ID.
Export succeeds when the chosen shard finishes. Use `--allow-partial` to
checkpoint recorded cases before the shard completes. Merge verifies the
plan, case contracts, package and browser versions, screenshots, and outcome
evidence. Identical repeated fragments contribute each case once. A conflicting
record or a missing case causes complete merge to fail. Use `--allow-partial`
to combine only the available evidence.

## Recover a queue using an archive and the suite

```sh
agentlab benchmark browsergym-restore "$suite" part-0.json recovered.db
agentlab benchmark browsergym-work recovered.db
agentlab benchmark browsergym-export recovered.db recovered.json
```

Restore reads the fixture bytes and completed observations from the portable
archive. Its suite supplies the full declared case order. You can run restore
offline with the base package and start Chromium later to finish the remaining
cases. To retain another shard's evidence in an existing queue, use
`agentlab benchmark browsergym-import recovered.db part-1.json`.

Import commits the whole fragment in one transaction. It accepts identical
evidence again without a duplicate result. It revokes a lease when it fills
that job from verified evidence, so a late worker cannot overwrite the result.
Requeue a cancelled job before importing its evidence. The destination keeps its
current cancellation and failure history. [Queue and retry behavior](browsergym-queue.md)
