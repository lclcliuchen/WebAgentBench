import tempfile
import unittest
from pathlib import Path

from webagentbench import ExperimentStore, Plan

ROOT = Path(__file__).resolve().parents[1]


class BatchRunTests(unittest.TestCase):
    def test_batched_run_completes_the_plan_and_verifies(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "batched.sqlite"
            plan = Plan.load(ROOT / "examples" / "numeric.json")
            total = len(list(plan.trials()))
            with ExperimentStore(path, create=True) as store:
                store.initialize(plan)
                counts = store.run(batch_size=3)
                self.assertEqual(counts, {"processed": total, "completed": total, "failed": 0})
                self.assertEqual(store.schedule()["pending"], 0)
            with ExperimentStore(path, readonly=True) as store:
                store.verify(recompute=True)

    def test_batch_size_must_be_a_positive_integer(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad.sqlite"
            plan = Plan.load(ROOT / "examples" / "numeric.json")
            with ExperimentStore(path, create=True) as store:
                store.initialize(plan)
                for invalid in (0, -1, True, 1.5):
                    with self.assertRaises(ValueError):
                        store.run(batch_size=invalid)
