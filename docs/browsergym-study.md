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

agentlab benchmark browsergym-study-init examples/browsergym/dataset.json \
  examples/browsergym/plan.json examples/browsergym/study.json policies.db
agentlab benchmark browsergym-work policies.db --limit 4
agentlab benchmark browsergym-status policies.db
agentlab benchmark browsergym-work policies.db
agentlab benchmark browsergym-export policies.db policies-trace.json
agentlab benchmark browsergym-study-report examples/browsergym/study.json \
  policies-trace.json --details > policies-report.json
agentlab benchmark browsergym-study-verify examples/browsergym/study.json \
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
agentlab benchmark browsergym-export policies.db progress-trace.json --allow-partial
agentlab benchmark browsergym-study-report examples/browsergym/study.json \
  progress-trace.json --allow-partial --details > progress-report.json
agentlab benchmark browsergym-study-verify examples/browsergym/study.json \
  progress-trace.json progress-report.json
```

The progress report lists jointly recorded cases, cases present in one arm,
and cases yet to record an outcome. Each comparison uses only jointly recorded
cases with matching resets. If an arm has no joint observations, its comparison
is empty until both arms produce evidence. Run verification with the trace
that produced the report.

A cohort may include up to eight arms with distinct names. The compiled suite
has the regular BrowserGym limits of 32 cases and 192 observation frames across
all arms. Python callers can use `BrowserGymStudy.load(path).schedule()` to
initialize a `BrowserGymRunStore` and `compare_browsergym_study` to report on
its exported trace. [Pairing and statistical details](browsergym-comparison.md)
