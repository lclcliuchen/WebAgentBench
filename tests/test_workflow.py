import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from webagentbench import ExperimentStore, Plan
from webagentbench.cli import main
from webagentbench.model import evaluate, fingerprint, json_text, load_json
from webagentbench.store import _outcome_hash

ROOT = Path(__file__).resolve().parents[1]
NUMERIC = ROOT / "examples" / "numeric.json"
LABELS = ROOT / "examples" / "labels.json"


class PlanTests(unittest.TestCase):
    def test_trial_expansion_is_deterministic_and_positions_allow_direct_access(self):
        plan = Plan.load(NUMERIC)
        normalized = plan.to_dict()
        normalized["matrix"] = dict(reversed(list(normalized["matrix"].items())))
        equivalent = Plan.from_dict(normalized)
        self.assertEqual(plan.id, equivalent.id)
        trials = list(plan.trials())
        self.assertEqual(plan.size, len(trials))
        self.assertEqual(len({trial.id for trial in trials}), plan.size)
        self.assertEqual(trials, list(equivalent.trials()))
        self.assertEqual(trials, [plan.trial_at(index) for index in range(plan.size)])

    def test_trial_identity_matches_canonical_fingerprint(self):
        for path in (NUMERIC, LABELS):
            plan = Plan.load(path)
            for trial in plan.trials():
                expected = fingerprint(
                    {
                        "schema_version": 2,
                        "evaluator": plan.evaluator,
                        "configuration": trial.configuration,
                        "sample": trial.sample.to_dict(),
                    }
                )
                self.assertEqual(trial.id, expected)

    def test_trial_at_returns_independent_configuration_copies(self):
        plan = Plan.load(NUMERIC)
        first = plan.trial_at(0)
        second = plan.trial_at(1)
        self.assertIsNot(first.configuration, second.configuration)
        first.configuration["method"] = "changed"
        self.assertNotEqual(second.configuration["method"], "changed")
        self.assertEqual(plan.trial_at(0).configuration, second.configuration)

    def test_validation_rejects_ambiguous_axis_values_and_json_keys(self):
        data = Plan.load(NUMERIC).to_dict()
        data["matrix"]["scale"] = [1, 1.0]
        with self.assertRaisesRegex(ValueError, "duplicate values"):
            Plan.from_dict(data)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            load_json('{"matrix": {}, "matrix": {}}')
        data["matrix"]["scale"] = [True]
        with self.assertRaisesRegex(ValueError, "finite number"):
            Plan.from_dict(data)

    def test_label_modes_have_deterministic_ties_and_normalization(self):
        plan = Plan.load(LABELS)
        self.assertEqual(evaluate(plan.evaluator, plan.trial_at(0)), ("Neutral", False))
        self.assertEqual(evaluate(plan.evaluator, plan.trial_at(4)), ("positive", True))


class StoreTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temporary) / "my study.sqlite"
        self.plan = Plan.load(NUMERIC)

    def test_resume_filtered_query_in_plan_order(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            store.run(limit=7)
            filters = {"state": "completed", "sample_id": "pair"}
            first = list(store.query(**filters, limit=1))
            self.assertEqual(first[0]["position"], 0)
            rest = list(store.query(**filters, after_position=first[-1]["position"]))
            self.assertEqual([row["position"] for row in rest], [2, 4, 6])
            self.assertEqual(first + rest, list(store.query(**filters)))
            self.assertEqual(list(store.query(state="completed", after_position=6)), [])
            self.assertEqual(list(store.query(after_position=0, limit=0)), [])
            self.assertEqual(list(store.query(after_position=2**63 - 1)), [])

    def test_query_filters_one_configuration_cell(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            selector = {"method": "sum", "scale": 2}
            rows = list(store.query(configuration=selector))
            self.assertEqual([row["position"] for row in rows], [2, 3])
            self.assertTrue(
                all(
                    row["configuration"]["method"] == "sum"
                    and row["configuration"]["scale"] == 2
                    for row in rows
                )
            )
            self.assertEqual(
                [row["position"] for row in store.query(configuration=selector, after_position=2)],
                [3],
            )
            self.assertEqual(
                [
                    row["position"]
                    for row in store.query(configuration=selector, sample_id="pair")
                ],
                [2],
            )
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                list(store.query(configuration={"method": "sum"}))
            with self.assertRaisesRegex(ValueError, "Unknown configuration"):
                list(store.query(configuration={"unknown": 1}))

    def test_query_filters_completed_outcomes_by_pass_flag(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            store.run()
            passed = list(store.query(passed=True))
            failed = list(store.query(passed=False))
            self.assertEqual((len(passed), len(failed)), (3, 5))
            self.assertTrue(
                all(
                    row["state"] == "completed" and row["outcome"]["passed"] is True
                    for row in passed
                )
            )
            self.assertTrue(
                all(
                    row["state"] == "completed" and row["outcome"]["passed"] is False
                    for row in failed
                )
            )
            self.assertEqual(
                [row["position"] for row in store.query(passed=True, sample_id="pair")],
                [row["position"] for row in passed if row["sample_id"] == "pair"],
            )
            for value in (0, 1, "true"):
                with (
                    self.subTest(value=value),
                    self.assertRaisesRegex(ValueError, "passed"),
                ):
                    list(store.query(passed=value))

    def test_query_filters_failed_outcomes_by_error(self):
        outcomes = [
            ("failed", {"error": "boom"}, None),
            ("failed", {"error": "other"}, None),
            ("failed", {"error": "boom"}, None),
        ]
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            with patch("webagentbench.store._evaluate", side_effect=outcomes):
                store.run(limit=3)
            boom = list(store.query(error="boom"))
            self.assertEqual([row["position"] for row in boom], [0, 2])
            self.assertTrue(
                all(
                    row["state"] == "failed"
                    and row["outcome"] == {"error": "boom"}
                    for row in boom
                )
            )
            self.assertEqual(
                [row["position"] for row in store.query(error="other")], [1]
            )
            self.assertEqual(list(store.query(error="missing")), [])
            self.assertEqual(list(store.query(state="completed", error="boom")), [])
            self.assertEqual(
                [row["position"] for row in store.query(error="boom", limit=1)], [0]
            )
            self.assertEqual(
                [
                    row["position"]
                    for row in store.query(error="boom", after_position=0)
                ],
                [2],
            )
            for value in (0, True, []):
                with (
                    self.subTest(value=value),
                    self.assertRaisesRegex(ValueError, "error"),
                ):
                    list(store.query(error=value))
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["query", str(self.path), "--error", "boom"]), 0)
        self.assertEqual(
            [json.loads(line)["position"] for line in output.getvalue().splitlines()],
            [0, 2],
        )

    def test_checkpoint_detaches_store_and_verifies_its_receipt(self):
        output = self.path.with_name("snapshot.sqlite")
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            store.run(limit=4)
            store._claim_batch(store.load_plan(), 60, 1)
            receipt = store.checkpoint(output)
            self.assertEqual(receipt["trials"], 8)
            self.assertEqual(receipt["cleared_leases"], 1)
            self.assertEqual(
                receipt["database_sha256"], sha256(output.read_bytes()).hexdigest()
            )
            self.assertEqual(store.schedule()["leased"], 1)
        with ExperimentStore(output) as restored:
            self.assertEqual(restored.schedule()["leased"], 0)
            verified = restored.verify_checkpoint(receipt)
            self.assertEqual(verified["plan_id"], self.plan.id)
            with self.assertRaisesRegex(ValueError, "receipt differs from the verified database"):
                restored.verify_checkpoint(dict(receipt, trials=7))
            self.assertEqual(restored.run()["processed"], 4)
            with self.assertRaisesRegex(ValueError, "checksum differs from the saved database"):
                restored.verify_checkpoint(receipt)

    def test_invalid_query_bounds_are_rejected_before_sqlite_binding(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            for name in ("after_position", "limit"):
                for value in (-1, True, 0.5, 2**63):
                    with (
                        self.subTest(name=name, value=value),
                        self.assertRaisesRegex(ValueError, name),
                    ):
                        list(store.query(**{name: value}))

    def test_interrupted_trial_is_pending_and_can_resume(self):
        with ExperimentStore(self.path, create=True) as store:
            self.assertTrue(store.initialize(self.plan))
            self.assertEqual(store.run(limit=1)["processed"], 1)
            with patch("webagentbench.store._evaluate", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    store.run(limit=1)
        with ExperimentStore(self.path) as store:
            self.assertEqual(store.report()["pending"], 7)
            self.assertEqual(store.run(), {"processed": 7, "completed": 7, "failed": 0})
            self.assertEqual({row["attempts"] for row in store.query()}, {1})
            self.assertEqual(store.verify(recompute=True)["trials"], 8)

    def test_nonfinite_computed_outcome_records_a_failed_attempt(self):
        data = self.plan.to_dict()
        data["matrix"] = {"scale": [1e308]}
        data["samples"] = [{"id": "large", "values": [10], "expected": 0}]
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(Plan.from_dict(data))
            self.assertEqual(store.run()["failed"], 1)
            self.assertEqual(store.run()["processed"], 0)
            self.assertEqual(store.run(retry_failed=True)["failed"], 1)
            self.assertEqual(next(store.query(state="failed"))["attempts"], 2)
            store.verify(recompute=True)

    def test_report_groups_failed_outcomes_by_error(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            outcomes = [
                ("failed", {"error": "boom"}, None),
                ("failed", {"error": "other"}, None),
                ("failed", {"error": "boom"}, None),
            ]
            with patch("webagentbench.store._evaluate", side_effect=outcomes):
                counts = store.run(limit=3)
            self.assertEqual(
                counts, {"processed": 3, "completed": 0, "failed": 3}
            )
            report = store.report()
            self.assertEqual(report["failed"], 3)
            self.assertEqual(
                report["failed_errors"],
                [
                    {"error": "boom", "count": 2},
                    {"error": "other", "count": 1},
                ],
            )

    def test_outcome_checksum_matches_canonical_payload(self):
        cases = [
            ("trial-id", "completed", 1, {"observed": 1.5, "passed": True}),
            ("trial-id", "failed", 2, {"error": "boom \u00e9"}),
        ]
        for trial_id, state, attempts, outcome in cases:
            expected = fingerprint(
                {
                    "trial": trial_id,
                    "state": state,
                    "attempts": attempts,
                    "outcome": outcome,
                }
            )
            with self.subTest(state=state):
                self.assertEqual(
                    _outcome_hash(trial_id, state, attempts, outcome), expected
                )
                self.assertEqual(
                    _outcome_hash(
                        trial_id,
                        state,
                        attempts,
                        outcome,
                        outcome_text=json_text(outcome),
                    ),
                    expected,
                )

    def test_checksum_verification_rejects_an_edited_outcome(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            store.run(limit=1)
        with sqlite3.connect(self.path) as edit:
            edit.execute(
                "UPDATE trials SET outcome = ? WHERE position = 0",
                ('{"observed":17,"passed":true}',),
            )
        with ExperimentStore(self.path, readonly=True) as store:
            with self.assertRaisesRegex(ValueError, "Outcome checksum"):
                store.verify()

    def test_repeated_plan_loads_reuse_the_validated_plan(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            first = store.load_plan()
            self.assertIs(store.load_plan(), first)
            original = store.connection.execute(
                "SELECT plan, plan_id FROM metadata WHERE id = 1"
            ).fetchone()
            tampered = json.loads(original["plan"])
            tampered["name"] = "changed"
            store.connection.execute(
                "UPDATE metadata SET plan = ? WHERE id = 1",
                (json.dumps(tampered, separators=(",", ":")),),
            )
            with self.assertRaisesRegex(ValueError, "Stored plan checksum"):
                store.load_plan()
            store.connection.execute(
                "UPDATE metadata SET plan = ?, plan_id = ? WHERE id = 1",
                (original["plan"], original["plan_id"]),
            )
            self.assertIs(store.load_plan(), first)

    def test_query_returns_independent_configuration_copies(self):
        with ExperimentStore(self.path, create=True) as store:
            store.initialize(self.plan)
            rows = list(store.query())
            self.assertIsNot(rows[0]["configuration"], rows[1]["configuration"])
            original = rows[1]["configuration"].copy()
            rows[0]["configuration"]["method"] = "changed"
            self.assertEqual(rows[1]["configuration"], original)

    def test_initialization_is_idempotent_and_guards_foreign_databases(self):
        with ExperimentStore(self.path, create=True) as store:
            self.assertTrue(store.initialize(self.plan))
            self.assertFalse(store.initialize(Plan.load(NUMERIC)))
            with self.assertRaisesRegex(ValueError, "different plan"):
                store.initialize(Plan.load(LABELS))
            self.assertEqual(store.report()["pending"], 8)
        foreign = self.path.parent / "foreign.sqlite"
        with sqlite3.connect(foreign) as connection:
            connection.execute("CREATE TABLE unrelated (id INTEGER)")
        with ExperimentStore(foreign, create=True) as store:
            with self.assertRaisesRegex(ValueError, "not an empty"):
                store.initialize(self.plan)

    def test_cli_workflow_runs_to_completion_and_queries_filtered_results(self):
        def cli(*arguments):
            process = subprocess.run(
                [sys.executable, "-m", "webagentbench", *map(str, arguments)],
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            return process.stdout

        self.assertEqual(json.loads(cli("plan", NUMERIC, "--preview", "1"))["trials"], 8)
        self.assertTrue(json.loads(cli("init", NUMERIC, self.path))["created"])
        self.assertEqual(json.loads(cli("run", self.path, "--limit", "3"))["processed"], 3)
        self.assertEqual(json.loads(cli("run", self.path))["processed"], 5)
        lines = cli("query", self.path, "--sample", "pair", "--state", "completed", "--limit", "2")
        self.assertEqual([json.loads(line)["position"] for line in lines.splitlines()], [0, 2])
        page = cli("query", self.path, "--sample", "pair", "--after-position", "2", "--limit", "2")
        self.assertEqual([json.loads(line)["position"] for line in page.splitlines()], [4, 6])
        selected = cli(
            "query",
            self.path,
            "--config",
            json.dumps({"method": "sum", "scale": 2}, separators=(",", ":")),
        )
        self.assertEqual(
            [json.loads(line)["position"] for line in selected.splitlines()],
            [2, 3],
        )
        passed = [
            json.loads(line)
            for line in cli("query", self.path, "--passed", "true").splitlines()
        ]
        failed = [
            json.loads(line)
            for line in cli("query", self.path, "--passed", "false").splitlines()
        ]
        self.assertEqual((len(passed), len(failed)), (3, 5))
        self.assertTrue(all(row["outcome"]["passed"] is True for row in passed))
        self.assertTrue(all(row["outcome"]["passed"] is False for row in failed))
        report = json.loads(cli("report", self.path))
        self.assertEqual((report["total"], report["completed"], report["passed"]), (8, 8, 3))
        self.assertTrue(json.loads(cli("verify", self.path, "--recompute"))["recomputed"])
        snapshot = self.path.with_name("cli-checkpoint.sqlite")
        receipt = json.loads(cli("checkpoint", self.path, snapshot))
        receipt_path = self.path.with_name("cli-receipt.json")
        receipt_path.write_text(json.dumps(receipt))
        verified = json.loads(cli("verify-checkpoint", snapshot, receipt_path))
        self.assertEqual(verified["database_sha256"], receipt["database_sha256"])
        self.assertEqual(verified["trials"], 8)
