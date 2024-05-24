"""Local experiment planning, execution and verification."""

from .benchmark import BenchmarkDataset, RecordedPredictions, evaluate_predictions
from .comparison import compare_experiments
from .model import Plan, Sample, Trial
from .store import ExperimentStore

__version__ = "2.0.0"
__all__ = [
    "BenchmarkDataset", "ExperimentStore", "Plan", "RecordedPredictions", "Sample", "Trial",
    "compare_experiments", "evaluate_predictions",
]
