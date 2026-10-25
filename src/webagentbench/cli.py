"""WebAgentBench command-line interface."""

import argparse
import os
import sqlite3
from contextlib import nullcontext
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import __version__, compare_experiments
from .benchmark import BenchmarkDataset, RecordedPredictions, evaluate_predictions
from .browser import (
    DEFAULT_TIMEOUT_MS,
    BrowserPlan,
    load_browser_trace,
    replay_browser_trace,
    run_browser_benchmark,
)
from .browser_html import write_browser_report
from .browser_policy import (
    BrowserPolicyEvidence,
    BrowserPolicySpec,
    RecordedBrowserPolicyProvider,
    replay_browser_policy,
    run_browser_policy,
)
from .browser_policy_comparison import (
    compare_browser_policy_usage,
    verify_browser_policy_usage_comparison,
)
from .browser_policy_http import (
    DEFAULT_HTTP_POLICY_RESPONSE_BYTES,
    DEFAULT_HTTP_POLICY_TIMEOUT_MS,
    MAX_HTTP_POLICY_COMPLETION_TOKENS,
    HTTPBrowserPolicyProvider,
)
from .browser_policy_usage import BrowserPolicyPrices, summarize_browser_policy_usage
from .browser_policy_visual import BrowserPolicyViewport
from .browser_report import compare_browser_runs
from .browser_store import DEFAULT_LEASE_SECONDS, BrowserRunStore, _validate_shard
from .browser_study import BrowserStudy, BrowserStudyStore
from .browser_study_analysis import (
    analyze_browser_study,
    load_browser_study_analysis,
    verify_browser_study_analysis,
)
from .browser_study_archive import (
    BrowserStudyArchive,
    merge_browser_study_archives,
    write_browser_study_archive,
)
from .browser_study_cases import browser_study_cases, verify_browser_study_cases
from .browser_study_matrix import BrowserStudyMatrix
from .browser_study_variants import compare_browser_variants, verify_browser_variants
from .browser_visual import (
    BrowserVisualEvidence,
    BrowserVisualSpec,
    capture_browser_visual,
    compare_browser_visual,
    replay_browser_visual,
)
from .browser_visual_report import (
    DEFAULT_VISUAL_REPORT_BYTES,
    write_browser_visual_report,
)
from .browsergym import (
    BrowserGymSuite,
    BrowserGymTrace,
    _write_archive_bytes,
    replay_browsergym_trace,
    run_browsergym_suite,
)
from .browsergym_case_table import (
    verify_browsergym_study_cases,
    write_browsergym_study_cases,
)
from .browsergym_comparison import (
    compare_browsergym_traces,
    verify_browsergym_comparison,
)
from .browsergym_coordinator import MAX_BROWSERGYM_WORKERS
from .browsergym_diagnostics import (
    diagnose_browsergym_traces,
    verify_browsergym_diagnostics,
)
from .browsergym_diagnostics_html import (
    DEFAULT_BROWSERGYM_DIAGNOSTICS_HTML_BYTES,
    write_browsergym_diagnostics_html,
)
from .browsergym_feedback import (
    BrowserGymFeedback,
    BrowserGymFeedbackRun,
    browsergym_review,
    replay_browsergym_feedback,
    run_browsergym_feedback,
    save_browsergym_review_png,
)
from .browsergym_inference import (
    analyze_browsergym_study,
    verify_browsergym_study_inference,
)
from .browsergym_merge import merge_browsergym_traces
from .browsergym_model import (
    BrowserGymModelRun,
    replay_browsergym_model,
    run_browsergym_model,
)
from .browsergym_model_budget import BrowserGymCostBudget, BrowserGymTokenBudget
from .browsergym_model_call_table import (
    verify_browsergym_model_calls,
    write_browsergym_model_calls,
)
from .browsergym_model_comparison import (
    _MAX_MODEL_COMPARISON_BYTES,
    compare_browsergym_model_runs,
    verify_browsergym_model_comparison,
)
from .browsergym_model_diagnostics import (
    diagnose_browsergym_model_runs,
    verify_browsergym_model_diagnostics,
)
from .browsergym_model_diagnostics_html import (
    DEFAULT_MODEL_DIAGNOSTICS_HTML_BYTES,
    write_browsergym_model_diagnostics_html,
)
from .browsergym_policy_eval import (
    BrowserGymPolicyEvaluation,
    evaluate_browsergym_policy_fit,
    replay_browsergym_policy_evaluation,
)
from .browsergym_policy_fit import (
    _MAX_TRAINING_RUNS,
    BrowserGymPolicyFit,
    BrowserGymPolicyFitSpec,
)
from .browsergym_protocol import BROWSERGYM_PROTOCOL_PHASES, BrowserGymProtocol
from .browsergym_protocol_audit import (
    audit_browsergym_protocol,
    verify_browsergym_protocol_audit,
)
from .browsergym_protocol_checkpoint import BrowserGymProtocolCheckpoint
from .browsergym_protocol_inference import (
    BROWSERGYM_PROTOCOL_CLUSTERS,
    BROWSERGYM_PROTOCOL_TASK_SCOPES,
    analyze_browsergym_protocol_phase,
    verify_browsergym_protocol_inference,
)
from .browsergym_protocol_store import (
    BrowserGymProtocolStore,
    merge_browsergym_protocol_checkpoints,
)
from .browsergym_protocol_workload import BrowserGymProtocolWorkload
from .browsergym_quality import (
    BrowserGymQualityCriteria,
    assess_browsergym_quality,
    verify_browsergym_quality,
)
from .browsergym_repeats import audit_browsergym_repeats, verify_browsergym_repeat_audit
from .browsergym_review_ui import (
    DEFAULT_BROWSERGYM_REVIEW_UI_BYTES,
    write_browsergym_review_ui,
)
from .browsergym_step_table import verify_browsergym_steps, write_browsergym_steps
from .browsergym_store import (
    BROWSERGYM_RETRY_ORDERS,
    DEFAULT_BROWSERGYM_ATTEMPTS,
    DEFAULT_BROWSERGYM_LEASE_SECONDS,
    BrowserGymRunStore,
)
from .browsergym_study import (
    BrowserGymStudy,
    _arm_receipt,
    compare_browsergym_study,
    extract_browsergym_study_arm,
    verify_browsergym_study,
    verify_browsergym_study_arm,
)
from .browsergym_study_diagnostics import (
    diagnose_browsergym_study,
    verify_browsergym_study_diagnostics,
)
from .browsergym_suite import _read_json
from .browsergym_workload import BrowserGymWorkload
from .miniwob import (
    _RUN_BYTES,
    MiniWoBSuite,
    load_miniwob_trace,
    replay_miniwob,
    run_miniwob,
)
from .miniwob_case_table import verify_miniwob_cases, write_miniwob_cases
from .miniwob_cohort import (
    audit_miniwob_cohorts,
    compile_miniwob_cohort,
    verify_miniwob_cohort,
    verify_miniwob_cohort_audit,
)
from .miniwob_comparison import compare_miniwob_runs, verify_miniwob_comparison
from .miniwob_decisions import explain_miniwob_decision, verify_miniwob_decision
from .miniwob_diagnostics import diagnose_miniwob_runs, verify_miniwob_diagnostics
from .miniwob_diagnostics_html import (
    DEFAULT_MINIWOB_DIAGNOSTICS_HTML_BYTES,
    write_miniwob_diagnostics_html,
)
from .miniwob_execution_comparison import (
    compare_miniwob_execution,
    verify_miniwob_execution_comparison,
)
from .miniwob_quality import (
    MiniWoBQualityCriteria,
    assess_miniwob_quality,
    verify_miniwob_quality,
)
from .miniwob_registry import audit_miniwob_registry
from .miniwob_repeats import audit_miniwob_repeats, verify_miniwob_repeat_audit
from .miniwob_shards import merge_miniwob_traces, partition_miniwob_suite
from .miniwob_step_table import verify_miniwob_steps, write_miniwob_steps
from .miniwob_store import (
    _JOB_STATES,
    DEFAULT_MINIWOB_LEASE_SECONDS,
    MINIWOB_RETRY_ORDERS,
    MiniWoBRunStore,
)
from .miniwob_workload import MiniWoBWorkload
from .model import Plan, json_text, load_json
from .store import STATES, ExperimentStore, _require_distinct_output
from .store import _sqlite_files as _browsergym_database_paths

_CHECKPOINT_RECEIPT_BYTES = 16 << 10


def _nonnegative(text):
    try:
        number = int(text, 10)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected a nonnegative integer") from error
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return number


