"""AgentLab v2 command-line interface."""

import argparse
from itertools import islice
from pathlib import Path
import sqlite3

from . import __version__
from .model import Plan, json_text
from .store import ExperimentStore, STATES


def _nonnegative(text):
    try:
        number = int(text, 10)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected a nonnegative integer") from error
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return number


def _parser():
    parser = argparse.ArgumentParser(
        prog="agentlab", description="Run and inspect deterministic offline experiment plans.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("plan", help="validate a manifest and preview its trial matrix")
    preview.add_argument("manifest", type=Path)
    preview.add_argument("--preview", type=_nonnegative, default=10)
    init = commands.add_parser("init", help="initialize a SQLite store with every planned trial")
    init.add_argument("manifest", type=Path)
    init.add_argument("store", type=Path)
    run = commands.add_parser("run", help="execute pending trials and commit each outcome")
    run.add_argument("store", type=Path)
    run.add_argument("--limit", type=_nonnegative)
    run.add_argument("--retry-failed", action="store_true")
    query = commands.add_parser("query", help="emit trial records as ordered JSON Lines")
    query.add_argument("store", type=Path)
    query.add_argument("--state", choices=STATES)
    query.add_argument("--sample")
    query.add_argument("--limit", type=_nonnegative)
    report = commands.add_parser("report", help="summarize the whole experiment and each configuration")
    report.add_argument("store", type=Path)
    verify = commands.add_parser("verify", help="validate a store against its manifest and checksums")
    verify.add_argument("store", type=Path)
    verify.add_argument("--recompute", action="store_true")
    return parser


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            plan = Plan.load(args.manifest)
            output = {
                "plan_id": plan.id, "name": plan.name, "evaluator": plan.evaluator, "trials": plan.size,
                "preview": [trial.to_dict() for trial in islice(plan.trials(), args.preview)],
            }
        elif args.command == "init":
            plan = Plan.load(args.manifest)
            with ExperimentStore(args.store, create=True) as store:
                output = {"created": store.initialize(plan), "plan_id": plan.id, "trials": plan.size}
        else:
            with ExperimentStore(args.store, readonly=args.command != "run") as store:
                if args.command == "run":
                    output = store.run(limit=args.limit, retry_failed=args.retry_failed)
                elif args.command == "query":
                    for row in store.query(state=args.state, sample_id=args.sample, limit=args.limit):
                        print(json_text(row))
                    return 0
                elif args.command == "report":
                    output = store.report()
                else:
                    output = store.verify(recompute=args.recompute)
        print(json_text(output))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    return 0
