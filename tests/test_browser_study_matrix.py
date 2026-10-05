import json
import shutil
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from webagentbench import BrowserPlan, BrowserStudyMatrix, BrowserStudyStore
from webagentbench.cli import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/browser/episodes"


class BrowserStudyMatrixTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.inputs = self.root / "inputs"
        shutil.copytree(EXAMPLE, self.inputs)
        self.manifest = self.inputs / "study-matrix.json"
        self.data = json.loads(self.manifest.read_text(encoding="utf-8"))

    def load(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")
        return BrowserStudyMatrix.load(self.manifest)

    def test_canonical_grid_preserves_fixture_and_case_pairing(self):
        matrix = self.load()
        report = matrix.to_dict()
        self.assertEqual(len(matrix.study.runs), 8)
        self.assertEqual(report["seeds"], [42, 73])
        self.assertEqual(report["baseline"], "budget-full__goal-correct")
        self.assertEqual(report["base_plan_id"], BrowserPlan.load(self.inputs / "plan.json").id)
        by_id = {variant["variant"]: variant for variant in report["variants"]}
        self.assertEqual(len({variant["plan_id"] for variant in by_id.values()}), 4)
        for run in matrix.study.runs:
            with self.subTest(run=run.key):
                choice = by_id[run.variant]
                self.assertEqual(choice["plan_id"], run.plan.id)
                counter = next(
                    task for task in run.plan.to_dict()["tasks"] if task["id"] == "count-items"
                )
                self.assertEqual(counter["max_steps"], choice["settings"]["budget"]["value"])
                goal = choice["settings"]["goal"]["value"]
                self.assertEqual(counter["success"][0]["value"], goal)
                self.assertEqual(
                    counter["policy"]["states"][0]["rules"][0]["when"][0]["value"], goal
                )
        self.data["axes"].reverse()
        self.data["seeds"].reverse()
        self.data["axes"][0]["bindings"].reverse()
        self.assertEqual(self.load().to_dict(), report)

    def test_conflicts_and_ambiguous_settings_fail_before_catalog_creation(self):
        axis = self.data["axes"][0]
        axis["bindings"].append(axis["bindings"][0])
        with self.assertRaisesRegex(ValueError, "same binding"):
            self.load()
        axis["bindings"].pop()
        axis["levels"]["full"] = axis["levels"]["short"]
        with self.assertRaisesRegex(ValueError, "duplicates an earlier browser plan"):
            self.load()
        axis["levels"]["full"] = "3"
        with self.assertRaisesRegex(ValueError, "changes the type"):
            self.load()
        axis["levels"]["full"] = 0
        with self.assertRaisesRegex(ValueError, "Invalid browser matrix variant"):
            self.load()

    def test_invalid_binding_seed_baseline_and_file_inputs_fail_early(self):
        binding = self.data["axes"][0]["bindings"][0]
        binding["path"] = ["page"]
        with self.assertRaisesRegex(ValueError, "can change only"):
            self.load()
        binding["path"] = ["max_steps"]
        binding["case"] = "missing"
        with self.assertRaisesRegex(ValueError, "has no value"):
            self.load()
        binding["case"] = "count-items"
        self.data["seeds"] = [42, 42]
        with self.assertRaisesRegex(ValueError, "seed labels must be unique"):
            self.load()
        self.data["seeds"] = list(range(20))
        with self.assertRaisesRegex(ValueError, "expands to 80 runs"):
            self.load()
        self.data["seeds"] = [42]
        self.data["baseline"]["goal"] = "missing"
        with self.assertRaisesRegex(ValueError, "unknown level goal.missing"):
            self.load()
        self.data["baseline"]["goal"] = "correct"
        self.data["plan"] = "../plan.json"
        with self.assertRaisesRegex(ValueError, "must be relative"):
            self.load()

    def test_cli_snapshot_remains_preparable_without_original_inputs(self):
        directory = self.root / "study"
        commands = ["benchmark", "study", "init-matrix", str(self.manifest), str(directory)]
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main(commands), 0)
        created = json.loads(stdout.getvalue())
        self.assertTrue(created["created"])
        self.assertEqual(created["runs"], 8)
        self.assertEqual(created["study_id"], created["matrix"]["study_id"])
        self.inputs.rename(self.root / "relocated")
        with BrowserStudyStore(directory) as store:
            self.assertEqual(store.prepare()["prepared"], 8)
            self.assertEqual(store.report()["study_id"], created["study_id"])
