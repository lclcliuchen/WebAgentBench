# Compare variants across a browser study

Run the commands from the repository root.

Use a study manifest to assign local datasets and browser plans to named variants and seeds. Each entry records a seed label for matching related runs. The plan defines the browser actions and fixture inputs. An optional baseline names the variant to pair with the others.

```sh
webagentbench benchmark study init examples/browser/study.json browser-study
webagentbench benchmark study prepare browser-study
webagentbench benchmark study run browser-study --limit 3
webagentbench benchmark study report browser-study
webagentbench benchmark study run browser-study
webagentbench benchmark study report browser-study --details
webagentbench benchmark study export browser-study control 42 > control-42.json
```

Initialization snapshots the dataset, plan, and exact fixture bytes. Prepare creates a resumable store for each variant and seed. Its optional limit counts new member stores. The run limit counts case claims across all prepared stores. Repeating the command resumes pending cases on the Chromium version recorded in the study.

The report distinguishes unprepared runs, missing cases, execution failures, and scoring outcomes. It pairs a candidate and baseline on shared seeds and compatible datasets, and records how many matched cases were scored. Export returns a verified browser trace for one variant and seed. Use `--allow-partial` when exporting before all its cases finish. The Python entry points are `BrowserStudy`, `BrowserStudyRun`, and `BrowserStudyStore`.

## Compile a matched parameter grid

Define a base plan, a dataset, seed labels, and named axes with two or more
levels. Every combination runs on the same cases and captured fixtures. An
optional baseline selects one complete set of levels. The example crosses two
step budgets with two stopping thresholds and repeats each variant across two
seed labels. [Example parameter grid](../examples/browser/episodes/study-matrix.json)

```sh
webagentbench benchmark study init-matrix examples/browser/episodes/study-matrix.json sweep
webagentbench benchmark study prepare sweep
webagentbench benchmark study run sweep --workers 2
webagentbench benchmark study report sweep --details
```

An axis can set an episode's `max_steps` or an existing action or condition
`value`. Bindings name a case and give the path to its value using field names
and zero-based list indices. All bindings on an axis receive the same level
value. The compiler rejects conflicting bindings, indistinguishable plans, and
combinations that fail plan validation before initializing the study. It prints
the settings, plan IDs, and the matrix fingerprint. Seed labels pair repeated
runs across variants. Fixture randomness, if any, is determined by the fixture.
In Python, `BrowserStudyMatrix.load(path).study` gives the compiled study.

## Schedule dependent runs

Each study run can declare `depends_on` with predecessor objects containing `variant`, `seed`, and `requires`. A `completed` dependency requires recorded outcomes for every planned case. A `passed` dependency also requires all the planned cases to pass. One failed required predecessor blocks the dependent and its downstream runs.

```sh
webagentbench benchmark study init examples/browser/study-dag.json browser-graph
webagentbench benchmark study prepare browser-graph
webagentbench benchmark study run browser-graph --limit 5
webagentbench benchmark study run browser-graph --workers 2
webagentbench benchmark study report browser-graph --details
```

The graph report lists execution order, readiness, and predecessor run IDs. The store records the verified predecessor IDs before the next run starts so a restart can check the same prerequisites. Existing manifests without dependencies retain their original identity and execution order.

`--workers` runs up to eight ready members concurrently in separate browser
processes. The default is one. Each worker uses the captured Chromium identity.
The coordinator applies `--limit` to the total number of claimed cases and
releases dependents only after verifying their prerequisites. If a worker stops,
committed outcomes remain available for the next run.

`study run` also accepts `--worker-timeout SECONDS`. Every supervised member
uses the same sealed fixtures and Chromium checks as a normal run.

## Save and verify a portable study

```sh
webagentbench benchmark study archive browser-graph comparison.zip
webagentbench benchmark study archive-report comparison.zip --details
```

The archive contains the captured definitions, fixture bytes, saved traces, and
dependency records. Reporting verifies them and reconstructs the study summary
without starting a browser or opening the source study directory. Use
`--allow-partial` to include studies with pending, blocked, or unprepared runs.
The Python API is
`write_browser_study_archive` and `BrowserStudyArchive.load`.

