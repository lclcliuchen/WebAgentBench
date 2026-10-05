"""Resume a local keyboard benchmark with a direct Python decision provider."""

import argparse
import json
from pathlib import Path

from webagentbench import (
    BenchmarkDataset,
    BrowserGymSuite,
    BrowserPlan,
    BrowserPolicyRequest,
    run_browsergym_model,
)


class _PauseRequested(Exception):
    """Stop after the requested number of new model decisions."""


class KeyboardPolicy:
    """Select a declared form action using the current reference field."""

    provider_id = "local-python"
    model_id = "keyboard-intake"

    def __init__(self, pause_after: int | None):
        self.pause_after = pause_after
        self.calls = 0

    def predict(self, request: BrowserPolicyRequest) -> dict:
        if self.calls == self.pause_after:
            raise _PauseRequested
        self.calls += 1
        values = {name: value for name, _, value in request.observations}
        offered = {name for name, _ in request.actions}
        if not values["dom.reference"]:
            choice = "type-reference"
        elif "cancel" in offered:
            choice = "cancel"
        else:
            choice = "submit"
        return {
            "schema_version": 1,
            "request_id": request.id,
            "action_id": choice if choice in offered else None,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory for the checkpoint and trace")
    parser.add_argument("--pause-after", type=int, metavar="N", help="stop after N new decisions")
    args = parser.parse_args()
    if args.pause_after is not None and args.pause_after < 0:
        parser.error("--pause-after requires a nonnegative integer")

    inputs = Path(__file__).resolve().parent
    args.directory.mkdir(parents=True, exist_ok=True)
    provider = KeyboardPolicy(args.pause_after)
    suite = BrowserGymSuite.load(inputs / "suite.json").to_dict()
    for case in suite["cases"]:
        case["screenshot_caret"] = "hide"
    try:
        result = run_browsergym_model(
            BenchmarkDataset.load(inputs / "dataset.json"),
            BrowserPlan.load(inputs / "plan.json"),
            BrowserGymSuite.from_dict(suite),
            provider,
            checkpoint=args.directory / "decisions.sqlite",
        )
    except _PauseRequested:
        print(json.dumps({"paused": True, "new_decisions": provider.calls}))
        return 75
    result.save(args.directory / "model.json")
    print(json.dumps({**result.summary(), "new_decisions": provider.calls}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
