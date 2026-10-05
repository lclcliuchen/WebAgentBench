"""Run and compare a predeclared task holdout on the bundled BrowserGym fixtures."""

import argparse
import json
from pathlib import Path

from webagentbench import (
    BenchmarkDataset,
    BrowserGymProtocol,
    BrowserPlan,
    analyze_browsergym_protocol_phase,
    audit_browsergym_protocol,
    run_browsergym_suite,
)

_FIXTURES = Path(__file__).resolve().parent


def _save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _protocol():
    definition = BrowserGymProtocol.load(_FIXTURES / "protocol.json").to_dict()
    definition.update(
        name="routing-task-holdout",
        schema_version=3,
        seeds_per_block=1,
        phase_tasks={"development": ["stock"], "evaluation": ["stock", "routing"]},
    )
    return BrowserGymProtocol.from_dict(definition)


def run(directory):
    """Seal the design, run its local cases, and write audits and reports to a directory."""
    directory.mkdir(parents=True, exist_ok=True)
    protocol = _protocol()
    _save(directory / "protocol.json", protocol.to_dict())
    dataset = BenchmarkDataset.load(_FIXTURES / "dataset.json")
    plan = BrowserPlan.load(_FIXTURES / "plan.json")

    phases = {}
    for phase in ("development", "evaluation"):
        paths = []
        for block, study in enumerate(protocol.studies(phase)):
            path = directory / f"{phase}-{block}.json"
            run_browsergym_suite(dataset, plan, study.schedule()).save(path)
            paths.append(path)
        phases[phase] = paths
    development, evaluation = phases["development"], phases["evaluation"]
    audit = audit_browsergym_protocol(protocol, development, evaluation, details=True)
    _save(directory / "audit.json", audit)

    analyses = {}
    for name, scope, novel_only in (
        ("all-tasks", "all", False),
        ("held-out-tasks", "held-out", False),
        ("novel-shared-tasks", "shared", True),
    ):
        report = analyze_browsergym_protocol_phase(
            protocol,
            "evaluation",
            evaluation,
            development=development,
            task_scope=scope,
            novel_only=novel_only,
            cluster="seed-and-reset",
            details=True,
        )
        _save(directory / f"{name}.json", report)
        analyses[name] = {"analysis_id": report["analysis_id"], "coverage": report["coverage"]}
    return {
        "protocol_id": protocol.id,
        "audit_id": audit["audit_id"],
        "task_split": audit["task_split"],
        "overlap": audit["overlap"],
        "analyses": analyses,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="Directory for the protocol, case archives, and reports"
    )
    args = parser.parse_args()
    print(json.dumps(run(args.output), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
