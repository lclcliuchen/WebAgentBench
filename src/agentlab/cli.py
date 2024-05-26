"""AgentLab v2 command-line interface."""

import argparse
import sqlite3
from itertools import islice
from pathlib import Path

from . import __version__, compare_experiments
from .benchmark import BenchmarkDataset, RecordedPredictions, evaluate_predictions
from .browser import DEFAULT_TIMEOUT_MS, BrowserPlan, run_browser_benchmark
from .model import Plan, json_text, load_json
from .store import STATES, ExperimentStore


def _nonnegative(text):
    try:
        number = int(text, 10)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected a nonnegative integer") from error
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return number


def _configuration(text):
    try:
        value = load_json(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return value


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
    run.add_argument(
        "--lease-seconds", type=_nonnegative, default=60,
        help="seconds until another local worker may reclaim a trial (default: 60)",
    )
    schedule = commands.add_parser("schedule", help="inspect pending work and outstanding worker leases")
    schedule.add_argument("store", type=Path)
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
    compare = commands.add_parser("compare", help="compare two configurations on matched samples")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.add_argument("--baseline-config", type=_configuration, metavar="JSON")
    compare.add_argument("--candidate-config", type=_configuration, metavar="JSON")
    compare.add_argument("--details", action="store_true", help="include sample-level pass/fail changes")
    compare.add_argument("--recompute", action="store_true", help="independently reevaluate saved outcomes")
    benchmark = commands.add_parser("benchmark", help="audit local datasets and score recorded predictions")
    benchmark_commands = benchmark.add_subparsers(dest="benchmark_command", required=True)
    describe = benchmark_commands.add_parser("describe", help="validate a dataset and show its identity")
    describe.add_argument("dataset", type=Path)
    evaluate = benchmark_commands.add_parser("evaluate", help="evaluate a local prediction artifact")
    evaluate.add_argument("dataset", type=Path)
    evaluate.add_argument("predictions", type=Path)
    evaluate.add_argument("--details", action="store_true", help="include each case's status and answers")
    evaluate.add_argument("--require-complete", action="store_true", help="reject missing answers and abstentions")
    browser = benchmark_commands.add_parser("browser", help="execute a plan against local Chromium fixtures")
    browser.add_argument("dataset", type=Path)
    browser.add_argument("plan", type=Path)
    browser.add_argument("--fixture-root", type=Path, help="read fixture files relative to this directory")
    browser.add_argument("--timeout-ms", type=_nonnegative, default=DEFAULT_TIMEOUT_MS, help="per-case timeout")
    browser.add_argument("--trace", action="store_true", help="include plan identity and per-case outcomes")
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
        elif args.command == "compare":
            output = compare_experiments(
                args.baseline, args.candidate, baseline_config=args.baseline_config,
                candidate_config=args.candidate_config, details=args.details, recompute=args.recompute,
            )
        elif args.command == "benchmark":
            dataset = BenchmarkDataset.load(args.dataset)
            if args.benchmark_command == "describe":
                output = dataset.describe()
            elif args.benchmark_command == "browser":
                plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
                run = run_browser_benchmark(dataset, plan, timeout_ms=args.timeout_ms)
                output = run.to_dict() if args.trace else run.predictions.to_dict()
            else:
                output = evaluate_predictions(
                    dataset, RecordedPredictions.load(args.predictions),
                    details=args.details, require_complete=args.require_complete,
                )
        else:
            with ExperimentStore(args.store, readonly=args.command != "run") as store:
                if args.command == "run":
                    output = store.run(
                        limit=args.limit, retry_failed=args.retry_failed, lease_seconds=args.lease_seconds,
                    )
                elif args.command == "schedule":
                    output = store.schedule()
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
