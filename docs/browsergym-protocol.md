# Predeclare BrowserGym development and evaluation cohorts

Use a single protocol to freeze the fixture plan, task templates, policy
variants, and phase seeds. Each phase expands every task template across its
assigned seeds. Both phases inherit the same action inventory, budgets,
goals, and policy overrides. A change to either seed assignment or a
template changes the protocol identity and the resulting study schedules.

The [stock and routing protocol](../examples/browsergym/protocol.json) uses
development seeds 100 and 101 and evaluation seeds 102 and 103. Run it with
the installed BrowserGym extra and Chromium.

```sh
for phase in development evaluation
do
  agentlab benchmark browsergym-protocol-compile examples/browsergym/protocol.json \
    "$phase" > "$phase-study.json"
  agentlab benchmark browsergym-study-init examples/browsergym/dataset.json \
    examples/browsergym/plan.json "$phase-study.json" "$phase.db"
  agentlab benchmark browsergym-work "$phase.db" --limit 4
  agentlab benchmark browsergym-work "$phase.db"
  agentlab benchmark browsergym-export "$phase.db" "$phase-trace.json"
done

agentlab benchmark browsergym-protocol-audit examples/browsergym/protocol.json \
  development-trace.json evaluation-trace.json --details > reset-audit.json
agentlab benchmark browsergym-protocol-verify-audit examples/browsergym/protocol.json \
  development-trace.json evaluation-trace.json reset-audit.json
```

The audit validates the schedule and pinned runtime for both archives. It
compares within-task resets using the typed DOM values, accessible names,
status, and answer. Each detailed row shows matching development seeds
and repeated resets at other evaluation seeds. The report counts evaluation
cases with any arm matching a development state. Compile, audit, and report
verification run offline.

All four evaluation cases in the stock and routing example repeat observed
development states because both fixtures vary by seed parity. Inspect the
audit before interpreting a seed-disjoint comparison as evidence about unseen
observations. The [paired inference workflow](browsergym-inference.md) measures
policy effects within a phase on the common verified reset cohort.
