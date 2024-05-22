"""Local experiment planning, execution and verification."""

from .comparison import compare_experiments
from .model import Plan, Sample, Trial
from .store import ExperimentStore

__version__ = "2.0.0"
__all__ = ["ExperimentStore", "Plan", "Sample", "Trial", "compare_experiments"]
