"""Author a local browser task, compare two policies, and review their decisions."""

import argparse
import json
from pathlib import Path

from webagentbench import (
    BenchmarkDataset,
    BrowserGymRunStore,
    BrowserGymStudy,
    BrowserPlan,
    compare_browsergym_study,
    replay_browsergym_trace,
    write_browsergym_review_ui,
)

BINS = ("standard", "oversize")
DEFAULT_SEEDS = (42, 73, 108, 109)
RECORD = {"type": "click", "target": "record"}


def task_definition():
    return {
        "id": "book-return",
        "page": "returns.html",
        "max_steps": 2,
        "observations": [
            {"name": "accession", "type": "text", "target": "accession"},
            {"name": "requested", "type": "text", "target": "requested"},
            {"name": "bin", "type": "value", "target": "bin"},
            {"name": "state", "type": "text", "target": "state"},
            {"name": "receipt", "type": "text", "target": "receipt"},
        ],
        "result": "receipt",
        "success": [{"observation": "state", "op": "eq", "value": "recorded"}],
        "failure": [{"observation": "state", "op": "eq", "value": "wrong-bin"}],
        "policy": {
            "initial_state": "choose",
            "states": [
                {
                    "name": "choose",
                    "rules": [
                        {
                            "when": [],
                            "action": {
                                "type": "select",
                                "target": "bin",
                                "value_from": "requested",
                            },
                            "next_state": "record",
                        }
                    ],
                },
                {
                    "name": "record",
                    "rules": [{"when": [], "action": RECORD, "next_state": "record"}],
                },
            ],
        },
    }


def prepare_study(fixture_root, seeds):
    dataset = BenchmarkDataset.from_dict(
        {
            "schema_version": 1,
            "name": "book-returns",
            "cases": [{"id": "book-return", "expected": "Return recorded"}],
        }
    )
    plan = BrowserPlan.from_fixtures(
        dataset, fixture_root, ("returns.html", "returns.js"), [task_definition()]
    )
    choices = [
        {"id": f"select-{name}", "action": {"type": "select", "target": "bin", "value": name}}
        for name in BINS
    ]
    selection_rules = [
        {
            "when": [
                {"source": "dom", "observation": "requested", "op": "eq", "value": name},
                {"source": "dom", "observation": "bin", "op": "ne", "value_from": "requested"},
            ],
            "action": f"select-{name}",
        }
        for name in BINS
    ]
    record_rule = {
        "when": [{"source": "dom", "observation": "bin", "op": "eq", "value_from": "requested"}],
        "action": "record",
    }
    study = BrowserGymStudy.from_dict(
        {
            "schema_version": 1,
            "name": "book-return-study",
            "baseline": "fixed-bin",
            "cohort": {
                "schema_version": 1,
                "plan_id": plan.id,
                "cases": [
                    {
                        "id": f"return-{seed}",
                        "task_id": "book-return",
                        "registration": "browsergym/webagentbench-book-return-v0",
                        "seed": seed,
                        "goal": "Record the book return in the requested bin.",
                        "max_steps": 2,
                        "timeout_ms": 10_000,
                        "actions": [*choices, {"id": "record", "action": RECORD}],
                        "script": ["select-standard", "record"],
                    }
                    for seed in seeds
                ],
            },
            "variants": {
                "observed-bin": {
                    "tasks": {
                        "book-return": {
                            "policy": {
                                "schema_version": 1,
                                "rules": [*selection_rules, record_rule],
                            },
                        }
                    }
                }
            },
        }
    )
    return dataset, plan, study


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run(output, fixture_root, seeds, *, limit=None, worker_timeout=None):
    dataset, plan, study = prepare_study(fixture_root, seeds)
    output.mkdir(parents=True, exist_ok=True)
    with BrowserGymRunStore(output / "study.sqlite", create=True) as store:
        store.initialize(dataset, plan, study.schedule())
        write_json(output / "dataset.json", dataset.to_dict())
        write_json(output / "plan.json", plan.to_dict())
        write_json(output / "study.json", study.to_dict())
        worker = store.run(limit=limit, worker_timeout=worker_timeout)
        status = store.status()
        if status["pending"]:
            return {"worker": worker, "status": status}
        trace = store.export()
    trace.save(output / "trace.json")
    replay = replay_browsergym_trace(trace)
    comparison = compare_browsergym_study(study, trace, details=True)
    write_json(output / "comparison.json", comparison)
    rows = trace.to_dict()["cases"]
    review_case = next(
        (
            row["id"]
            for row in rows
            if row["steps"] and row["steps"][-1]["observation"]["status"] == "wrong_action"
        ),
        rows[0]["id"],
    )
    with (output / "review.html").open("w", encoding="utf-8") as page:
        review = write_browsergym_review_ui(trace, page, case_id=review_case)
    return {
        "worker": worker,
        "status": status,
        "replay": replay,
        "review": {"case_id": review_case, **review},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--fixture-root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument(
        "--seed", type=int, action="append", help="repeat to choose the matched seeds"
    )
    parser.add_argument("--limit", type=int, help="stop after this many case claims")
    parser.add_argument("--worker-timeout", type=int, help="supervise the local worker on POSIX")
    args = parser.parse_args()
    result = run(
        args.output,
        args.fixture_root,
        args.seed or DEFAULT_SEEDS,
        limit=args.limit,
        worker_timeout=args.worker_timeout,
    )
    print(json.dumps(result, sort_keys=True))
