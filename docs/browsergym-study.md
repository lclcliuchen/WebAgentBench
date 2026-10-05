# Compare policies in one BrowserGym study

Start with an embedded BrowserGym suite as the baseline cohort. Give each
alternative a name and override its script or observation policy under
`tasks` for all seeds of a task or under `cases` for one case. Case overrides
take precedence. Every variant shares the cohort's fixtures, task IDs, seeds,
action inventory, goals, and budgets. This keeps the policy assignment
separate from the task contract.

The [example study](../examples/browsergym/study.json) uses four task and seed
pairs. One variant reads the requested stock count and route from the page.
Another leaves out confirmation in one routing case. The browser runs the
three variants in rotating order within each matched case, with an isolated
context for every run.

```sh
python -m pip install -e '.[browsergym]'
python -m playwright install chromium

webagentbench benchmark browsergym-study-init examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/study.json policies.db
webagentbench benchmark browsergym-work policies.db --limit 4
webagentbench benchmark browsergym-status policies.db
webagentbench benchmark browsergym-work policies.db
webagentbench benchmark browsergym-export policies.db policies-trace.json
webagentbench benchmark browsergym-study-report examples/browsergym/study.json \
  policies-trace.json --details > policies-report.json
webagentbench benchmark browsergym-study-verify examples/browsergym/study.json \
  policies-trace.json policies-report.json
```

If a worker stops, resume the same store. Completed observations and screenshots
remain bound to their scheduled cases. [Queue status and retry options](browsergym-queue.md)

The study report reconstructs and validates each arm from the portable trace,
then compares it with the baseline. Cases whose captured resets differ receive
an exclusion reason. The report includes native success and dataset grading
transitions, action-count changes, and the direction of change across distinct
seeds. Report generation and verification run offline with the study
definition and portable archive.

For statistical comparisons across every declared variant, use the
[common-cohort inference workflow](browsergym-inference.md). It binds the test
family to the complete trace and accounts for repeated tasks within a seed.
A [seeded experiment protocol](browsergym-protocol.md) builds matched studies
from the same task templates and audits what the phases actually observed.

To inspect progress after some cases finish, export the completed evidence and
compare the pairs with observations from both arms.

```sh
webagentbench benchmark browsergym-study-init examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/study.json policies-progress.db
webagentbench benchmark browsergym-work policies-progress.db --limit 4
webagentbench benchmark browsergym-export policies-progress.db progress-trace.json --allow-partial
webagentbench benchmark browsergym-study-report examples/browsergym/study.json \
  progress-trace.json --allow-partial --details > progress-report.json
webagentbench benchmark browsergym-study-verify examples/browsergym/study.json \
  progress-trace.json progress-report.json
```

The progress report lists jointly recorded cases, cases present in one arm,
and cases yet to record an outcome. Each comparison uses only jointly recorded
cases with matching resets. If an arm has no joint observations, its comparison
is empty until both arms produce evidence. Run verification with the trace
that produced the report.

```sh
webagentbench benchmark browsergym-study-diagnose examples/browsergym/study.json \
  progress-trace.json observed --allow-partial > progress-diagnosis.json
webagentbench benchmark browsergym-study-verify-diagnostics examples/browsergym/study.json \
  progress-trace.json progress-diagnosis.json
```

The diagnosis lists which cases each arm has recorded and locates the first
behavioral difference for each pair with matching resets. If only one arm has
recorded a case, the output shows its progress even before a pair is available.
Use `--baseline` to choose a different arm and `--case` to focus on one cohort
case. Omit `--allow-partial` when both arms come from the complete study trace.

A cohort may include up to eight arms with distinct names. The compiled suite
has the regular BrowserGym limits of 32 cases and 192 observation frames across
all arms. Python callers can use `BrowserGymStudy.load(path).schedule()` to
initialize a `BrowserGymRunStore` and `compare_browsergym_study` to report on
its exported trace. [Pairing and statistical details](browsergym-comparison.md)

## Export one policy arm

```sh
webagentbench benchmark browsergym-study-export-arm examples/browsergym/study.json \
  policies-trace.json fixed fixed.json
webagentbench benchmark browsergym-study-export-arm examples/browsergym/study.json \
  policies-trace.json observed observed.json
webagentbench benchmark browsergym-study-verify-arm examples/browsergym/study.json \
  policies-trace.json observed observed.json
webagentbench benchmark browsergym-diagnostics-html fixed.json observed.json arm-review.html
```

Each arm restores the cohort's case IDs and retains its own recorded actions,
observations, and screenshots. The receipt links the exported trace to the
study and the original schedule archive. With `--allow-partial`, export and
verification use the cases already recorded for the selected arm. The receipt
lists the case IDs still missing from that arm. In Python, use
`extract_browsergym_study_arm` and `verify_browsergym_study_arm`.

## Author a local task in Python

The [book return example](../examples/browsergym/returns/study.py) creates its
dataset, typed task, and matched policy study in Python. `BrowserPlan.from_fixtures`
captures the declared HTML and script files, records their hashes, and binds the
task IDs to the dataset. The resulting plan uses the regular JSON manifest.

```sh
python examples/browsergym/returns/study.py scratch/book-returns --limit 3 --worker-timeout 15
python examples/browsergym/returns/study.py scratch/book-returns --worker-timeout 15
webagentbench benchmark browsergym-study-verify scratch/book-returns/study.json \
  scratch/book-returns/trace.json scratch/book-returns/comparison.json
```

The first invocation saves three cases in `study.sqlite`. The next invocation
finishes the remaining five and writes the portable trace, matched comparison,
and `review.html`. Open the review page to inspect the screenshot and observed
values at each decision in the first wrong-bin case. The four default seeds
give the fixed-bin and observed-bin policies two and four successful cases,
respectively. Both policy arms use the same task, seeds, actions, and budget.

Use repeated `--seed` options to change the cohort. Edit the task declaration
and policy in the Python file or supply another directory with `returns.html`
and `returns.js` via `--fixture-root`. Choose a new output directory when
changing the seed cohort, fixture bytes, or task contract. On POSIX,
`--worker-timeout` selects process supervision for the durable queue. Omit it
to run the same study inside the caller's process.