def _positive(text):
    number = _nonnegative(text)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def _boolean(text):
    if text == "true":
        return True
    if text == "false":
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _configuration(text):
    try:
        value = load_json(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return value


def _shard(text):
    try:
        index, count = (int(value, 10) for value in text.split("/"))
        return _validate_shard((index, count))
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected INDEX/COUNT with a zero-based index") from error


def _parser():
    parser = argparse.ArgumentParser(
        prog="webagentbench",
        description="Run and inspect deterministic offline experiment plans.",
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
        "--batch",
        type=_positive,
        default=1,
        help="claim and commit this many trials per transaction (default: 1)",
    )
    run.add_argument(
        "--lease-seconds",
        type=_nonnegative,
        default=60,
        help="seconds until another local worker may reclaim a trial (default: 60)",
    )
    schedule = commands.add_parser(
        "schedule", help="inspect pending work and outstanding worker leases"
    )
    schedule.add_argument("store", type=Path)
    query = commands.add_parser("query", help="emit trial records as ordered JSON Lines")
    query.add_argument("store", type=Path)
    query.add_argument("--state", choices=STATES)
    query.add_argument("--sample")
    query.add_argument(
        "--passed",
        type=_boolean,
        metavar="true|false",
        help="restrict completed trials by pass outcome",
    )
    query.add_argument(
        "--error",
        help="restrict failed trials by exact error message",
    )
    query.add_argument(
        "--config",
        type=_configuration,
        metavar="JSON",
        help="restrict to one configuration selector",
    )
    query.add_argument("--limit", type=_nonnegative)
    query.add_argument(
        "--after-position",
        type=_nonnegative,
        help="resume after the last trial position returned by a previous query",
    )
    report = commands.add_parser(
        "report", help="summarize the whole experiment and each configuration"
    )
    report.add_argument("store", type=Path)
    verify = commands.add_parser(
        "verify", help="validate a store against its manifest and checksums"
    )
    verify.add_argument("store", type=Path)
    verify.add_argument("--recompute", action="store_true")
    checkpoint = commands.add_parser(
        "checkpoint", help="copy a verified experiment store without active worker leases"
    )
    checkpoint.add_argument("store", type=Path)
    checkpoint.add_argument("output", type=Path)
    verify_checkpoint = commands.add_parser(
        "verify-checkpoint", help="verify a detached experiment store and its receipt"
    )
    verify_checkpoint.add_argument("store", type=Path)
    verify_checkpoint.add_argument("receipt", type=Path)
    compare = commands.add_parser("compare", help="compare two configurations on matched samples")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.add_argument("--baseline-config", type=_configuration, metavar="JSON")
    compare.add_argument("--candidate-config", type=_configuration, metavar="JSON")
    compare.add_argument(
        "--details", action="store_true", help="include changes and unpaired sample states"
    )
    compare.add_argument(
        "--max-regressions",
        type=_nonnegative,
        metavar="N",
        help="exit 1 for incomplete pairs or more than N newly incorrect samples",
    )
    compare.add_argument(
        "--recompute", action="store_true", help="independently reevaluate saved outcomes"
    )
    benchmark = commands.add_parser(
        "benchmark", help="audit local datasets and score recorded predictions"
    )
    benchmark_commands = benchmark.add_subparsers(dest="benchmark_command", required=True)
    describe = benchmark_commands.add_parser(
        "describe", help="validate a dataset and show its identity"
    )
    describe.add_argument("dataset", type=Path)
    evaluate = benchmark_commands.add_parser(
        "evaluate", help="evaluate a local prediction artifact"
    )
    evaluate.add_argument("dataset", type=Path)
    evaluate.add_argument("predictions", type=Path)
    evaluate.add_argument(
        "--details", action="store_true", help="include each case's status and answers"
    )
    evaluate.add_argument(
        "--require-complete", action="store_true", help="reject missing answers and abstentions"
    )
    browser = benchmark_commands.add_parser(
        "browser", help="execute a plan against local Chromium fixtures"
    )
    browser.add_argument("dataset", type=Path)
    browser.add_argument("plan", type=Path)
    browser.add_argument(
        "--fixture-root", type=Path, help="read fixture files relative to this directory"
    )
    browser.add_argument(
        "--timeout-ms", type=_nonnegative, default=DEFAULT_TIMEOUT_MS, help="per-case timeout"
    )
    browser.add_argument(
        "--trace", action="store_true", help="include plan identity and per-case outcomes"
    )
    browser_replay = benchmark_commands.add_parser(
        "browser-replay", help="replay decisions from a saved browser trace"
    )
    browser_replay.add_argument("dataset", type=Path)
    browser_replay.add_argument("plan", type=Path)
    browser_replay.add_argument("trace", type=Path)
    browser_replay.add_argument("--fixture-root", type=Path)
    browser_replay.add_argument(
        "--rerun", action="store_true", help="rerun every case in a fresh Chromium context"
    )
    browser_init = benchmark_commands.add_parser(
        "browser-init", help="snapshot a browser plan in SQLite"
    )
    browser_init.add_argument("dataset", type=Path)
    browser_init.add_argument("plan", type=Path)
    browser_init.add_argument("store", type=Path)
    browser_init.add_argument("--fixture-root", type=Path)
    browser_init.add_argument("--timeout-ms", type=_nonnegative, default=DEFAULT_TIMEOUT_MS)
    browser_work = benchmark_commands.add_parser(
        "browser-work", help="run a worker against a browser store"
    )
    browser_work.add_argument("store", type=Path)
    browser_work.add_argument("--limit", type=_nonnegative, help="maximum number of case claims")
    browser_work.add_argument("--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT")
    browser_work.add_argument("--lease-seconds", type=_nonnegative, default=DEFAULT_LEASE_SECONDS)
    browser_work.add_argument(
        "--worker-timeout", type=int, metavar="SECONDS", help="supervise Chromium on POSIX"
    )
    browser_work.add_argument("--retry-failed", action="store_true")
    browser_status = benchmark_commands.add_parser(
        "browser-status", help="inspect a browser store's progress"
    )
    browser_status.add_argument("store", type=Path)
    browser_verify = benchmark_commands.add_parser(
        "browser-verify", help="check saved browser data and hashes"
    )
    browser_verify.add_argument("store", type=Path)
    browser_export = benchmark_commands.add_parser(
        "browser-export", help="export verified results from all shards"
    )
    browser_export.add_argument("store", type=Path)
    browser_export.add_argument("--trace", action="store_true")
    browser_export.add_argument("--allow-partial", action="store_true")
    browser_score = benchmark_commands.add_parser(
        "browser-score", help="score verified outcomes against the saved dataset"
    )
    browser_score.add_argument("store", type=Path)
    browser_score.add_argument("--details", action="store_true")
    browser_score.add_argument("--require-complete", action="store_true")
    browser_score.add_argument("--allow-partial", action="store_true")
    browser_compare = benchmark_commands.add_parser(
        "browser-compare", help="compare paired outcomes in two verified browser traces"
    )
    browser_compare.add_argument("dataset", type=Path)
    browser_compare.add_argument("baseline_plan", type=Path)
    browser_compare.add_argument("baseline_trace", type=Path)
    browser_compare.add_argument("candidate_plan", type=Path)
    browser_compare.add_argument("candidate_trace", type=Path)
    browser_compare.add_argument("--fixture-root", type=Path)
    browser_compare.add_argument("--allow-partial", action="store_true")
    browser_compare.add_argument("--details", action="store_true")
    browser_html = benchmark_commands.add_parser(
        "browser-html", help="write an offline report of verified cases and episode steps"
    )
    browser_html.add_argument("dataset", type=Path)
    browser_html.add_argument("plan", type=Path)
    browser_html.add_argument("trace", type=Path)
    browser_html.add_argument("output", type=Path)
    browser_html.add_argument("--fixture-root", type=Path)
    browser_html.add_argument("--allow-partial", action="store_true")
    visual_capture = benchmark_commands.add_parser(
        "browser-capture", help="capture verified screenshots and geometry from a local episode"
    )
    visual_capture.add_argument("dataset", type=Path)
    visual_capture.add_argument("plan", type=Path)
    visual_capture.add_argument("spec", type=Path)
    visual_capture.add_argument("output", type=Path)
    visual_capture.add_argument("--fixture-root", type=Path)
    visual_capture.add_argument("--timeout-ms", type=_nonnegative, default=DEFAULT_TIMEOUT_MS)
    visual_compare = benchmark_commands.add_parser(
        "browser-compare-visual", help="compare two verified visual archives"
    )
    visual_compare.add_argument("baseline", type=Path)
    visual_compare.add_argument("candidate", type=Path)
    visual_replay = benchmark_commands.add_parser(
        "browser-replay-visual", help="rerun the local fixture and compare the captured frames"
    )
    visual_replay.add_argument("archive", type=Path)
    visual_frame = benchmark_commands.add_parser(
        "browser-visual-frame", help="write one verified original viewport PNG"
    )
    visual_frame.add_argument("archive", type=Path)
    visual_frame.add_argument("case_id")
    visual_frame.add_argument("step", type=_nonnegative)
    visual_frame.add_argument("output", type=Path)
    visual_report = benchmark_commands.add_parser(
        "browser-visual-html", help="write an offline review of two visual archives"
    )
    visual_report.add_argument("baseline", type=Path)
    visual_report.add_argument("candidate", type=Path)
    visual_report.add_argument("output", type=Path)
    visual_report.add_argument("--case", action="append", dest="case_ids", metavar="ID")
    visual_report.add_argument("--only-changes", action="store_true")
    visual_report.add_argument(
        "--max-bytes", type=_nonnegative, default=DEFAULT_VISUAL_REPORT_BYTES
    )
    policy_run = benchmark_commands.add_parser(
        "browser-policy", help="run a local browser episode using recorded policy responses"
    )
    for name in ("dataset", "plan", "spec", "responses", "output"):
        policy_run.add_argument(name, type=Path)
    policy_run.add_argument("--fixture-root", type=Path)
    policy_run.add_argument("--timeout-ms", type=_nonnegative, default=DEFAULT_TIMEOUT_MS)
    policy_http = benchmark_commands.add_parser(
        "browser-policy-http", help="choose typed local fixture actions through a chat API"
    )
    for name in ("dataset", "plan", "spec", "output"):
        policy_http.add_argument(name, type=Path)
    _add_http_policy_options(policy_http)
    policy_http.add_argument("--visual-viewport", metavar="WIDTHxHEIGHT")
    policy_http.add_argument("--record-usage", action="store_true")
    policy_http.add_argument("--prices", type=Path, metavar="RATE_CARD_JSON")
    policy_http.add_argument("--fixture-root", type=Path)
    policy_http.add_argument("--timeout-ms", type=_nonnegative, default=DEFAULT_TIMEOUT_MS)
    policy_replay = benchmark_commands.add_parser(
        "browser-replay-policy", help="verify a portable browser policy archive"
    )
    policy_replay.add_argument("archive", type=Path)
    policy_replay.add_argument("--rerun", action="store_true")
    policy_usage = benchmark_commands.add_parser(
        "browser-policy-usage", help="score archived browser decisions with reported token usage"
    )
    policy_usage.add_argument("archive", type=Path)
    policy_usage.add_argument("--prices", type=Path, metavar="RATE_CARD_JSON")
    policy_compare_usage = benchmark_commands.add_parser(
        "browser-policy-compare-usage", help="compare model outcomes and usage on matched resets"
    )
    policy_check_usage = benchmark_commands.add_parser(
        "browser-policy-verify-usage-comparison", help="recompute a saved policy usage comparison"
    )
    for command in (policy_compare_usage, policy_check_usage):
        command.add_argument("baseline", type=Path)
        command.add_argument("candidate", type=Path)
    policy_compare_usage.add_argument("--baseline-prices", type=Path, metavar="RATE_CARD_JSON")
    policy_compare_usage.add_argument("--candidate-prices", type=Path, metavar="RATE_CARD_JSON")
    policy_check_usage.add_argument("report", type=Path)
    browsergym = benchmark_commands.add_parser(
        "browsergym", help="run typed actions against sealed local BrowserGym registrations"
    )
    for name in ("dataset", "plan", "suite", "output"):
        browsergym.add_argument(name, type=Path)
    browsergym.add_argument("--fixture-root", type=Path)
    browsergym_replay = benchmark_commands.add_parser(
        "browsergym-replay", help="verify and optionally rerun a portable BrowserGym trace"
    )
    browsergym_replay.add_argument("archive", type=Path)
    browsergym_replay.add_argument("--rerun", action="store_true")
    _add_browsergym_store_commands(benchmark_commands)
    _add_browsergym_protocol_commands(benchmark_commands)
    _add_browsergym_model_commands(benchmark_commands)
    for name, help_text in (
        ("browsergym-export-steps", "export verified BrowserGym resets and transitions"),
        ("browsergym-verify-steps", "recompute a saved BrowserGym step table byte for byte"),
    ):
        steps = benchmark_commands.add_parser(name, help=help_text)
        steps.add_argument("archive", type=Path)
        steps.add_argument("table", type=Path)
        steps.add_argument("--case", dest="case_id")
    browsergym_review_args = benchmark_commands.add_parser(
        "browsergym-review", help="inspect verified BrowserGym observations and label templates"
    )
    browsergym_review_args.add_argument("source", type=Path)
    browsergym_review_args.add_argument("--case", dest="case_id")
    browsergym_review_args.add_argument("--step", type=_nonnegative)
    browsergym_review_args.add_argument("--png", type=Path)
    browsergym_review_ui = benchmark_commands.add_parser(
        "browsergym-review-ui", help="write a standalone BrowserGym feedback authoring page"
    )
    browsergym_review_ui.add_argument("source", type=Path)
    browsergym_review_ui.add_argument("output", type=Path)
    browsergym_review_ui.add_argument("--case", dest="case_id")
    browsergym_review_ui.add_argument("--step", type=_nonnegative)
    browsergym_review_ui.add_argument(
        "--max-bytes", type=_nonnegative, default=DEFAULT_BROWSERGYM_REVIEW_UI_BYTES
    )
    browsergym_feedback_args = benchmark_commands.add_parser(
        "browsergym-feedback", help="run manually reviewed alternatives in sealed BrowserGym cases"
    )
    browsergym_feedback_args.add_argument("source", type=Path)
    browsergym_feedback_args.add_argument("labels", type=Path)
    browsergym_feedback_args.add_argument("output", type=Path)
    browsergym_feedback_replay = benchmark_commands.add_parser(
        "browsergym-feedback-replay", help="verify or rerun a trace-bound BrowserGym correction"
    )
    browsergym_feedback_replay.add_argument("source", type=Path)
    browsergym_feedback_replay.add_argument("archive", type=Path)
    browsergym_feedback_replay.add_argument("--rerun", action="store_true")
    feedback_fit = benchmark_commands.add_parser(
        "browsergym-feedback-fit", help="derive supported typed policy rules from verified feedback"
    )
    feedback_fit.add_argument("spec", type=Path)
    feedback_fit.add_argument("output", type=Path)
    feedback_eval = benchmark_commands.add_parser(
        "browsergym-feedback-eval",
        help="run baseline and learned policies on matched held-out seeds",
    )
    for name in ("fit", "dataset", "plan", "suite", "output"):
        feedback_eval.add_argument(name, type=Path)
    feedback_eval.add_argument("--fixture-root", type=Path)
    feedback_verify = benchmark_commands.add_parser(
        "browsergym-feedback-verify", help="verify or rerun a held-out feedback evaluation"
    )
    feedback_verify.add_argument("fit", type=Path)
    feedback_verify.add_argument("archive", type=Path)
    feedback_verify.add_argument("--rerun", action="store_true")
    for feedback_command in (feedback_fit, feedback_eval, feedback_verify):
        feedback_command.add_argument(
            "--training",
            action="append",
            nargs=2,
            required=True,
            type=Path,
            metavar=("SOURCE", "CORRECTION"),
            help="source archive and verified correction pair",
        )
    browsergym_compare = benchmark_commands.add_parser(
        "browsergym-compare", help="compare verified BrowserGym traces on matched resets"
    )
    browsergym_verify_comparison = benchmark_commands.add_parser(
        "browsergym-verify-comparison", help="recompute a saved BrowserGym comparison"
    )
    browsergym_assess = benchmark_commands.add_parser(
        "browsergym-assess-quality",
        help="assess paired BrowserGym outcomes and action requirements",
    )
    browsergym_verify_quality = benchmark_commands.add_parser(
        "browsergym-verify-quality", help="recompute a saved BrowserGym quality assessment"
    )
    browsergym_audit_repeats = benchmark_commands.add_parser(
        "browsergym-audit-repeats",
        help="audit BrowserGym resets trajectories and grades across runs",
    )
    browsergym_verify_repeat_audit = benchmark_commands.add_parser(
        "browsergym-verify-repeat-audit", help="recompute a saved BrowserGym repeatability audit"
    )
    browsergym_verify_repeat_audit.add_argument("report", type=Path)
    for repeat in (browsergym_audit_repeats, browsergym_verify_repeat_audit):
        repeat.add_argument("traces", type=Path, nargs="+")
        repeat.add_argument(
            "--suite", type=Path, help="original suite for partial archive coverage"
        )
    browsergym_audit_repeats.add_argument("--details", action="store_true")
    for quality in (browsergym_assess, browsergym_verify_quality):
        quality.add_argument("criteria", type=Path)
        quality.add_argument(
            "--suite", type=Path, help="original suite for counting unfinished planned cases"
        )
    browsergym_diagnose = benchmark_commands.add_parser(
        "browsergym-diagnose", help="find the first behavioral difference between verified cases"
    )
    browsergym_verify_diagnostics = benchmark_commands.add_parser(
        "browsergym-verify-diagnostics", help="recompute a saved BrowserGym diagnostic report"
    )
    browsergym_diagnostics_html = benchmark_commands.add_parser(
        "browsergym-diagnostics-html",
        help="write an offline review of paired BrowserGym screenshots",
    )
    for comparison in (
        browsergym_compare,
        browsergym_verify_comparison,
        browsergym_assess,
        browsergym_verify_quality,
        browsergym_diagnose,
        browsergym_verify_diagnostics,
        browsergym_diagnostics_html,
    ):
        comparison.add_argument("baseline", type=Path)
        comparison.add_argument("candidate", type=Path)
    browsergym_compare.add_argument("--confidence", type=float, default=0.95)
    browsergym_compare.add_argument("--details", action="store_true")
    browsergym_verify_comparison.add_argument("report", type=Path)
    browsergym_assess.add_argument(
        "--details", action="store_true", help="include exact exclusions and outcome regressions"
    )
    browsergym_assess.add_argument(
        "--enforce", action="store_true", help="exit with status 1 if the requirements are missed"
    )
    browsergym_verify_quality.add_argument("report", type=Path)
    browsergym_diagnose.add_argument("--case", dest="case_id")
    browsergym_verify_diagnostics.add_argument("report", type=Path)
    browsergym_diagnostics_html.add_argument("output", type=Path)
    browsergym_diagnostics_html.add_argument("--case", dest="case_id")
    browsergym_diagnostics_html.add_argument(
        "--max-bytes", type=_nonnegative, default=DEFAULT_BROWSERGYM_DIAGNOSTICS_HTML_BYTES
    )
    study = benchmark_commands.add_parser("study", help="run a local browser study")
    study_commands = study.add_subparsers(dest="study_command", required=True)
    study_init = study_commands.add_parser("init", help="snapshot the study manifest and fixtures")
    study_init.add_argument("manifest", type=Path)
    study_init.add_argument("directory", type=Path)
    matrix_init = study_commands.add_parser(
        "init-matrix", help="expand a parameter grid into a matched browser study"
    )
    matrix_init.add_argument("manifest", type=Path)
    matrix_init.add_argument("directory", type=Path)
    study_prepare = study_commands.add_parser(
        "prepare", help="prepare planned variant and seed runs"
    )
    study_prepare.add_argument("directory", type=Path)
    study_prepare.add_argument("--limit", type=_nonnegative)
    study_run = study_commands.add_parser("run", help="resume prepared browser runs")
    study_run.add_argument("directory", type=Path)
    study_run.add_argument("--limit", type=_nonnegative, help="total case claims across the study")
    study_run.add_argument("--lease-seconds", type=_nonnegative, default=DEFAULT_LEASE_SECONDS)
    study_run.add_argument("--workers", type=int, choices=range(1, 9), default=1)
    study_run.add_argument(
        "--worker-timeout",
        type=int,
        metavar="SECONDS",
        help="supervise each Chromium worker on POSIX",
    )
    for command in (study_prepare, study_run):
        command.add_argument("--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT")
    layout = study_commands.add_parser("partitions", help="show independent worker partitions")
    layout.add_argument("directory", type=Path)
    layout.add_argument("--count", type=_nonnegative, required=True)
    study_report = study_commands.add_parser(
        "report", help="compare matched runs and report coverage"
    )
    study_report.add_argument("directory", type=Path)
    study_report.add_argument("--details", action="store_true")
    study_export = study_commands.add_parser("export", help="export a verified member trace")
    study_export.add_argument("directory", type=Path)
    study_export.add_argument("variant")
    study_export.add_argument("seed", type=_nonnegative)
    study_export.add_argument("--allow-partial", action="store_true")
    study_archive = study_commands.add_parser(
        "archive", help="write a portable snapshot of study fixtures, traces, and gates"
    )
    study_archive.add_argument("directory", type=Path)
    study_archive.add_argument("output", type=Path)
    study_archive.add_argument("--allow-partial", action="store_true")
    study_archive_report = study_commands.add_parser(
        "archive-report", help="verify a portable archive and reproduce its study report"
    )
    study_archive_report.add_argument("archive", type=Path)
    study_archive_report.add_argument("--details", action="store_true")
    merge_archives = study_commands.add_parser(
        "merge-archives", help="combine verified archives of the same local study"
    )
    merge_archives.add_argument("output", type=Path)
    merge_archives.add_argument("sources", type=Path, nargs="+")
    merge_archives.add_argument("--allow-partial", action="store_true")
    analysis = study_commands.add_parser("analyze", help="measure effects across matched runs")
    verify = study_commands.add_parser("verify-analysis", help="recompute a saved study analysis")
    variants = study_commands.add_parser(
        "compare-variants", help="compare variants on a common matched cohort"
    )
    verify_variants = study_commands.add_parser(
        "verify-variants", help="verify a saved variant comparison"
    )
    cases = study_commands.add_parser("case-report", help="export verified study case results")
    verify_cases = study_commands.add_parser(
        "verify-case-report", help="verify a saved study case report"
    )
    for command in (analysis, verify, variants, verify_variants, cases, verify_cases):
        command.add_argument("source", type=Path, help="study directory or portable archive")
        command.add_argument("--archive", action="store_true", help="read a portable archive")
    analysis.add_argument("candidate")
    analysis.add_argument("--baseline")
    analysis.add_argument("--confidence", type=float, default=0.95)
    analysis.add_argument("--details", action="store_true")
    verify.add_argument("report", type=Path)
    variants.add_argument(
        "candidates", nargs="*", help="variants to compare (default: all non-baseline variants)"
    )
    variants.add_argument("--baseline")
    variants.add_argument("--confidence", type=float, default=0.95)
    variants.add_argument("--details", action="store_true")
    verify_variants.add_argument("report", type=Path)
    cases.add_argument("--variant")
    cases.add_argument("--seed", type=_nonnegative)
    verify_cases.add_argument("report", type=Path)
    miniwob = benchmark_commands.add_parser(
        "miniwob", help="run pinned official local MiniWoB tasks"
    )
    miniwob.add_argument("suite", type=Path)
    miniwob.add_argument("--assets", type=Path, required=True, help="local MiniWoB HTML root")
    miniwob_replay = benchmark_commands.add_parser(
        "miniwob-replay", help="verify a recorded MiniWoB run"
    )
    miniwob_replay.add_argument("suite", type=Path)
    miniwob_replay.add_argument("trace", type=Path)
    miniwob_replay.add_argument(
        "--case", dest="case_id", help="inspect one episode and restrict a live replay to its case"
    )
    miniwob_replay.add_argument(
        "--allow-partial",
        action="store_true",
        help="verify a recorded subset of the supplied suite",
    )
    miniwob_replay.add_argument(
        "--assets", type=Path, help="local MiniWoB HTML root for live replay"
    )
    miniwob_replay.add_argument(
        "--rerun", action="store_true", help="repeat the recorded cases in Chromium"
    )
    miniwob_explain_decision = benchmark_commands.add_parser(
        "miniwob-explain-decision", help="show how a recorded MiniWoB policy selected an action"
    )
    miniwob_verify_decision = benchmark_commands.add_parser(
        "miniwob-verify-decision", help="recompute a saved MiniWoB action explanation"
    )
    for decision in (miniwob_explain_decision, miniwob_verify_decision):
        decision.add_argument("suite", type=Path)
        decision.add_argument("trace", type=Path)
    miniwob_explain_decision.add_argument("case_id")
    miniwob_explain_decision.add_argument("step", type=_nonnegative, help="zero-based action index")
    miniwob_explain_decision.add_argument("--allow-partial", action="store_true")
    miniwob_verify_decision.add_argument("report", type=Path)
    miniwob_audit = benchmark_commands.add_parser(
        "miniwob-audit", help="verify pinned task registrations and local fixture files"
    )
    miniwob_audit.add_argument("--assets", type=Path, help="validate a local MiniWoB HTML root")
    miniwob_audit_repeats = benchmark_commands.add_parser(
        "miniwob-audit-repeats",
        help="audit reset and outcome variation across official MiniWoB runs",
    )
    miniwob_verify_repeat_audit = benchmark_commands.add_parser(
        "miniwob-verify-repeat-audit", help="recompute a saved MiniWoB repeatability audit"
    )
    for repeat in (miniwob_audit_repeats, miniwob_verify_repeat_audit):
        repeat.add_argument("suite", type=Path)
    miniwob_verify_repeat_audit.add_argument("report", type=Path)
    for repeat in (miniwob_audit_repeats, miniwob_verify_repeat_audit):
        repeat.add_argument("traces", type=Path, nargs="+")
    miniwob_audit_repeats.add_argument("--details", action="store_true")
    miniwob_audit_repeats.add_argument("--allow-partial", action="store_true")
    miniwob_compile_cohort = benchmark_commands.add_parser(
        "miniwob-compile-cohort", help="expand a case template across selected official seeds"
    )
    miniwob_verify_cohort = benchmark_commands.add_parser(
        "miniwob-verify-cohort", help="verify an expanded suite against its template and seeds"
    )
    for cohort in (miniwob_compile_cohort, miniwob_verify_cohort):
        cohort.add_argument("template", type=Path)
        cohort.add_argument(
            "--seed", type=_nonnegative, dest="seeds", action="append", required=True
        )
        cohort.add_argument("--name", help="suite name override")
    miniwob_verify_cohort.add_argument("cohort", type=Path)
    miniwob_audit_cohorts = benchmark_commands.add_parser(
        "miniwob-audit-cohorts", help="check whether planned MiniWoB cohorts reuse tasks and seeds"
    )
    miniwob_verify_cohort_audit = benchmark_commands.add_parser(
        "miniwob-verify-cohort-audit", help="recompute a saved MiniWoB cohort overlap audit"
    )
    for audit in (miniwob_audit_cohorts, miniwob_verify_cohort_audit):
        audit.add_argument("development", type=Path)
        audit.add_argument("evaluation", type=Path)
    miniwob_audit_cohorts.add_argument("--details", action="store_true")
    miniwob_audit_cohorts.add_argument(
        "--require-disjoint-task-seeds",
        action="store_true",
        help="exit with status 1 when a task and seed combination occurs in both suites",
    )
    miniwob_verify_cohort_audit.add_argument("report", type=Path)
    miniwob_compare = benchmark_commands.add_parser(
        "miniwob-compare", help="compare verified MiniWoB runs on matched resets"
    )
    miniwob_compare_verify = benchmark_commands.add_parser(
        "miniwob-compare-verify", help="recompute a saved MiniWoB comparison"
    )
    miniwob_diagnose = benchmark_commands.add_parser(
        "miniwob-diagnose",
        help="find the first changed observation or action in verified MiniWoB runs",
    )
    miniwob_verify_diagnostics = benchmark_commands.add_parser(
        "miniwob-verify-diagnostics", help="recompute a saved MiniWoB diagnostic report"
    )
    miniwob_diagnostics_html = benchmark_commands.add_parser(
        "miniwob-diagnostics-html", help="write an offline review of MiniWoB trajectory changes"
    )
    miniwob_assess = benchmark_commands.add_parser(
        "miniwob-assess-quality",
        help="assess matched official outcomes against explicit requirements",
    )
    miniwob_verify_quality = benchmark_commands.add_parser(
        "miniwob-verify-quality", help="recompute a saved MiniWoB quality assessment"
    )
    for quality in (miniwob_assess, miniwob_verify_quality):
        quality.add_argument("criteria", type=Path)
    for comparison in (
        miniwob_compare,
        miniwob_compare_verify,
        miniwob_diagnose,
        miniwob_verify_diagnostics,
        miniwob_diagnostics_html,
        miniwob_assess,
        miniwob_verify_quality,
    ):
        comparison.add_argument("baseline_suite", type=Path)
        comparison.add_argument("baseline_trace", type=Path)
        comparison.add_argument("candidate_suite", type=Path)
        comparison.add_argument("candidate_trace", type=Path)
    miniwob_compare.add_argument("--confidence", type=float, default=0.95)
    miniwob_compare.add_argument("--details", action="store_true")
    miniwob_compare.add_argument(
        "--allow-partial",
        action="store_true",
        help="report recorded results and pending planned cases",
    )
    miniwob_compare_verify.add_argument("report", type=Path)
    for diagnostic in (miniwob_diagnose, miniwob_diagnostics_html):
        diagnostic.add_argument("--case", dest="case_id", help="case ID in either source suite")
        diagnostic.add_argument("--task", help="official task family")
        diagnostic.add_argument(
            "--allow-partial",
            action="store_true",
            help="count cases pending in one or both planned suites",
        )
    miniwob_diagnose.add_argument(
        "--frames",
        action="store_true",
        help="include first-difference observations for the selected case",
    )
    miniwob_verify_diagnostics.add_argument("report", type=Path)
    miniwob_diagnostics_html.add_argument("output", type=Path)
    miniwob_diagnostics_html.add_argument(
        "--max-bytes", type=_nonnegative, default=DEFAULT_MINIWOB_DIAGNOSTICS_HTML_BYTES
    )
    miniwob_assess.add_argument(
        "--allow-partial", action="store_true", help="count pending planned cases as exclusions"
    )
    miniwob_assess.add_argument(
        "--details", action="store_true", help="include exact exclusions and outcome regressions"
    )
    miniwob_assess.add_argument(
        "--enforce", action="store_true", help="exit with status 1 if the requirements are missed"
    )
    miniwob_verify_quality.add_argument("report", type=Path)
    miniwob_init = benchmark_commands.add_parser(
        "miniwob-init", help="snapshot a MiniWoB suite and official fixtures in SQLite"
    )
    miniwob_init.add_argument("suite", type=Path)
    miniwob_init.add_argument("store", type=Path)
    miniwob_init.add_argument("--assets", type=Path, required=True, help="local MiniWoB HTML root")
    miniwob_pack = benchmark_commands.add_parser(
        "miniwob-pack", help="write the sealed MiniWoB workload with its official fixture bytes"
    )
    miniwob_pack.add_argument("store", type=Path)
    miniwob_pack.add_argument("output", type=Path)
    miniwob_pack.add_argument(
        "--shard", type=_shard, default=(0, 1), help="pack only the selected zero-based shard"
    )
    miniwob_unpack = benchmark_commands.add_parser(
        "miniwob-unpack", help="initialize a MiniWoB store from a verified portable workload"
    )
    miniwob_unpack.add_argument("workload", type=Path)
    miniwob_unpack.add_argument("store", type=Path)
    miniwob_work = benchmark_commands.add_parser(
        "miniwob-work", help="run pending cases from a sealed MiniWoB store"
    )
    miniwob_work.add_argument("store", type=Path)
    miniwob_work.add_argument("--limit", type=_nonnegative, help="maximum number of case claims")
    miniwob_work.add_argument(
        "--lease-seconds", type=_nonnegative, default=DEFAULT_MINIWOB_LEASE_SECONDS
    )
    miniwob_work.add_argument(
        "--worker-timeout", type=int, metavar="SECONDS", help="supervise Chromium on POSIX"
    )
    miniwob_work.add_argument(
        "--run-timeout",
        type=int,
        metavar="SECONDS",
        help="share one elapsed budget across all cases",
    )
    miniwob_work.add_argument("--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT")
    miniwob_work.add_argument("--dry-run", action="store_true", help="preview eligible cases")
    miniwob_work.add_argument(
        "--retry-order", choices=MINIWOB_RETRY_ORDERS, default="suite", help="order eligible cases"
    )
    miniwob_work.add_argument(
        "--max-attempts",
        type=int,
        metavar="COUNT",
        help="defer cases after this many worker failures",
    )
    miniwob_status = benchmark_commands.add_parser(
        "miniwob-status", help="inspect a MiniWoB store's progress"
    )
    miniwob_status.add_argument("store", type=Path)
    miniwob_jobs = benchmark_commands.add_parser(
        "miniwob-jobs", help="inspect planned MiniWoB jobs, leases, and outcomes"
    )
    miniwob_jobs.add_argument("store", type=Path)
    miniwob_jobs.add_argument("--state", choices=_JOB_STATES, help="include jobs in this state")
    miniwob_cancel = benchmark_commands.add_parser(
        "miniwob-cancel", help="cancel an unfinished MiniWoB job and revoke its claim"
    )
    miniwob_requeue = benchmark_commands.add_parser(
        "miniwob-requeue", help="return a cancelled MiniWoB job to its sealed queue"
    )
    for control in (miniwob_cancel, miniwob_requeue):
        control.add_argument("store", type=Path)
        control.add_argument("job_id")
    miniwob_execution = benchmark_commands.add_parser(
        "miniwob-execution-report", help="summarize verified local MiniWoB attempt durations"
    )
    miniwob_execution.add_argument("store", type=Path)
    miniwob_execution.add_argument("--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT")
    miniwob_execution.add_argument(
        "--details", action="store_true", help="include each measured attempt"
    )
    miniwob_execution.add_argument(
        "--cases", action="store_true", help="include outcomes and timing for each planned case"
    )
    miniwob_verify_execution = benchmark_commands.add_parser(
        "miniwob-verify-execution-report", help="recompute a saved MiniWoB execution report"
    )
    miniwob_verify_execution.add_argument("store", type=Path)
    miniwob_verify_execution.add_argument("report", type=Path)
    miniwob_compare_execution = benchmark_commands.add_parser(
        "miniwob-compare-execution", help="compare timed MiniWoB episodes on the same workload"
    )
    miniwob_verify_execution_pair = benchmark_commands.add_parser(
        "miniwob-verify-execution-comparison",
        help="recompute saved paired MiniWoB execution timings",
    )
    for command in (miniwob_compare_execution, miniwob_verify_execution_pair):
        command.add_argument("baseline", type=Path)
        command.add_argument("candidate", type=Path)
    miniwob_compare_execution.add_argument(
        "--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT"
    )
    miniwob_compare_execution.add_argument(
        "--details", action="store_true", help="include eligibility and timings for every case"
    )
    miniwob_verify_execution_pair.add_argument("report", type=Path)
    miniwob_verify = benchmark_commands.add_parser(
        "miniwob-verify", help="verify stored MiniWoB fixtures and episodes"
    )
    miniwob_verify.add_argument("store", type=Path)
    miniwob_checkpoint = benchmark_commands.add_parser(
        "miniwob-checkpoint", help="copy a verified MiniWoB queue with its committed evidence"
    )
    miniwob_checkpoint.add_argument("store", type=Path)
    miniwob_checkpoint.add_argument("output", type=Path)
    miniwob_verify_checkpoint = benchmark_commands.add_parser(
        "miniwob-verify-checkpoint", help="verify a detached MiniWoB queue and its receipt"
    )
    miniwob_verify_checkpoint.add_argument("store", type=Path)
    miniwob_verify_checkpoint.add_argument("receipt", type=Path)
    miniwob_export = benchmark_commands.add_parser(
        "miniwob-export", help="export verified MiniWoB episodes"
    )
    miniwob_export.add_argument("store", type=Path)
    miniwob_export.add_argument("--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT")
    miniwob_export_mode = miniwob_export.add_mutually_exclusive_group()
    miniwob_export_mode.add_argument(
        "--suite", action="store_true", help="export the original suite manifest"
    )
    miniwob_export_mode.add_argument(
        "--allow-partial",
        action="store_true",
        help="include the completed cases of an unfinished suite",
    )
    miniwob_shard = benchmark_commands.add_parser(
        "miniwob-shard", help="export a positional subset of a MiniWoB suite"
    )
    miniwob_shard.add_argument("suite", type=Path)
    miniwob_shard.add_argument("shard", type=_shard, metavar="INDEX/COUNT")
    miniwob_merge = benchmark_commands.add_parser(
        "miniwob-merge", help="assemble compatible verified MiniWoB traces"
    )
    miniwob_merge.add_argument("suite", type=Path)
    miniwob_merge.add_argument("output", type=Path)
    miniwob_merge.add_argument("fragments", type=Path, nargs="+")
    miniwob_merge.add_argument(
        "--allow-partial", action="store_true", help="merge the available recorded cases"
    )
    miniwob_import = benchmark_commands.add_parser(
        "miniwob-import", help="retain verified episodes in an existing MiniWoB store"
    )
    miniwob_import.add_argument("store", type=Path)
    miniwob_import.add_argument("trace", type=Path)
    miniwob_cases = benchmark_commands.add_parser(
        "miniwob-cases", help="export planned cases and verified outcomes as JSON Lines"
    )
    miniwob_verify_cases = benchmark_commands.add_parser(
        "miniwob-verify-cases", help="recompute a saved MiniWoB case table"
    )
    miniwob_steps = benchmark_commands.add_parser(
        "miniwob-steps", help="export verified actions and observations as JSON Lines"
    )
    miniwob_verify_steps = benchmark_commands.add_parser(
        "miniwob-verify-steps", help="recompute a saved MiniWoB step table"
    )
    for table_command in (miniwob_cases, miniwob_verify_cases, miniwob_steps, miniwob_verify_steps):
        table_command.add_argument("suite", type=Path)
        table_command.add_argument("trace", type=Path)
        table_command.add_argument("table", type=Path)
        table_command.add_argument("--allow-partial", action="store_true")
    for step_command in (miniwob_steps, miniwob_verify_steps):
        step_command.add_argument("--case", dest="case_id", help="limit the table to this case")
        step_command.add_argument(
            "--decisions",
            action="store_true",
            help="include the verified policy selection for each action",
        )
    return parser


def _study(args):
    command = args.study_command
    if command in ("init", "init-matrix"):
        matrix = BrowserStudyMatrix.load(args.manifest) if command == "init-matrix" else None
        study = BrowserStudy.load(args.manifest) if matrix is None else matrix.study
        with BrowserStudyStore(args.directory, create=True) as store:
            created = store.initialize(study)
        result = {"created": created, "study_id": study.id, "runs": len(study.runs)}
        if matrix is not None:
            result["matrix"] = matrix.to_dict()
        return result
    if command == "archive":
        archive_id = write_browser_study_archive(
            args.directory, args.output, allow_partial=args.allow_partial
        )
        return {"archive_id": archive_id}
    if command == "archive-report":
        archive = BrowserStudyArchive.load(args.archive)
        return {"archive_id": archive.archive_id, "study": archive.report(details=args.details)}
    if command == "merge-archives":
        return {
            "archive_id": merge_browser_study_archives(
                args.sources, args.output, allow_partial=args.allow_partial
            )
        }
    if command in (
        "analyze",
        "verify-analysis",
        "compare-variants",
        "verify-variants",
        "case-report",
        "verify-case-report",
    ):
        return _study_analysis(args)
    with BrowserStudyStore(
        args.directory, readonly=command in ("export", "report", "partitions")
    ) as store:
        if command == "prepare":
            return store.prepare(limit=args.limit, shard=args.shard)
        if command == "run":
            return store.run(
                limit=args.limit,
                lease_seconds=args.lease_seconds,
                workers=args.workers,
                shard=args.shard,
                worker_timeout=args.worker_timeout,
            )
        if command == "partitions":
            return store.partition_report(args.count)
        if command == "report":
            return store.report(details=args.details)
        return store.export(args.variant, args.seed, allow_partial=args.allow_partial).to_dict()


def _study_analysis(args):
    handle = (
        nullcontext(BrowserStudyArchive.load(args.source))
        if args.archive
        else BrowserStudyStore(args.source, readonly=True)
    )
    with handle as source:
        if args.study_command == "case-report":
            return browser_study_cases(source, variant=args.variant, seed=args.seed)
        if args.study_command == "verify-case-report":
            return verify_browser_study_cases(source, load_browser_study_analysis(args.report))
        if args.study_command == "verify-analysis":
            return verify_browser_study_analysis(source, load_browser_study_analysis(args.report))
        if args.study_command == "verify-variants":
            return verify_browser_variants(source, load_browser_study_analysis(args.report))
        if args.study_command == "compare-variants":
            return compare_browser_variants(
                source,
                args.candidates or None,
                baseline=args.baseline,
                confidence=args.confidence,
                details=args.details,
            )
        return analyze_browser_study(
            source,
            args.candidate,
            baseline=args.baseline,
            confidence=args.confidence,
            details=args.details,
        )


def _publish_html(output, render):
    staged = None
    try:
        with NamedTemporaryFile(
            "w", dir=output.parent, encoding="utf-8", newline="", delete=False
        ) as stream:
            staged = Path(stream.name)
            receipt = render(stream)
        staged.replace(output)
        return receipt
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _browser_html(args):
    _require_visual_output(
        args.output, (args.dataset, args.plan, args.trace), label="Browser report"
    )
    dataset = BenchmarkDataset.load(args.dataset)
    plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
    trace = load_browser_trace(args.trace)
    return _publish_html(
        args.output,
        lambda stream: write_browser_report(
            dataset, plan, trace, stream, allow_partial=args.allow_partial
        ),
    )


def _require_visual_output(output, sources, *, label="Browser visual"):
    _require_distinct_output(output, sources, label=label)


def _visual_html(args):
    _require_visual_output(args.output, (args.baseline, args.candidate))
    baseline = BrowserVisualEvidence.load(args.baseline)
    candidate = BrowserVisualEvidence.load(args.candidate)
    return _publish_html(
        args.output,
        lambda stream: write_browser_visual_report(
            baseline,
            candidate,
            stream,
            case_ids=args.case_ids,
            only_changes=args.only_changes,
            max_bytes=args.max_bytes,
        ),
    )


def _add_http_policy_options(command):
    command.add_argument("--endpoint", required=True)
    command.add_argument("--model", required=True)
    command.add_argument("--api-key-env", metavar="NAME")
    command.add_argument(
        "--request-timeout-ms", type=_nonnegative, default=DEFAULT_HTTP_POLICY_TIMEOUT_MS
    )
    command.add_argument(
        "--max-response-bytes", type=_nonnegative, default=DEFAULT_HTTP_POLICY_RESPONSE_BYTES
    )
    command.add_argument(
        "--max-completion-tokens",
        type=_nonnegative,
        default=MAX_HTTP_POLICY_COMPLETION_TOKENS,
        help="maximum completion tokens to request for each decision",
    )


def _http_policy_provider(args):
    key = None
    if args.api_key_env is not None:
        key = os.environ.get(args.api_key_env)
        if not key:
            raise ValueError("Configured model bearer environment variable is unset or empty")
    return HTTPBrowserPolicyProvider(
        args.endpoint,
        args.model,
        api_key=key,
        timeout_ms=args.request_timeout_ms,
        max_response_bytes=args.max_response_bytes,
        max_completion_tokens=args.max_completion_tokens,
    )


def _browser_policy(args):
    plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
    root = args.fixture_root if args.fixture_root is not None else args.plan.parent
    inputs = (
        args.dataset,
        args.plan,
        args.spec,
        *(root / fixture.path for fixture in plan.fixtures),
    )
    if args.benchmark_command == "browser-policy":
        inputs = (*inputs, args.responses)
    elif args.prices is not None:
        inputs = (*inputs, args.prices)
    _require_visual_output(args.output, inputs, label="Browser policy")
    viewport = None
    prices = None
    record_usage = False
    if args.benchmark_command == "browser-policy":
        provider = RecordedBrowserPolicyProvider.load(args.responses)
    else:
        record_usage = args.record_usage
        if args.prices is not None:
            prices = BrowserPolicyPrices.load(args.prices)
        if args.visual_viewport is not None:
            width, separator, height = args.visual_viewport.partition("x")
            if not separator or not (
                width.isascii() and width.isdecimal() and height.isascii() and height.isdecimal()
            ):
                raise ValueError("Policy visual viewport must use WIDTHxHEIGHT")
            viewport = BrowserPolicyViewport(int(width), int(height))
        provider = _http_policy_provider(args)
    evidence = run_browser_policy(
        BenchmarkDataset.load(args.dataset),
        plan,
        BrowserPolicySpec.load(args.spec, plan=plan),
        provider,
        timeout_ms=args.timeout_ms,
        viewport=viewport,
        record_usage=record_usage,
        prices=prices,
    )
    evidence.save(args.output)
    return evidence.to_dict()


_BROWSERGYM_STORE_COMMANDS = {
    "browsergym-init": "seal a BrowserGym suite and its fixtures into a durable queue",
    "browsergym-study-init": "seal a matched BrowserGym policy study into a durable queue",
    "browsergym-work": "run available BrowserGym cases through local Chromium",
    "browsergym-status": "read BrowserGym queue progress and lease state",
    "browsergym-jobs": "list sealed BrowserGym job IDs and their current state",
    "browsergym-execution-report": "summarize measured BrowserGym attempts and timing coverage",
    "browsergym-partitions": "list the nonempty shards of the sealed BrowserGym schedule",
    "browsergym-pack": "write a portable package with the sealed workload and fixture bytes",
    "browsergym-cancel": "cancel an unfinished BrowserGym job by its sealed ID",
    "browsergym-requeue": "return a cancelled BrowserGym job to the queue",
    "browsergym-verify": "verify the sealed workload and recorded BrowserGym evidence",
    "browsergym-checkpoint": "copy a verified BrowserGym queue with its committed evidence",
    "browsergym-verify-checkpoint": "verify a detached BrowserGym queue and its receipt",
    "browsergym-export": "write the complete portable BrowserGym trace",
    "browsergym-import": "retain verified BrowserGym case evidence in an existing queue",
}
_PROTOCOL_STORE_COMMANDS = {
    "browsergym-protocol-init": "seal one protocol phase in a local workspace",
    "browsergym-protocol-init-workload": "open a local workspace from a portable phase workload",
    "browsergym-protocol-prepare": "prepare local queues for sealed protocol blocks",
    "browsergym-protocol-work": "run protocol blocks under one local claim budget",
    "browsergym-protocol-status": "read execution progress across a sealed protocol phase",
    "browsergym-protocol-pack": "write a portable phase workload with its original fixtures",
    "browsergym-protocol-checkpoint": "write a portable phase checkpoint with committed evidence",
    "browsergym-protocol-restore": "restore verified checkpoint cases into a local workspace",
    "browsergym-protocol-import": "import verified cases into an independently prepared block",
    "browsergym-protocol-export": "export a block as a portable BrowserGym archive",
}


def _add_browsergym_store_commands(commands):
    for name, help_text in _BROWSERGYM_STORE_COMMANDS.items():
        command = commands.add_parser(name, help=help_text)
        if name in ("browsergym-init", "browsergym-study-init"):
            for field in ("dataset", "plan", "suite" if name == "browsergym-init" else "study"):
                command.add_argument(field, type=Path)
            command.add_argument("--fixture-root", type=Path)
        command.add_argument("store", type=Path)
        if name == "browsergym-work":
            command.add_argument("--limit", type=_nonnegative)
            command.add_argument(
                "--dry-run",
                action="store_true",
                help="preview eligible jobs without reserving them",
            )
            command.add_argument(
                "--lease-seconds", type=int, default=DEFAULT_BROWSERGYM_LEASE_SECONDS
            )
            command.add_argument(
                "--worker-timeout", type=int, metavar="SECONDS", help="supervise Chromium on POSIX"
            )
            command.add_argument(
                "--run-timeout", type=int, metavar="SECONDS", help="bound the entire worker batch"
            )
            command.add_argument(
                "--workers", type=int, choices=range(1, MAX_BROWSERGYM_WORKERS + 1), default=1
            )
            command.add_argument("--retry-failed", action="store_true")
            command.add_argument("--max-attempts", type=int, default=DEFAULT_BROWSERGYM_ATTEMPTS)
            command.add_argument(
                "--retry-order",
                choices=BROWSERGYM_RETRY_ORDERS,
                default="suite",
                help="choose suite order or give work with fewer recorded failures priority",
            )
        if name in ("browsergym-work", "browsergym-export", "browsergym-execution-report"):
            command.add_argument("--shard", type=_shard, default=(0, 1), metavar="INDEX/COUNT")
        if name == "browsergym-execution-report":
            command.add_argument("--details", action="store_true", help="include timed attempts")
            command.add_argument("--cases", action="store_true", help="include every selected case")
        if name == "browsergym-partitions":
            command.add_argument("--count", type=int, required=True)
        if name in ("browsergym-pack", "browsergym-checkpoint"):
            command.add_argument("output", type=Path)
        if name == "browsergym-verify-checkpoint":
            command.add_argument("receipt", type=Path)
        if name in ("browsergym-cancel", "browsergym-requeue"):
            command.add_argument("job_id")
        if name == "browsergym-export":
            command.add_argument("output", type=Path)
            command.add_argument("--allow-partial", action="store_true")
        if name == "browsergym-import":
            command.add_argument("archive", type=Path)
    recovery = commands.add_parser(
        "browsergym-restore", help="rebuild a queue from its suite and a portable trace"
    )
    for field in ("suite", "archive", "store"):
        recovery.add_argument(field, type=Path)
    unpack = commands.add_parser(
        "browsergym-unpack", help="initialize a worker queue from a pre-run workload package"
    )
    unpack.add_argument("package", type=Path)
    unpack.add_argument("store", type=Path)
    merge = commands.add_parser("browsergym-merge", help="assemble compatible BrowserGym traces")
    merge.add_argument("suite", type=Path)
    merge.add_argument("output", type=Path)
    merge.add_argument("archives", type=Path, nargs="+")
    merge.add_argument("--allow-partial", action="store_true")
    report = commands.add_parser("browsergym-study-report", help="compare verified study policies")
    verify = commands.add_parser("browsergym-study-verify", help="recompute a saved study report")
    inference = commands.add_parser(
        "browsergym-study-infer", help="test paired policy effects on the common reset cohort"
    )
    verify_inference = commands.add_parser(
        "browsergym-study-verify-inference", help="recompute saved paired study inference"
    )
    for command in (report, verify, inference, verify_inference):
        command.add_argument("study", type=Path)
        command.add_argument("archive", type=Path)
    for command in (report, inference):
        command.add_argument("--confidence", type=float, default=0.95)
        command.add_argument("--details", action="store_true")
    report.add_argument("--allow-partial", action="store_true")
    for command in (verify, verify_inference):
        command.add_argument("report", type=Path)
    diagnose = commands.add_parser(
        "browsergym-study-diagnose", help="locate changed trajectories within one sealed study"
    )
    verify_diagnosis = commands.add_parser(
        "browsergym-study-verify-diagnostics", help="recompute a saved BrowserGym study diagnosis"
    )
    for command in (diagnose, verify_diagnosis):
        command.add_argument("study", type=Path)
        command.add_argument("archive", type=Path)
    diagnose.add_argument("candidate_arm")
    diagnose.add_argument("--baseline", dest="baseline_arm")
    diagnose.add_argument("--case", dest="case_id")
    diagnose.add_argument("--allow-partial", action="store_true")
    verify_diagnosis.add_argument("report", type=Path)
    for name, help_text in (
        ("browsergym-study-export-cases", "export verified study outcomes as JSON Lines"),
        ("browsergym-study-verify-cases", "recompute and check a study outcome table"),
    ):
        command = commands.add_parser(name, help=help_text)
        for field in ("study", "archive", "table"):
            command.add_argument(field, type=Path)
    for name, help_text in (
        ("browsergym-study-export-arm", "extract one arm as a portable BrowserGym trace"),
        ("browsergym-study-verify-arm", "compare an extracted arm with its original study archive"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("study", type=Path)
        command.add_argument("archive", type=Path)
        command.add_argument("arm")
        command.add_argument("arm_trace", type=Path)
        command.add_argument("--allow-partial", action="store_true")


def _add_browsergym_protocol_commands(commands):
    compile_study = commands.add_parser(
        "browsergym-protocol-compile", help="compile a sealed development or evaluation study"
    )
    compile_study.add_argument("protocol", type=Path)
    compile_study.add_argument("phase", choices=BROWSERGYM_PROTOCOL_PHASES)
    compile_study.add_argument("--block", type=_nonnegative)
    blocks = commands.add_parser(
        "browsergym-protocol-blocks", help="list the verified seed blocks for one protocol phase"
    )
    blocks.add_argument("protocol", type=Path)
    blocks.add_argument("phase", choices=BROWSERGYM_PROTOCOL_PHASES)
    audit = commands.add_parser(
        "browsergym-protocol-audit", help="check observed reset overlap across protocol phases"
    )
    verify = commands.add_parser(
        "browsergym-protocol-verify-audit", help="recompute a saved protocol reset audit"
    )
    for command in (audit, verify):
        for field in ("protocol", "development", "evaluation"):
            command.add_argument(field, type=Path)
        for phase in BROWSERGYM_PROTOCOL_PHASES:
            command.add_argument(f"--{phase}-block", type=Path, action="append", metavar="ARCHIVE")
    audit.add_argument("--details", action="store_true")
    verify.add_argument("report", type=Path)
    infer = commands.add_parser(
        "browsergym-protocol-infer", help="compare a complete phase across all its study blocks"
    )
    verify_inference = commands.add_parser(
        "browsergym-protocol-verify-inference", help="recompute a saved protocol inference report"
    )
    for command in (infer, verify_inference):
        command.add_argument("protocol", type=Path)
        if command is infer:
            command.add_argument("phase", choices=BROWSERGYM_PROTOCOL_PHASES)
        command.add_argument("archive", type=Path)
        command.add_argument("--block", type=Path, action="append", metavar="ARCHIVE")
        command.add_argument("--development-archive", type=Path, action="append", metavar="ARCHIVE")
    infer.add_argument("--novel-only", action="store_true")
    infer.add_argument(
        "--task-scope",
        choices=BROWSERGYM_PROTOCOL_TASK_SCOPES,
        default="all",
        help="select evaluation tasks by their predeclared development exposure",
    )
    infer.add_argument(
        "--cluster",
        choices=BROWSERGYM_PROTOCOL_CLUSTERS,
        default="seed",
        help="group by seed or connect seeds that share a semantic task reset",
    )
    infer.add_argument("--confidence", type=float, default=0.95)
    infer.add_argument("--details", action="store_true")
    verify_inference.add_argument("report", type=Path)
    verify_checkpoint = commands.add_parser(
        "browsergym-protocol-verify-checkpoint",
        help="verify all captured cases in a phase checkpoint",
    )
    verify_checkpoint.add_argument("checkpoint", type=Path)
    merge_checkpoints = commands.add_parser(
        "browsergym-protocol-merge-checkpoints", help="join verified phase checkpoints from workers"
    )
    merge_checkpoints.add_argument("output", type=Path)
    merge_checkpoints.add_argument("checkpoints", type=Path, nargs="+")
    for name, help_text in _PROTOCOL_STORE_COMMANDS.items():
        command = commands.add_parser(name, help=help_text)
        if name == "browsergym-protocol-init":
            command.add_argument("protocol", type=Path)
            command.add_argument("phase", choices=BROWSERGYM_PROTOCOL_PHASES)
            command.add_argument("dataset", type=Path)
            command.add_argument("plan", type=Path)
            command.add_argument("--fixture-root", type=Path)
        if name == "browsergym-protocol-init-workload":
            command.add_argument("workload", type=Path)
        if name == "browsergym-protocol-restore":
            command.add_argument("checkpoint", type=Path)
        command.add_argument("workspace", type=Path)
        if name in ("browsergym-protocol-pack", "browsergym-protocol-checkpoint"):
            command.add_argument("output", type=Path)
        if name in ("browsergym-protocol-import", "browsergym-protocol-export"):
            command.add_argument("block", type=_nonnegative)
            command.add_argument("archive", type=Path)
        if name == "browsergym-protocol-export":
            command.add_argument("--allow-partial", action="store_true")
        if name in ("browsergym-protocol-prepare", "browsergym-protocol-work"):
            command.add_argument("--limit", type=_nonnegative)
        if name == "browsergym-protocol-work":
            command.add_argument("--block", type=_nonnegative)
            command.add_argument(
                "--dry-run", action="store_true", help="preview the phase claim budget"
            )
            command.add_argument("--worker-timeout", type=int, metavar="SECONDS")
            command.add_argument(
                "--run-timeout",
                type=int,
                metavar="SECONDS",
                help="share one deadline across blocks",
            )
            command.add_argument("--retry-failed", action="store_true")
            command.add_argument("--max-attempts", type=int, default=DEFAULT_BROWSERGYM_ATTEMPTS)
            command.add_argument("--retry-order", choices=BROWSERGYM_RETRY_ORDERS, default="suite")


def _browsergym_protocol_store(args):
    command = args.benchmark_command
    if command == "browsergym-protocol-init":
        protocol = BrowserGymProtocol.load(args.protocol)
        dataset = BenchmarkDataset.load(args.dataset)
        plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
        with BrowserGymProtocolStore(args.workspace, create=True) as store:
            created = store.initialize(protocol, args.phase, dataset, plan)
            return {"created": created, **store.status()}
    if command == "browsergym-protocol-init-workload":
        workload = BrowserGymProtocolWorkload.load(args.workload)
        with BrowserGymProtocolStore(args.workspace, create=True) as store:
            created = store.initialize_from_workload(workload)
            return {"created": created, **store.status()}
    if command == "browsergym-protocol-restore":
        checkpoint = BrowserGymProtocolCheckpoint.load(args.checkpoint)
        with BrowserGymProtocolStore(args.workspace, create=True) as store:
            return store._restore_checkpoint(args.checkpoint, checkpoint)
    readonly = command in (
        "browsergym-protocol-status",
        "browsergym-protocol-pack",
        "browsergym-protocol-export",
        "browsergym-protocol-checkpoint",
    )
    readonly = readonly or (command == "browsergym-protocol-work" and args.dry_run)
    with BrowserGymProtocolStore(args.workspace, readonly=readonly) as store:
        if command == "browsergym-protocol-status":
            return store.status()
        if command == "browsergym-protocol-prepare":
            return store.prepare(limit=args.limit)
        if command == "browsergym-protocol-checkpoint":
            return store.checkpoint(args.output)
        if command == "browsergym-protocol-import":
            return store.import_trace(args.block, BrowserGymTrace.load(args.archive))
        if command in ("browsergym-protocol-pack", "browsergym-protocol-export"):
            inputs = tuple(
                path
                for database in store._database_paths()
                for path in _browsergym_database_paths(database)
            )
            if command == "browsergym-protocol-pack":
                _require_visual_output(args.output, inputs, label="BrowserGym protocol workload")
                workload = store.workload()
                workload.save(args.output)
                return {
                    "workspace_id": workload.id,
                    "phase": workload.phase,
                    "blocks": len(workload.studies),
                }
            _require_visual_output(args.archive, inputs, label="BrowserGym protocol block trace")
            trace = store.export(args.block, allow_partial=args.allow_partial)
            trace.save(args.archive)
            return {"block": args.block, "trace_id": trace.id, "cases": len(trace.suite.cases)}
        options = {
            "limit": args.limit,
            "retry_failed": args.retry_failed,
            "max_attempts": args.max_attempts,
            "retry_order": args.retry_order,
            "block": args.block,
        }
        if args.dry_run:
            return store.preview(**options)
        return store.run(
            worker_timeout=args.worker_timeout, run_timeout=args.run_timeout, **options
        )


def _browsergym_store(args):
    command = args.benchmark_command
    if command in ("browsergym-init", "browsergym-study-init"):
        plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
        root = args.fixture_root if args.fixture_root is not None else args.plan.parent
        source = args.suite if command == "browsergym-init" else args.study
        inputs = (
            args.dataset,
            args.plan,
            source,
            *(root / fixture.path for fixture in plan.fixtures),
        )
        for path in _browsergym_database_paths(args.store):
            _require_visual_output(path, inputs, label="BrowserGym store")
        dataset = BenchmarkDataset.load(args.dataset)
        study = None if command == "browsergym-init" else BrowserGymStudy.load(source)
        suite = BrowserGymSuite.load(source) if study is None else study.schedule()
        with BrowserGymRunStore(args.store, create=True) as store:
            created = store.initialize(dataset, plan, suite)
            status = {"created": created, **store.status()}
        if study is not None:
            status["study_id"] = study.id
        return status

    mutating = (command == "browsergym-work" and not args.dry_run) or command in (
        "browsergym-cancel",
        "browsergym-requeue",
        "browsergym-import",
    )
    with BrowserGymRunStore(args.store, readonly=not mutating) as store:
        if command == "browsergym-work":
            selection = {
                "limit": args.limit,
                "retry_failed": args.retry_failed,
                "max_attempts": args.max_attempts,
                "retry_order": args.retry_order,
                "shard": args.shard,
            }
            if args.dry_run:
                return store.preview(**selection)
            return store.run(
                lease_seconds=args.lease_seconds,
                worker_timeout=args.worker_timeout,
                run_timeout=args.run_timeout,
                workers=args.workers,
                **selection,
            )
        if command == "browsergym-status":
            return store.status()
        if command == "browsergym-jobs":
            return store.jobs()
        if command == "browsergym-execution-report":
            return store.execution_report(
                shard=args.shard, details=args.details, include_cases=args.cases
            )
        if command == "browsergym-partitions":
            return store.partitions(args.count)
        if command == "browsergym-pack":
            _require_visual_output(
                args.output,
                _browsergym_database_paths(args.store),
                label="BrowserGym workload package",
            )
            workload = store.workload()
            workload.save(args.output)
            return {
                "workload_id": workload.id,
                "suite_id": workload.suite.id,
                "cases": len(workload.suite.cases),
            }
        if command in ("browsergym-cancel", "browsergym-requeue"):
            control = store.cancel if command == "browsergym-cancel" else store.requeue
            return {"job_id": args.job_id, "changed": control(args.job_id)}
        if command == "browsergym-verify":
            return store.verify()
        if command == "browsergym-checkpoint":
            return store.checkpoint(args.output)
        if command == "browsergym-verify-checkpoint":
            return store.verify_checkpoint(_read_json(args.receipt, _CHECKPOINT_RECEIPT_BYTES))
        if command == "browsergym-import":
            return store.import_trace(BrowserGymTrace.load(args.archive))
        _require_visual_output(
            args.output, _browsergym_database_paths(args.store), label="BrowserGym trace"
        )
        trace = store.export(allow_partial=args.allow_partial, shard=args.shard)
    trace.save(args.output)
    return {"trace_id": trace.id, "cases": len(trace.suite.cases)}


def _add_browsergym_model_commands(commands):
    recorded = commands.add_parser(
        "browsergym-model", help="run native BrowserGym with recorded model choices"
    )
    http = commands.add_parser(
        "browsergym-model-http", help="select sealed BrowserGym actions through a chat endpoint"
    )
    for command in (recorded, http):
        for name in ("dataset", "plan", "suite", "output"):
            command.add_argument(name, type=Path)
        command.add_argument("--fixture-root", type=Path)
        command.add_argument("--max-calls", type=_nonnegative, default=128)
        command.add_argument("--max-case-calls", type=_nonnegative, default=16)
        command.add_argument("--visual", action="store_true")
        command.add_argument(
            "--checkpoint", type=Path, help="retain and resume verified model decisions in SQLite"
        )
    recorded.add_argument("--responses", type=Path, required=True)
    _add_http_policy_options(http)
    http.add_argument("--record-usage", action="store_true")
    http.add_argument("--prices", type=Path, metavar="RATE_CARD_JSON")
    http.add_argument(
        "--max-reported-tokens",
        type=_nonnegative,
        help="stop admitting model calls at this reported run token threshold",
    )
    http.add_argument(
        "--max-case-reported-tokens",
        type=_nonnegative,
        help="stop admitting model calls at this reported threshold within each case",
    )
    http.add_argument(
        "--max-estimated-cost",
        metavar="AMOUNT",
        help="stop admitting model calls at this estimated run cost under --prices",
    )
    http.add_argument(
        "--max-case-estimated-cost",
        metavar="AMOUNT",
        help="stop admitting model calls at this estimated case cost under --prices",
    )
    replay = commands.add_parser(
        "browsergym-model-replay", help="verify native model decisions and optionally rerun offline"
    )
    replay.add_argument("archive", type=Path)
    replay.add_argument("--rerun", action="store_true")
    export = commands.add_parser(
        "browsergym-model-export", help="write a verified native trace from a model archive"
    )
    export.add_argument("archive", type=Path)
    export.add_argument("output", type=Path)
    for name, help_text in (
        ("browsergym-model-export-calls", "export verified model decisions as JSON Lines"),
        ("browsergym-model-verify-calls", "recompute and check a model decision table"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("archive", type=Path)
        command.add_argument("table", type=Path)
        command.add_argument("--case", dest="case_id")
    compare = commands.add_parser(
        "browsergym-model-compare", help="pair model runs on verified resets and call budgets"
    )
    verify = commands.add_parser(
        "browsergym-model-verify-comparison", help="recompute model quality and usage tradeoffs"
    )
    diagnose = commands.add_parser(
        "browsergym-model-diagnose", help="find where paired BrowserGym model runs first diverge"
    )
    verify_diagnostics = commands.add_parser(
        "browsergym-model-verify-diagnostics", help="recompute saved model run diagnostics"
    )
    diagnostics_html = commands.add_parser(
        "browsergym-model-diagnostics-html", help="render a paired model review as offline HTML"
    )
    for paired in (compare, verify, diagnose, verify_diagnostics, diagnostics_html):
        paired.add_argument("baseline", type=Path)
        paired.add_argument("candidate", type=Path)
    compare.add_argument("--confidence", type=float, default=0.95)
    compare.add_argument("--baseline-prices", type=Path, metavar="RATE_CARD_JSON")
    compare.add_argument("--candidate-prices", type=Path, metavar="RATE_CARD_JSON")
    verify.add_argument("report", type=Path)
    diagnose.add_argument("--case", dest="case_id")
    verify_diagnostics.add_argument("report", type=Path)
    diagnostics_html.add_argument("output", type=Path)
    diagnostics_html.add_argument("--case", dest="case_id")
    diagnostics_html.add_argument(
        "--max-bytes", type=_nonnegative, default=DEFAULT_MODEL_DIAGNOSTICS_HTML_BYTES
    )


def _browsergym_model(args):
    plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
    root = args.fixture_root if args.fixture_root is not None else args.plan.parent
    inputs = (
        args.dataset,
        args.plan,
        args.suite,
        *(root / fixture.path for fixture in plan.fixtures),
    )
    recorded = args.benchmark_command == "browsergym-model"
    price_path = None if recorded else args.prices
    if recorded:
        inputs = (*inputs, args.responses)
    if price_path is not None:
        inputs = (*inputs, price_path)
    _require_visual_output(args.output, inputs, label="BrowserGym model")
    if args.checkpoint is not None:
        for path in _browsergym_database_paths(args.checkpoint):
            _require_visual_output(
                path, (*inputs, args.output), label="BrowserGym model checkpoint"
            )
    if recorded:
        provider = RecordedBrowserPolicyProvider.load(args.responses)
    else:
        provider = _http_policy_provider(args)
    token_budget = None
    if not recorded and (
        args.max_reported_tokens is not None or args.max_case_reported_tokens is not None
    ):
        token_budget = BrowserGymTokenBudget(
            args.max_reported_tokens, args.max_case_reported_tokens
        )
    prices = None if price_path is None else BrowserPolicyPrices.load(price_path)
    cost_budget = None
    if not recorded and (
        args.max_estimated_cost is not None or args.max_case_estimated_cost is not None
    ):
        if prices is None:
            raise ValueError("Estimated cost thresholds require --prices")
        cost_budget = BrowserGymCostBudget(
            prices, args.max_estimated_cost, args.max_case_estimated_cost
        )
    evidence = run_browsergym_model(
        BenchmarkDataset.load(args.dataset),
        plan,
        BrowserGymSuite.load(args.suite),
        provider,
        max_calls=args.max_calls,
        max_case_calls=args.max_case_calls,
        visual=args.visual,
        record_usage=not recorded and args.record_usage,
        prices=prices,
        checkpoint=args.checkpoint,
        token_budget=token_budget,
        cost_budget=cost_budget,
    )
    evidence.save(args.output)
    return evidence.summary()


def _browsergym_model_comparison(args):
    baseline = BrowserGymModelRun.load(args.baseline)
    candidate = BrowserGymModelRun.load(args.candidate)
    command = args.benchmark_command
    if command == "browsergym-model-diagnostics-html":
        _require_visual_output(
            args.output, (args.baseline, args.candidate), label="BrowserGym model review"
        )
        return _publish_html(
            args.output,
            lambda stream: write_browsergym_model_diagnostics_html(
                baseline, candidate, stream, case_id=args.case_id, max_bytes=args.max_bytes
            ),
        )
    if command == "browsergym-model-diagnose":
        return diagnose_browsergym_model_runs(baseline, candidate, case_id=args.case_id)
    if command == "browsergym-model-verify-diagnostics":
        return verify_browsergym_model_diagnostics(
            baseline, candidate, _read_json(args.report, _MAX_MODEL_COMPARISON_BYTES)
        )
    if command == "browsergym-model-verify-comparison":
        report = _read_json(args.report, _MAX_MODEL_COMPARISON_BYTES)
        return verify_browsergym_model_comparison(baseline, candidate, report)
    return compare_browsergym_model_runs(
        baseline,
        candidate,
        confidence=args.confidence,
        baseline_prices=(
            BrowserPolicyPrices.load(args.baseline_prices) if args.baseline_prices else None
        ),
        candidate_prices=(
            BrowserPolicyPrices.load(args.candidate_prices) if args.candidate_prices else None
        ),
    )


def _capture_visual(args):
    plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
    root = args.fixture_root if args.fixture_root is not None else args.plan.parent
    sources = [
        args.dataset,
        args.plan,
        args.spec,
        *(root / fixture.path for fixture in plan.fixtures),
    ]
    _require_visual_output(args.output, sources)
    evidence = capture_browser_visual(
        BenchmarkDataset.load(args.dataset),
        plan,
        BrowserVisualSpec.load(args.spec),
        timeout_ms=args.timeout_ms,
    )
    evidence.save(args.output)
    return evidence.to_dict()


def _export_visual_frame(args):
    _require_visual_output(args.output, [args.archive])
    evidence = BrowserVisualEvidence.load(args.archive)
    data = evidence.png(args.case_id, args.step)
    staged = None
    try:
        with NamedTemporaryFile("wb", dir=args.output.parent, delete=False) as stream:
            staged = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        staged.replace(args.output)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return {
        "evidence_id": evidence.id,
        "case_id": args.case_id,
        "step": args.step,
        "bytes": len(data),
    }


def _browsergym_feedback_fit_command(args):
    if len(args.training) > _MAX_TRAINING_RUNS:
        raise ValueError(f"BrowserGym fit allows at most {_MAX_TRAINING_RUNS} training pairs")
    paths = tuple(path for pair in args.training for path in pair)
    if args.benchmark_command == "browsergym-feedback-fit":
        _require_visual_output(args.output, (args.spec, *paths), label="BrowserGym fit")
    elif args.benchmark_command == "browsergym-feedback-eval":
        plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
        root = args.fixture_root if args.fixture_root is not None else args.plan.parent
        sources = (
            args.fit,
            args.dataset,
            args.plan,
            args.suite,
            *paths,
            *(root / fixture.path for fixture in plan.fixtures),
        )
        _require_visual_output(args.output, sources, label="BrowserGym held-out evaluation")
    training = tuple(
        BrowserGymFeedbackRun.load(correction, source=BrowserGymTrace.load(source))
        for source, correction in args.training
    )
    if args.benchmark_command == "browsergym-feedback-fit":
        fit = BrowserGymPolicyFit.fit(BrowserGymPolicyFitSpec.load(args.spec), training)
        fit.save(args.output)
        return fit.to_dict()
    fit = BrowserGymPolicyFit.load(args.fit, training=training)
    if args.benchmark_command == "browsergym-feedback-eval":
        result = evaluate_browsergym_policy_fit(
            fit, BenchmarkDataset.load(args.dataset), plan, BrowserGymSuite.load(args.suite)
        )
        result.save(args.output)
        return result.to_dict()
    result = BrowserGymPolicyEvaluation.load(args.archive, fit=fit)
    return replay_browsergym_policy_evaluation(result, rerun=args.rerun)


def _benchmark(args):
    command = args.benchmark_command
    if command == "study":
        return _study(args)
    if command == "browser-html":
        return _browser_html(args)
    if command == "browser-capture":
        return _capture_visual(args)
    if command == "browser-compare-visual":
        return compare_browser_visual(
            BrowserVisualEvidence.load(args.baseline), BrowserVisualEvidence.load(args.candidate)
        )
    if command == "browser-replay-visual":
        return replay_browser_visual(BrowserVisualEvidence.load(args.archive))
    if command == "browser-visual-frame":
        return _export_visual_frame(args)
    if command == "browser-visual-html":
        return _visual_html(args)
    if command in ("browser-policy", "browser-policy-http"):
        return _browser_policy(args)
    if command == "browser-replay-policy":
        return replay_browser_policy(BrowserPolicyEvidence.load(args.archive), rerun=args.rerun)
    if command == "browser-policy-usage":
        prices = None if args.prices is None else BrowserPolicyPrices.load(args.prices)
        return summarize_browser_policy_usage(
            BrowserPolicyEvidence.load(args.archive), prices=prices
        )
    if command in ("browser-policy-compare-usage", "browser-policy-verify-usage-comparison"):
        baseline = BrowserPolicyEvidence.load(args.baseline)
        candidate = BrowserPolicyEvidence.load(args.candidate)
        if command == "browser-policy-verify-usage-comparison":
            return verify_browser_policy_usage_comparison(
                baseline, candidate, load_browser_study_analysis(args.report)
            )
        previous = (
            None if args.baseline_prices is None else BrowserPolicyPrices.load(args.baseline_prices)
        )
        current = (
            None
            if args.candidate_prices is None
            else BrowserPolicyPrices.load(args.candidate_prices)
        )
        return compare_browser_policy_usage(
            baseline, candidate, baseline_prices=previous, candidate_prices=current
        )
    if command == "browsergym":
        plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
        root = args.fixture_root if args.fixture_root is not None else args.plan.parent
        inputs = (
            args.dataset,
            args.plan,
            args.suite,
            *(root / fixture.path for fixture in plan.fixtures),
        )
        _require_visual_output(args.output, inputs, label="BrowserGym")
        trace = run_browsergym_suite(
            BenchmarkDataset.load(args.dataset), plan, BrowserGymSuite.load(args.suite)
        )
        trace.save(args.output)
        return trace.to_dict()
    if command == "browsergym-replay":
        return replay_browsergym_trace(BrowserGymTrace.load(args.archive), rerun=args.rerun)
    if command in _BROWSERGYM_STORE_COMMANDS:
        return _browsergym_store(args)
    if command == "browsergym-restore":
        for path in _browsergym_database_paths(args.store):
            _require_visual_output(path, (args.suite, args.archive), label="BrowserGym store")
        suite = BrowserGymSuite.load(args.suite)
        trace = BrowserGymTrace.load(args.archive)
        with BrowserGymRunStore(args.store, create=True) as store:
            return store.initialize_from_trace(suite, trace)
    if command == "browsergym-unpack":
        for path in _browsergym_database_paths(args.store):
            _require_visual_output(path, (args.package,), label="BrowserGym store")
        workload = BrowserGymWorkload.load(args.package)
        with BrowserGymRunStore(args.store, create=True) as store:
            created = store.initialize_from_workload(workload)
            return {"created": created, **store.status()}
    if command == "browsergym-merge":
        _require_visual_output(
            args.output, (args.suite, *args.archives), label="BrowserGym merged trace"
        )
        suite = BrowserGymSuite.load(args.suite)
        merged = merge_browsergym_traces(
            suite,
            (BrowserGymTrace.load(path) for path in args.archives),
            allow_partial=args.allow_partial,
        )
        merged.save(args.output)
        return {"trace_id": merged.id, "cases": len(merged.suite.cases)}
    if command in ("browsergym-protocol-compile", "browsergym-protocol-blocks"):
        protocol = BrowserGymProtocol.load(args.protocol)
        if command == "browsergym-protocol-compile":
            return protocol.study(args.phase, block=args.block).to_dict()
        blocks = []
        for index, study in enumerate(protocol.studies(args.phase)):
            schedule = study.schedule()
            blocks.append(
                {
                    "block": index,
                    "study_id": study.id,
                    "suite_id": schedule.id,
                    "seeds": list(dict.fromkeys(case.seed for case in study.cohort.cases)),
                    "scheduled_cases": len(schedule.cases),
                }
            )
        report = {"protocol_id": protocol.id, "phase": args.phase, "blocks": blocks}
        if protocol.phase_tasks is not None:
            report["task_split"] = protocol.task_split()
        return report
    if command in _PROTOCOL_STORE_COMMANDS:
        return _browsergym_protocol_store(args)
    if command == "browsergym-protocol-verify-checkpoint":
        return BrowserGymProtocolCheckpoint.load(args.checkpoint).report()
    if command == "browsergym-protocol-merge-checkpoints":
        return merge_browsergym_protocol_checkpoints(args.checkpoints, args.output)
    if command in ("browsergym-protocol-audit", "browsergym-protocol-verify-audit"):
        protocol = BrowserGymProtocol.load(args.protocol)
        phase_paths = (
            (args.development, *(args.development_block or ())),
            (args.evaluation, *(args.evaluation_block or ())),
        )
        for phase, paths in zip(BROWSERGYM_PROTOCOL_PHASES, phase_paths, strict=True):
            count = len(protocol._seed_blocks(phase))
            if len(paths) != count:
                raise ValueError(f"BrowserGym protocol requires all {count} {phase} block archives")
        development, evaluation = phase_paths
        if command == "browsergym-protocol-verify-audit":
            return verify_browsergym_protocol_audit(
                protocol, development, evaluation, _read_json(args.report)
            )
        return audit_browsergym_protocol(protocol, development, evaluation, details=args.details)
    if command in ("browsergym-protocol-infer", "browsergym-protocol-verify-inference"):
        protocol = BrowserGymProtocol.load(args.protocol)
        source = (args.archive, *(args.block or ()))
        if command == "browsergym-protocol-verify-inference":
            return verify_browsergym_protocol_inference(
                protocol, source, _read_json(args.report), development=args.development_archive
            )
        return analyze_browsergym_protocol_phase(
            protocol,
            args.phase,
            source,
            development=args.development_archive,
            novel_only=args.novel_only,
            task_scope=args.task_scope,
            cluster=args.cluster,
            confidence=args.confidence,
            details=args.details,
        )
    if command in ("browsergym-study-diagnose", "browsergym-study-verify-diagnostics"):
        study = BrowserGymStudy.load(args.study)
        schedule = BrowserGymTrace.load(args.archive)
        if command == "browsergym-study-verify-diagnostics":
            return verify_browsergym_study_diagnostics(
                study, schedule, load_browser_study_analysis(args.report)
            )
        return diagnose_browsergym_study(
            study,
            schedule,
            args.candidate_arm,
            baseline_arm=args.baseline_arm,
            case_id=args.case_id,
            allow_partial=args.allow_partial,
        )
    if command in ("browsergym-study-export-arm", "browsergym-study-verify-arm"):
        study = BrowserGymStudy.load(args.study)
        schedule = BrowserGymTrace.load(args.archive)
        if command == "browsergym-study-verify-arm":
            return verify_browsergym_study_arm(
                study,
                schedule,
                args.arm,
                BrowserGymTrace.load(args.arm_trace),
                allow_partial=args.allow_partial,
            )
        _require_visual_output(
            args.arm_trace, (args.study, args.archive), label="BrowserGym study arm trace"
        )
        extracted = extract_browsergym_study_arm(
            study, schedule, args.arm, allow_partial=args.allow_partial
        )
        extracted.save(args.arm_trace)
        return _arm_receipt(study, schedule, args.arm, extracted)
    if command in ("browsergym-study-export-cases", "browsergym-study-verify-cases"):
        study = BrowserGymStudy.load(args.study)
        trace = BrowserGymTrace.load(args.archive)
        if command == "browsergym-study-export-cases":
            _require_visual_output(
                args.table, (args.study, args.archive), label="BrowserGym study case table"
            )
            return write_browsergym_study_cases(study, trace, args.table)
        return verify_browsergym_study_cases(study, trace, args.table)
    if command in (
        "browsergym-study-report",
        "browsergym-study-verify",
        "browsergym-study-infer",
        "browsergym-study-verify-inference",
    ):
        study = BrowserGymStudy.load(args.study)
        trace = BrowserGymTrace.load(args.archive)
        if command == "browsergym-study-verify":
            return verify_browsergym_study(study, trace, _read_json(args.report))
        if command == "browsergym-study-verify-inference":
            return verify_browsergym_study_inference(study, trace, _read_json(args.report))
        if command == "browsergym-study-infer":
            return analyze_browsergym_study(
                study, trace, confidence=args.confidence, details=args.details
            )
        return compare_browsergym_study(
            study,
            trace,
            confidence=args.confidence,
            details=args.details,
            allow_partial=args.allow_partial,
        )
    if command in ("browsergym-model", "browsergym-model-http"):
        return _browsergym_model(args)
    if command == "browsergym-model-replay":
        return replay_browsergym_model(BrowserGymModelRun.load(args.archive), rerun=args.rerun)
    if command == "browsergym-model-export":
        _require_visual_output(args.output, (args.archive,), label="BrowserGym model trace")
        trace = BrowserGymModelRun.load(args.archive).trace
        trace.save(args.output)
        return {"trace_id": trace.id, "cases": len(trace.suite.cases)}
    if command == "browsergym-model-export-calls":
        _require_visual_output(args.table, (args.archive,), label="BrowserGym model call table")
        return write_browsergym_model_calls(
            BrowserGymModelRun.load(args.archive), args.table, case_id=args.case_id
        )
    if command == "browsergym-model-verify-calls":
        return verify_browsergym_model_calls(
            BrowserGymModelRun.load(args.archive), args.table, case_id=args.case_id
        )
    if command in (
        "browsergym-model-compare",
        "browsergym-model-verify-comparison",
        "browsergym-model-diagnose",
        "browsergym-model-verify-diagnostics",
        "browsergym-model-diagnostics-html",
    ):
        return _browsergym_model_comparison(args)
    if command == "browsergym-review":
        source = BrowserGymTrace.load(args.source)
        if args.png is not None:
            if args.case_id is None or args.step is None:
                raise ValueError("BrowserGym review PNG requires both --case and --step")
            _require_visual_output(args.png, (args.source,), label="BrowserGym review PNG")
            save_browsergym_review_png(source, args.png, case_id=args.case_id, step=args.step)
        return browsergym_review(source, case_id=args.case_id, step=args.step)
    if command in ("browsergym-export-steps", "browsergym-verify-steps"):
        if command == "browsergym-export-steps":
            _require_visual_output(args.table, (args.archive,), label="BrowserGym step table")
            step_operation = write_browsergym_steps
        else:
            step_operation = verify_browsergym_steps
        return step_operation(BrowserGymTrace.load(args.archive), args.table, case_id=args.case_id)
    if command == "browsergym-review-ui":
        _require_visual_output(args.output, (args.source,), label="BrowserGym review page")
        source = BrowserGymTrace.load(args.source)
        return _publish_html(
            args.output,
            lambda stream: write_browsergym_review_ui(
                source, stream, case_id=args.case_id, step=args.step, max_bytes=args.max_bytes
            ),
        )
    if command == "browsergym-feedback":
        _require_visual_output(args.output, (args.source, args.labels), label="BrowserGym feedback")
        result = run_browsergym_feedback(
            BrowserGymTrace.load(args.source), BrowserGymFeedback.load(args.labels)
        )
        result.save(args.output)
        return result.to_dict()
    if command == "browsergym-feedback-replay":
        source = BrowserGymTrace.load(args.source)
        result = BrowserGymFeedbackRun.load(args.archive, source=source)
        return replay_browsergym_feedback(source, result, rerun=args.rerun)
    if command in (
        "browsergym-feedback-fit",
        "browsergym-feedback-eval",
        "browsergym-feedback-verify",
    ):
        return _browsergym_feedback_fit_command(args)
    if command in ("browsergym-compare", "browsergym-verify-comparison"):
        baseline = BrowserGymTrace.load(args.baseline)
        candidate = BrowserGymTrace.load(args.candidate)
        if command == "browsergym-verify-comparison":
            return verify_browsergym_comparison(
                baseline, candidate, load_browser_study_analysis(args.report)
            )
        return compare_browsergym_traces(
            baseline, candidate, confidence=args.confidence, details=args.details
        )
    if command in ("browsergym-audit-repeats", "browsergym-verify-repeat-audit"):
        traces = (BrowserGymTrace.load(path) for path in args.traces)
        planned = BrowserGymSuite.load(args.suite) if args.suite is not None else None
        if command == "browsergym-verify-repeat-audit":
            return verify_browsergym_repeat_audit(
                traces, _read_json(args.report, _RUN_BYTES), planned_suite=planned
            )
        return audit_browsergym_repeats(traces, planned_suite=planned, details=args.details)
    if command in ("browsergym-assess-quality", "browsergym-verify-quality"):
        criteria = BrowserGymQualityCriteria.load(args.criteria)
        baseline = BrowserGymTrace.load(args.baseline)
        candidate = BrowserGymTrace.load(args.candidate)
        planned = BrowserGymSuite.load(args.suite) if args.suite is not None else None
        if command == "browsergym-verify-quality":
            return verify_browsergym_quality(
                criteria,
                baseline,
                candidate,
                _read_json(args.report, _RUN_BYTES),
                planned_suite=planned,
            )
        return assess_browsergym_quality(
            criteria, baseline, candidate, planned_suite=planned, details=args.details
        )
    if command in (
        "browsergym-diagnose",
        "browsergym-verify-diagnostics",
        "browsergym-diagnostics-html",
    ):
        baseline = BrowserGymTrace.load(args.baseline)
        candidate = BrowserGymTrace.load(args.candidate)
        if command == "browsergym-verify-diagnostics":
            return verify_browsergym_diagnostics(
                baseline, candidate, load_browser_study_analysis(args.report)
            )
        if command == "browsergym-diagnostics-html":
            _require_visual_output(
                args.output, (args.baseline, args.candidate), label="BrowserGym review page"
            )
            return _publish_html(
                args.output,
                lambda stream: write_browsergym_diagnostics_html(
                    baseline, candidate, stream, case_id=args.case_id, max_bytes=args.max_bytes
                ),
            )
        return diagnose_browsergym_traces(baseline, candidate, case_id=args.case_id)
    if command == "miniwob":
        return run_miniwob(MiniWoBSuite.load(args.suite), args.assets)
    if command == "miniwob-audit":
        return audit_miniwob_registry(args.assets)
    if command in ("miniwob-audit-repeats", "miniwob-verify-repeat-audit"):
        suite = MiniWoBSuite.load(args.suite)
        traces = (load_miniwob_trace(path) for path in args.traces)
        if command == "miniwob-verify-repeat-audit":
            return verify_miniwob_repeat_audit(suite, traces, _read_json(args.report, _RUN_BYTES))
        return audit_miniwob_repeats(
            suite, traces, allow_partial=args.allow_partial, details=args.details
        )
    if command in ("miniwob-compile-cohort", "miniwob-verify-cohort"):
        template = MiniWoBSuite.load(args.template)
        if command == "miniwob-compile-cohort":
            return compile_miniwob_cohort(template, args.seeds, name=args.name).to_dict()
        return verify_miniwob_cohort(
            template, MiniWoBSuite.load(args.cohort), args.seeds, name=args.name
        )
    if command in ("miniwob-audit-cohorts", "miniwob-verify-cohort-audit"):
        development = MiniWoBSuite.load(args.development)
        evaluation = MiniWoBSuite.load(args.evaluation)
        if command == "miniwob-verify-cohort-audit":
            return verify_miniwob_cohort_audit(
                development, evaluation, _read_json(args.report, _RUN_BYTES)
            )
        return audit_miniwob_cohorts(development, evaluation, details=args.details)
    if command == "miniwob-replay":
        return replay_miniwob(
            MiniWoBSuite.load(args.suite),
            load_miniwob_trace(args.trace),
            assets=args.assets,
            rerun=args.rerun,
            case_id=args.case_id,
            allow_partial=args.allow_partial,
        )
    if command in ("miniwob-explain-decision", "miniwob-verify-decision"):
        suite = MiniWoBSuite.load(args.suite)
        trace = load_miniwob_trace(args.trace)
        if command == "miniwob-verify-decision":
            return verify_miniwob_decision(suite, trace, _read_json(args.report, _RUN_BYTES))
        return explain_miniwob_decision(
            suite, trace, args.case_id, args.step, allow_partial=args.allow_partial
        )
    if command in (
        "miniwob-compare",
        "miniwob-compare-verify",
        "miniwob-diagnose",
        "miniwob-verify-diagnostics",
        "miniwob-diagnostics-html",
        "miniwob-assess-quality",
        "miniwob-verify-quality",
    ):
        evidence = (
            MiniWoBSuite.load(args.baseline_suite),
            load_miniwob_trace(args.baseline_trace),
            MiniWoBSuite.load(args.candidate_suite),
            load_miniwob_trace(args.candidate_trace),
        )
        if command == "miniwob-compare-verify":
            return verify_miniwob_comparison(*evidence, load_browser_study_analysis(args.report))
        if command == "miniwob-verify-diagnostics":
            return verify_miniwob_diagnostics(*evidence, _read_json(args.report, _RUN_BYTES))
        if command == "miniwob-diagnostics-html":
            _require_visual_output(
                args.output,
                (
                    args.baseline_suite,
                    args.baseline_trace,
                    args.candidate_suite,
                    args.candidate_trace,
                ),
                label="MiniWoB diagnostic review",
            )
            return _publish_html(
                args.output,
                lambda stream: write_miniwob_diagnostics_html(
                    *evidence,
                    stream,
                    case_id=args.case_id,
                    task=args.task,
                    allow_partial=args.allow_partial,
                    max_bytes=args.max_bytes,
                ),
            )
        if command == "miniwob-diagnose":
            return diagnose_miniwob_runs(
                *evidence,
                case_id=args.case_id,
                task=args.task,
                allow_partial=args.allow_partial,
                include_frames=args.frames,
            )
        if command == "miniwob-verify-quality":
            criteria = MiniWoBQualityCriteria.load(args.criteria)
            return verify_miniwob_quality(criteria, *evidence, _read_json(args.report, _RUN_BYTES))
        if command == "miniwob-assess-quality":
            return assess_miniwob_quality(
                MiniWoBQualityCriteria.load(args.criteria),
                *evidence,
                allow_partial=args.allow_partial,
                details=args.details,
            )
        return compare_miniwob_runs(
            *evidence,
            confidence=args.confidence,
            details=args.details,
            allow_partial=args.allow_partial,
        )
    if command == "miniwob-init":
        suite = MiniWoBSuite.load(args.suite)
        with MiniWoBRunStore(args.store, create=True) as store:
            created = store.initialize(suite, args.assets)
            return {"created": created, **store.status()}
    if command == "miniwob-shard":
        return partition_miniwob_suite(MiniWoBSuite.load(args.suite), args.shard).to_dict()
    if command == "miniwob-merge":
        _require_visual_output(
            args.output, (args.suite, *args.fragments), label="MiniWoB merged trace"
        )
        suite = MiniWoBSuite.load(args.suite)
        merged = merge_miniwob_traces(
            suite,
            (load_miniwob_trace(path) for path in args.fragments),
            allow_partial=args.allow_partial,
        )
        data = (json_text(merged) + "\n").encode("ascii")
        _write_archive_bytes(args.output, data, _RUN_BYTES, "MiniWoB merged trace")
        receipt = {"run_id": merged["run_id"], "episodes": len(merged["episodes"])}
        if args.allow_partial:
            receipt.update(planned_suite_id=suite.id, planned_episodes=len(suite.cases))
        return receipt
    if command == "miniwob-import":
        trace = load_miniwob_trace(args.trace)
        with MiniWoBRunStore(args.store) as store:
            return store.import_trace(trace)
    if command == "miniwob-pack":
        _require_visual_output(
            args.output, _browsergym_database_paths(args.store), label="MiniWoB workload"
        )
        with MiniWoBRunStore(args.store, readonly=True) as store:
            workload = store.workload()
        selected = workload if args.shard == (0, 1) else workload.partition(args.shard)
        selected.save(args.output)
        receipt = {
            "workload_id": selected.id,
            "suite_id": selected.suite.id,
            "cases": len(selected.suite.cases),
            "fixtures": len(selected.fixtures),
        }
        if args.shard != (0, 1):
            receipt.update(shard=list(args.shard), source_workload_id=workload.id)
        return receipt
    if command == "miniwob-unpack":
        for path in _browsergym_database_paths(args.store):
            _require_visual_output(path, (args.workload,), label="MiniWoB store")
        workload = MiniWoBWorkload.load(args.workload)
        with MiniWoBRunStore(args.store, create=True) as store:
            created = store.initialize_from_workload(workload)
            return {"created": created, **store.status()}
    if command in ("miniwob-compare-execution", "miniwob-verify-execution-comparison"):
        with (
            MiniWoBRunStore(args.baseline, readonly=True) as baseline,
            MiniWoBRunStore(args.candidate, readonly=True) as candidate,
        ):
            if command == "miniwob-compare-execution":
                return compare_miniwob_execution(
                    baseline, candidate, shard=args.shard, details=args.details
                )
            return verify_miniwob_execution_comparison(
                baseline, candidate, _read_json(args.report, _RUN_BYTES)
            )
    if command in ("miniwob-cases", "miniwob-verify-cases"):
        suite = MiniWoBSuite.load(args.suite)
        trace = load_miniwob_trace(args.trace)
        if command == "miniwob-cases":
            _require_visual_output(args.table, (args.suite, args.trace), label="MiniWoB case table")
            return write_miniwob_cases(suite, trace, args.table, allow_partial=args.allow_partial)
        return verify_miniwob_cases(suite, trace, args.table, allow_partial=args.allow_partial)
    if command in ("miniwob-steps", "miniwob-verify-steps"):
        suite = MiniWoBSuite.load(args.suite)
        trace = load_miniwob_trace(args.trace)
        options = {
            "case_id": args.case_id,
            "allow_partial": args.allow_partial,
            "include_decisions": args.decisions,
        }
        if command == "miniwob-steps":
            _require_visual_output(args.table, (args.suite, args.trace), label="MiniWoB step table")
            return write_miniwob_steps(suite, trace, args.table, **options)
        return verify_miniwob_steps(suite, trace, args.table, **options)
    if command in (
        "miniwob-work",
        "miniwob-status",
        "miniwob-jobs",
        "miniwob-cancel",
        "miniwob-requeue",
        "miniwob-execution-report",
        "miniwob-verify-execution-report",
        "miniwob-verify",
        "miniwob-checkpoint",
        "miniwob-verify-checkpoint",
        "miniwob-export",
    ):
        writable = command in ("miniwob-cancel", "miniwob-requeue") or (
            command == "miniwob-work" and not args.dry_run
        )
        with MiniWoBRunStore(args.store, readonly=not writable) as store:
            if command == "miniwob-work":
                if args.dry_run:
                    return store.preview(
                        limit=args.limit,
                        shard=args.shard,
                        retry_order=args.retry_order,
                        max_attempts=args.max_attempts,
                    )
                return store.run(
                    limit=args.limit,
                    lease_seconds=args.lease_seconds,
                    worker_timeout=args.worker_timeout,
                    run_timeout=args.run_timeout,
                    retry_order=args.retry_order,
                    max_attempts=args.max_attempts,
                    shard=args.shard,
                )
            if command == "miniwob-status":
                return store.status()
            if command == "miniwob-jobs":
                return store.jobs(state=args.state)
            if command == "miniwob-cancel":
                return {"job_id": args.job_id, "changed": store.cancel(args.job_id)}
            if command == "miniwob-requeue":
                return {"job_id": args.job_id, "changed": store.requeue(args.job_id)}
            if command == "miniwob-execution-report":
                return store.execution_report(
                    shard=args.shard, details=args.details, include_cases=args.cases
                )
            if command == "miniwob-verify-execution-report":
                return store.verify_execution_report(_read_json(args.report, _RUN_BYTES))
            if command == "miniwob-verify":
                return store.verify()
            if command == "miniwob-checkpoint":
                return store.checkpoint(args.output)
            if command == "miniwob-verify-checkpoint":
                return store.verify_checkpoint(_read_json(args.receipt, _CHECKPOINT_RECEIPT_BYTES))
            return (
                partition_miniwob_suite(store.load_suite(), args.shard).to_dict()
                if args.suite
                else store.export(allow_partial=args.allow_partial, shard=args.shard)
            )
    if command == "browser-compare":
        return compare_browser_runs(
            BenchmarkDataset.load(args.dataset),
            BrowserPlan.load(args.baseline_plan, fixture_root=args.fixture_root),
            load_browser_trace(args.baseline_trace),
            BrowserPlan.load(args.candidate_plan, fixture_root=args.fixture_root),
            load_browser_trace(args.candidate_trace),
            allow_partial=args.allow_partial,
            details=args.details,
        )
    if command in ("describe", "evaluate", "browser", "browser-init", "browser-replay"):
        dataset = BenchmarkDataset.load(args.dataset)
        if command == "describe":
            return dataset.describe()
        if command == "evaluate":
            return evaluate_predictions(
                dataset,
                RecordedPredictions.load(args.predictions),
                details=args.details,
                require_complete=args.require_complete,
            )
        plan = BrowserPlan.load(args.plan, fixture_root=args.fixture_root)
        if command == "browser-replay":
            return replay_browser_trace(
                dataset, plan, load_browser_trace(args.trace), rerun=args.rerun
            )
        if command == "browser":
            run = run_browser_benchmark(dataset, plan, timeout_ms=args.timeout_ms)
            return run.to_dict() if args.trace else run.predictions.to_dict()
        with BrowserRunStore(args.store, create=True) as store:
            created = store.initialize(dataset, plan, timeout_ms=args.timeout_ms)
        return {
            "created": created,
            "plan_id": plan.id,
            "dataset_id": dataset.id,
            "tasks": len(plan.tasks),
        }

    with BrowserRunStore(args.store, readonly=command != "browser-work") as store:
        if command == "browser-work":
            return store.run(
                limit=args.limit,
                shard=args.shard,
                retry_failed=args.retry_failed,
                lease_seconds=args.lease_seconds,
                worker_timeout=args.worker_timeout,
            )
        if command == "browser-status":
            return store.status()
        if command == "browser-verify":
            return store.verify()
        if command == "browser-export":
            run = store.export(allow_partial=args.allow_partial)
            return run.to_dict() if args.trace else run.predictions.to_dict()
        return store.score(
            allow_partial=args.allow_partial,
            details=args.details,
            require_complete=args.require_complete,
        )


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            plan = Plan.load(args.manifest)
            output = {
                "plan_id": plan.id,
                "name": plan.name,
                "evaluator": plan.evaluator,
                "trials": plan.size,
                "preview": [trial.to_dict() for trial in islice(plan.trials(), args.preview)],
            }
        elif args.command == "init":
            plan = Plan.load(args.manifest)
            with ExperimentStore(args.store, create=True) as store:
                output = {
                    "created": store.initialize(plan),
                    "plan_id": plan.id,
                    "trials": plan.size,
                }
        elif args.command == "compare":
            output = compare_experiments(
                args.baseline,
                args.candidate,
                baseline_config=args.baseline_config,
                candidate_config=args.candidate_config,
                details=args.details,
                recompute=args.recompute,
                max_regressions=args.max_regressions,
            )
        elif args.command == "benchmark":
            output = _benchmark(args)
        else:
            with ExperimentStore(args.store, readonly=args.command != "run") as store:
                if args.command == "run":
                    output = store.run(
                        limit=args.limit,
                        retry_failed=args.retry_failed,
                        lease_seconds=args.lease_seconds,
                        batch_size=args.batch,
                    )
                elif args.command == "schedule":
                    output = store.schedule()
                elif args.command == "query":
                    for row in store.query(
                        state=args.state,
                        sample_id=args.sample,
                        configuration=args.config,
                        passed=args.passed,
                        error=args.error,
                        limit=args.limit,
                        after_position=args.after_position,
                    ):
                        print(json_text(row))
                    return 0
                elif args.command == "checkpoint":
                    output = store.checkpoint(args.output)
                elif args.command == "verify-checkpoint":
                    output = store.verify_checkpoint(
                        _read_json(args.receipt, _CHECKPOINT_RECEIPT_BYTES)
                    )
                elif args.command == "report":
                    output = store.report()
                else:
                    output = store.verify(recompute=args.recompute)
        print(json_text(output))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    if args.command == "compare" and args.max_regressions is not None:
        return int(not output["regression_check"]["passed"])
    if args.command == "benchmark" and args.benchmark_command in (
        "browsergym-assess-quality",
        "miniwob-assess-quality",
    ):
        return int(args.enforce and not output["passed"])
    if args.command == "benchmark" and args.benchmark_command == "miniwob-audit-cohorts":
        return int(
            args.require_disjoint_task_seeds and output["coverage"]["shared_task_seed_pairs"] > 0
        )
    return 0
