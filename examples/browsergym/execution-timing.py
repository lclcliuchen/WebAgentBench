"""Measure two local queue batches and inspect timing coverage after trace import."""

import argparse
import json
from pathlib import Path

from webagentbench import BenchmarkDataset, BrowserGymRunStore, BrowserGymSuite, BrowserPlan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for both queues and their trace")
    output = parser.parse_args().output
    output.mkdir(parents=True)

    inputs = Path(__file__).resolve().parent
    dataset = BenchmarkDataset.load(inputs / "dataset.json")
    plan = BrowserPlan.load(inputs / "plan.json")
    suite = BrowserGymSuite.load(inputs / "suite.json")
    with BrowserGymRunStore(output / "measured.db", create=True) as store:
        store.initialize(dataset, plan, suite)
        store.run(limit=2)
        first_batch = store.execution_report()["totals"]
    with BrowserGymRunStore(output / "measured.db") as store:
        store.run()
        measured = store.execution_report(details=True)
        trace = store.export()
        trace.save(output / "trace.json")

    with BrowserGymRunStore(output / "restored.db", create=True) as restored:
        restored.initialize_from_trace(suite, trace)
        imported = restored.execution_report(details=True)
        if restored.export().id != trace.id:
            raise RuntimeError("Restored queue exported different case evidence")

    print(
        json.dumps(
            {"first_batch": first_batch, "measured": measured, "restored": imported}, indent=2
        )
    )


if __name__ == "__main__":
    main()
