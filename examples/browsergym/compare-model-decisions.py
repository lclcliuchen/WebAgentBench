"""Run and compare two local policies on the same seeded dispatch cases."""

import argparse
import json
from pathlib import Path

from webagentbench import (
    BenchmarkDataset,
    BrowserGymSuite,
    BrowserPlan,
    BrowserPolicyRequest,
    diagnose_browsergym_model_runs,
    run_browsergym_model,
)


class DispatchPolicy:
    """Choose from the dispatch form's declared actions."""

    provider_id = "local-python"

    def __init__(self, model_id: str, *, use_observed_depot: bool):
        self.model_id = model_id
        self.use_observed_depot = use_observed_depot

    def predict(self, request: BrowserPolicyRequest) -> dict:
        signals = {name: value for name, _, value in request.observations}
        if request.step == 0:
            if self.use_observed_depot:
                action = f"select-{signals['dom.requested']}"
            else:
                action = None if request.case_id == "shipment-123" else "select-west"
        else:
            action = "confirm" if request.step == 1 else "send"
        return {"schema_version": 1, "request_id": request.id, "action_id": action}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="output directory for both model archives")
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)

    examples = Path(__file__).resolve().parent
    dataset = BenchmarkDataset.load(examples / "dataset.json")
    plan = BrowserPlan.load(examples / "heldout" / "plan.json")
    suite = BrowserGymSuite.load(examples / "heldout" / "suite.json")
    fixed = DispatchPolicy("fixed-west", use_observed_depot=False)
    observed = DispatchPolicy("requested-depot", use_observed_depot=True)
    baseline = run_browsergym_model(dataset, plan, suite, fixed, visual=True)
    candidate = run_browsergym_model(dataset, plan, suite, observed, visual=True)
    baseline.save(args.directory / "baseline.json")
    candidate.save(args.directory / "candidate.json")
    report = diagnose_browsergym_model_runs(baseline, candidate)
    (args.directory / "diagnostics.json").write_text(
        json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="ascii",
    )
    print(json.dumps(report["coverage"], sort_keys=True))


if __name__ == "__main__":
    main()