## Split a study across independent workers

Initialize the same manifest and fixtures in separate directories. Each
partition owns whole member runs. Dependency-connected runs stay together,
and the partitioner balances planned cases across workers. Use the same
Chromium version on each worker.

```sh
for index in 0 1
do
  webagentbench benchmark study init-matrix examples/browser/episodes/study-matrix.json "worker-$index"
  webagentbench benchmark study prepare "worker-$index" --shard "$index/2"
  webagentbench benchmark study run "worker-$index" --shard "$index/2"
  webagentbench benchmark study archive "worker-$index" "worker-$index.zip" --allow-partial
done
webagentbench benchmark study merge-archives sweep.zip worker-0.zip worker-1.zip
webagentbench benchmark study archive-report sweep.zip
```

`study partitions DIRECTORY --count 2` shows membership before execution.
Workers can retry their own local catalogs and export updated archives.
Merge checks the study identity, Chromium version, traces, and prerequisite
evidence. Identical overlapping outcomes appear once. Conflicting overlaps
cause merge to fail before replacing its destination. Pass `--allow-partial`
to keep known outcomes in a study that still has missing cases. The Python
entry points are `BrowserStudy.partitions` and `merge_browser_study_archives`.

## Measure effects across matched runs

```sh
webagentbench benchmark study analyze browser-study larger-order --details > effect.json
webagentbench benchmark study verify-analysis browser-study effect.json
```

Analysis pairs the same case, dataset, and seed across the designated baseline
and candidate. The order study measures eight pairs across two seed labels.
The larger order changes the calculated total at both seeds, yielding two
regressions and a mean pass-rate change of −0.25 for this cohort.

The report includes equal-weight seed effects, case-weighted effects, observed
coverage, and reasons for exclusions. The exact sign test and directional
confidence interval assume independent, non-tied seed clusters. With repeated
deterministic fixtures, use the observed effects and coverage to assess
repeatability. Inference is unavailable when all seeds tie or have no eligible
pairs.

```sh
webagentbench benchmark study analyze sweep budget-short__goal-correct --details > budget-effect.json
webagentbench benchmark study verify-analysis sweep budget-effect.json
```

The budget change makes the paired run contracts incompatible. This report
keeps the individual outcomes, lists the excluded pairs, and leaves the
paired effect unavailable.

Use `--baseline` to select another reference or `--archive` to read a portable
study file. Verification recomputes the analysis from its original snapshot.
The Python functions are `analyze_browser_study` and `verify_browser_study_analysis`.

## Compare multiple variants on the same cohort

```sh
webagentbench benchmark study init examples/browser/study-variants.json variants-study
webagentbench benchmark study prepare variants-study
webagentbench benchmark study run variants-study
webagentbench benchmark study compare-variants variants-study --details > variants.json
webagentbench benchmark study verify-variants variants-study variants.json
```

Every ranking uses exactly the case slots measured in the baseline and every
selected candidate. Coverage counts show eligible slots before the intersection,
and `--details` identifies which candidates excluded each slot. A study with no
common measured slots yields no ranking. Tied variants share a tier.

The [order review example](../examples/browser/study-variants.json) compares a repeat
of the control with a variant that changes the order quantity. Each arm uses
the same fixtures and grading rules.

The ranking gives each measured seed cluster equal weight. Directional p-values
use Holm adjustment across the declared candidate family. Confidence intervals
describe each individual candidate, and group-level tests are exploratory.
Declare the candidate family before inspecting the outcomes. Use `--archive`
to compare a portable study, or `compare_browser_variants` from Python.

## Inspect case-level results

Export case IDs, grades, completed actions, and runtime diagnostics from one
verified snapshot. The report retains planned and pending cases so coverage
can be checked against the intended study. Use [the case analysis guide](study-case-analysis.md)
to reproduce the sample study and verify its report after archiving.
