"""Local experiment planning, execution and verification."""

from .benchmark import BenchmarkDataset, RecordedPredictions, evaluate_predictions
from .browser import (
    BrowserOutcome,
    BrowserPlan,
    BrowserRun,
    replay_browser_trace,
    run_browser_benchmark,
)
from .browser_episode import EpisodePolicy, EpisodeStep, EpisodeTask, EpisodeTrace
from .browser_html import write_browser_report
from .browser_policy import (
    BrowserPolicyEvidence,
    BrowserPolicyProvider,
    BrowserPolicyRequest,
    BrowserPolicySpec,
    RecordedBrowserPolicyProvider,
    replay_browser_policy,
    run_browser_policy,
)
from .browser_policy_comparison import (
    compare_browser_policy_usage,
    verify_browser_policy_usage_comparison,
)
from .browser_policy_http import BrowserPolicyHTTPError, HTTPBrowserPolicyProvider
from .browser_policy_usage import BrowserPolicyPrices, summarize_browser_policy_usage
from .browser_policy_visual import BrowserPolicyImage, BrowserPolicyViewport
from .browser_report import compare_browser_runs
from .browser_store import BrowserRunStore
from .browser_study import BrowserStudy, BrowserStudyRun, BrowserStudyStore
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
from .browser_study_graph import BrowserStudyDependency
from .browser_study_matrix import BrowserStudyMatrix
from .browser_study_variants import compare_browser_variants, verify_browser_variants
from .browser_visual import (
    BrowserVisualEvidence,
    BrowserVisualFrame,
    BrowserVisualSpec,
    VisualTargetGeometry,
    capture_browser_visual,
    compare_browser_visual,
    decode_viewport_png,
    replay_browser_visual,
)
from .browser_visual_report import write_browser_visual_report
from .browsergym import (
    BrowserGymSuite,
    BrowserGymTrace,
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
from .browsergym_diagnostics import (
    diagnose_browsergym_traces,
    verify_browsergym_diagnostics,
)
from .browsergym_diagnostics_html import write_browsergym_diagnostics_html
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
    compare_browsergym_model_runs,
    verify_browsergym_model_comparison,
)
from .browsergym_model_diagnostics import (
    diagnose_browsergym_model_runs,
    verify_browsergym_model_diagnostics,
)
from .browsergym_model_diagnostics_html import write_browsergym_model_diagnostics_html
from .browsergym_policy import BrowserGymPolicy
from .browsergym_policy_eval import (
    BrowserGymPolicyEvaluation,
    evaluate_browsergym_policy_fit,
    replay_browsergym_policy_evaluation,
)
from .browsergym_policy_fit import BrowserGymPolicyFit, BrowserGymPolicyFitSpec
from .browsergym_protocol import BrowserGymProtocol
from .browsergym_protocol_audit import (
    audit_browsergym_protocol,
    verify_browsergym_protocol_audit,
)
from .browsergym_protocol_checkpoint import (
    BrowserGymProtocolCheckpoint,
    write_browsergym_protocol_checkpoint,
)
from .browsergym_protocol_inference import (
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
from .browsergym_review_ui import write_browsergym_review_ui
from .browsergym_step_table import verify_browsergym_steps, write_browsergym_steps
from .browsergym_store import BrowserGymRunStore
from .browsergym_study import (
    BrowserGymStudy,
    compare_browsergym_study,
    extract_browsergym_study_arm,
    verify_browsergym_study,
    verify_browsergym_study_arm,
)
from .browsergym_study_diagnostics import (
    diagnose_browsergym_study,
    verify_browsergym_study_diagnostics,
)
from .browsergym_workload import BrowserGymWorkload
from .comparison import compare_experiments
from .miniwob import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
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
from .miniwob_diagnostics_html import write_miniwob_diagnostics_html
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
from .miniwob_store import MiniWoBRunStore
from .miniwob_workload import MiniWoBWorkload
from .model import Plan, Sample, Trial
from .store import ExperimentStore

__version__ = "2.0.0"
__all__ = [
    "BenchmarkDataset",
    "BrowserOutcome",
    "BrowserPlan",
    "BrowserPolicyEvidence",
    "BrowserPolicyHTTPError",
    "BrowserPolicyPrices",
    "BrowserPolicyImage",
    "BrowserPolicyProvider",
    "BrowserPolicyRequest",
    "BrowserPolicySpec",
    "BrowserPolicyViewport",
    "BrowserRun",
    "BrowserRunStore",
    "BrowserStudy",
    "BrowserStudyArchive",
    "BrowserStudyDependency",
    "BrowserStudyMatrix",
    "BrowserStudyRun",
    "BrowserStudyStore",
    "BrowserVisualEvidence",
    "BrowserVisualFrame",
    "BrowserVisualSpec",
    "BrowserGymSuite",
    "BrowserGymTrace",
    "BrowserGymWorkload",
    "BrowserGymRunStore",
    "BrowserGymStudy",
    "BrowserGymPolicy",
    "BrowserGymProtocol",
    "BrowserGymProtocolCheckpoint",
    "BrowserGymProtocolStore",
    "BrowserGymProtocolWorkload",
    "BrowserGymQualityCriteria",
    "BrowserGymModelRun",
    "BrowserGymCostBudget",
    "BrowserGymTokenBudget",
    "BrowserGymPolicyEvaluation",
    "BrowserGymPolicyFit",
    "BrowserGymPolicyFitSpec",
    "BrowserGymFeedback",
    "BrowserGymFeedbackRun",
    "ExperimentStore",
    "EpisodePolicy",
    "EpisodeStep",
    "EpisodeTask",
    "EpisodeTrace",
    "HTTPBrowserPolicyProvider",
    "MiniWoBAction",
    "MiniWoBQualityCriteria",
    "MiniWoBRunStore",
    "MiniWoBSuite",
    "MiniWoBWorkload",
    "Plan",
    "RecordedPredictions",
    "RecordedBrowserPolicyProvider",
    "Sample",
    "Trial",
    "VisualTargetGeometry",
    "analyze_browser_study",
    "analyze_browsergym_protocol_phase",
    "analyze_browsergym_study",
    "assess_browsergym_quality",
    "assess_miniwob_quality",
    "audit_miniwob_cohorts",
    "audit_miniwob_registry",
    "audit_miniwob_repeats",
    "audit_browsergym_protocol",
    "audit_browsergym_repeats",
    "browser_study_cases",
    "browsergym_review",
    "capture_browser_visual",
    "compare_browser_policy_usage",
    "compare_browser_runs",
    "compare_browser_variants",
    "compare_browser_visual",
    "compare_browsergym_model_runs",
    "compare_browsergym_study",
    "compare_browsergym_traces",
    "compare_experiments",
    "compare_miniwob_execution",
    "compare_miniwob_runs",
    "diagnose_miniwob_runs",
    "explain_miniwob_decision",
    "compile_miniwob_cohort",
    "decode_viewport_png",
    "diagnose_browsergym_model_runs",
    "diagnose_browsergym_study",
    "diagnose_browsergym_traces",
    "extract_browsergym_study_arm",
    "evaluate_predictions",
    "evaluate_browsergym_policy_fit",
    "load_browser_study_analysis",
    "merge_browser_study_archives",
    "merge_browsergym_protocol_checkpoints",
    "merge_browsergym_traces",
    "merge_miniwob_traces",
    "partition_miniwob_suite",
    "replay_browser_trace",
    "replay_browser_policy",
    "replay_browser_visual",
    "replay_browsergym_trace",
    "replay_browsergym_feedback",
    "replay_browsergym_model",
    "replay_browsergym_policy_evaluation",
    "replay_miniwob",
    "run_browser_benchmark",
    "run_browser_policy",
    "summarize_browser_policy_usage",
    "verify_browser_policy_usage_comparison",
    "run_browsergym_suite",
    "run_browsergym_feedback",
    "run_browsergym_model",
    "run_miniwob",
    "save_browsergym_review_png",
    "verify_browser_study_analysis",
    "verify_browser_study_cases",
    "verify_browser_variants",
    "verify_browsergym_comparison",
    "verify_browsergym_diagnostics",
    "verify_browsergym_model_calls",
    "verify_browsergym_model_comparison",
    "verify_browsergym_model_diagnostics",
    "verify_browsergym_protocol_audit",
    "verify_browsergym_protocol_inference",
    "verify_browsergym_quality",
    "verify_browsergym_repeat_audit",
    "verify_browsergym_steps",
    "verify_browsergym_study",
    "verify_browsergym_study_arm",
    "verify_browsergym_study_cases",
    "verify_browsergym_study_diagnostics",
    "verify_browsergym_study_inference",
    "verify_miniwob_comparison",
    "verify_miniwob_cohort",
    "verify_miniwob_cohort_audit",
    "verify_miniwob_cases",
    "verify_miniwob_diagnostics",
    "verify_miniwob_decision",
    "verify_miniwob_execution_comparison",
    "verify_miniwob_quality",
    "verify_miniwob_repeat_audit",
    "verify_miniwob_steps",
    "write_browser_report",
    "write_browsergym_review_ui",
    "write_browsergym_diagnostics_html",
    "write_browsergym_model_calls",
    "write_browsergym_model_diagnostics_html",
    "write_browsergym_protocol_checkpoint",
    "write_browsergym_steps",
    "write_browsergym_study_cases",
    "write_miniwob_cases",
    "write_miniwob_diagnostics_html",
    "write_miniwob_steps",
    "write_browser_study_archive",
    "write_browser_visual_report",
]
