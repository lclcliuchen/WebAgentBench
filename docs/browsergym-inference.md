# Analyze paired policy effects on a common BrowserGym cohort

Use the complete portable trace produced by a
[matched BrowserGym study](browsergym-study.md). Inference keeps a case only
when its reset observations match the baseline in every declared arm. A case
with a changed reset is excluded from all contrasts. The detailed report gives
the affected arm, reset identity, and recorded outcome for each case.

```sh
webagentbench benchmark browsergym-study-infer examples/browsergym/study.json \
  policies-trace.json --details > policies-inference.json
webagentbench benchmark browsergym-study-verify-inference examples/browsergym/study.json \
  policies-trace.json policies-inference.json
```

The native success contrast averages the paired case differences within each
seed, then gives every matched seed the same weight. The exact two-sided test
compares the observed sum of seed effects with all sign flips under the null.
This reference distribution assumes independent seed clusters and sign symmetry
under the null. A seed may contain multiple tasks. A zero effect contributes
the same value for either sign. An empty common cohort gives no test result.

Holm adjustment covers all variants declared in the study. `--confidence`
sets the corresponding family test level and the separate seed-direction
intervals on the proportion of non-tied improvements. The report keeps the
raw paired probability, its exact fraction, and the adjusted probability.
The direction interval describes signs across seeds, while the effect estimate
retains the observed magnitude.

The bundled study has four matched seeds. The observation policy gains two
successes and the omitted-confirmation policy loses one. Their two-sided
paired probabilities are 0.5 and 1.0, with adjusted probabilities of 1.0
for both. Use `browsergym-study-report --allow-partial` to inspect an unfinished
queue while retaining its missing-case diagnostics.

## Export the cases for independent analysis

```sh
webagentbench benchmark browsergym-study-export-cases examples/browsergym/study.json \
  policies-trace.json policy-cases.jsonl
webagentbench benchmark browsergym-study-verify-cases examples/browsergym/study.json \
  policies-trace.json policy-cases.jsonl
```

The JSON Lines table has one row per case and arm. Every row names the
predeclared seed, original case, scheduled case, and native trace. Keep
`common_cohort` rows to reproduce the inference. Rows also retain native rewards,
termination and cutoff flags, dataset grades, action counts, and reset mismatch
diagnostics. Verification rebuilds the table from the study and complete
trace and returns its SHA-256 checksum.
