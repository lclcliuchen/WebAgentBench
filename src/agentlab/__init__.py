"""Local experiment planning, execution and verification."""

from .benchmark import BenchmarkDataset, RecordedPredictions, evaluate_predictions
from .browser import BrowserOutcome, BrowserPlan, BrowserRun, run_browser_benchmark
from .browser_store import BrowserRunStore
from .comparison import compare_experiments
from .model import Plan, Sample, Trial
from .store import ExperimentStore

__version__ = "2.0.0"
__all__ = [
    "BenchmarkDataset", "BrowserOutcome", "BrowserPlan", "BrowserRun", "BrowserRunStore", "ExperimentStore",
    "Plan", "RecordedPredictions", "Sample", "Trial", "compare_experiments", "evaluate_predictions",
    "run_browser_benchmark",
]
