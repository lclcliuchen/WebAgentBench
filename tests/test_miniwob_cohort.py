import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from itertools import count
from pathlib import Path
from unittest.mock import patch

from test_miniwob_store import _case, _suite

from webagentbench import (
    MiniWoBSuite,
    audit_miniwob_cohorts,
    compile_miniwob_cohort,
    verify_miniwob_cohort,
    verify_miniwob_cohort_audit,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint


class MiniWoBCohortTests(unittest.TestCase):
    def test_compilation_preserves_policies_and_budgets_in_canonical_seed_order(self):
        reference = _case("button", 1)
        control = _case(
            "text-control",
            2,
            task="enter-text",
            max_actions=2,
            policy={"type": "script", "actions": [{"type": "fill", "text": "fixture control"}]},
        )
        template = _suite([reference, control])
        saved = template.to_dict()
        cohort = compile_miniwob_cohort(template, iter((73, 42)), name="held-out cases")
        self.assertEqual(cohort.name, "held-out cases")
        self.assertEqual(
            [(case.identifier, case.seed) for case in cohort.cases],
            [
                ("button-42", 42),
                ("button-73", 73),
                ("text-control-42", 42),
                ("text-control-73", 73),
            ],
        )
        self.assertEqual(cohort.id, compile_miniwob_cohort(template, [42, 73], name=cohort.name).id)
        self.assertEqual(cohort.id, MiniWoBSuite.from_dict(cohort.to_dict()).id)
        self.assertEqual(cohort.assets, template.assets)
        self.assertEqual(template.to_dict(), saved)
        for row in cohort.to_dict()["cases"]:
            original = reference if row["id"].startswith("button") else control
            self.assertEqual(row, {**original, "id": row["id"], "seed": row["seed"]})

    def test_seed_and_manifest_bounds_apply_before_expansion_escapes_the_budget(self):
        template = _suite([_case("button", 1), _case("second", 2)])
        for seeds, reason in (
            ([], "at least one seed"),
            (42, "a sequence of seeds"),
            ([42, 42], "seeds must be distinct"),
            ([True], "unsigned 32-bit integer"),
            ([-1], "unsigned 32-bit integer"),
            ([2**32], "unsigned 32-bit integer"),
            (count(), "at most 128 seeds"),
        ):
            with self.subTest(seeds=seeds), self.assertRaisesRegex(ValueError, reason):
                compile_miniwob_cohort(template, seeds)
        with (
            patch("webagentbench.miniwob_cohort._MANIFEST_BYTES", 100),
            self.assertRaisesRegex(ValueError, "manifest byte budget"),
        ):
            compile_miniwob_cohort(template, [0, 2**32 - 1])

    def test_verification_rejects_a_missing_seed_and_changed_case_budgets(self):
        template = _suite([_case("button", 1)])
        original = compile_miniwob_cohort(template, [42, 73])
        with self.assertRaisesRegex(ValueError, "differs from its template and seed selection"):
            verify_miniwob_cohort(template, original, [42])
        document = original.to_dict()
        document["cases"][0]["max_actions"] += 1
        changed = MiniWoBSuite.from_dict(document)
        with self.assertRaisesRegex(ValueError, "differs from its template and seed selection"):
            verify_miniwob_cohort(template, changed, [42, 73])

    def test_cli_emits_a_normal_suite_and_reverifies_its_template(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        template = _suite([_case("button", 1)])
        original = root / "template.json"
        original.write_text(json.dumps(template.to_dict()))
        flags = ["--seed", "73", "--seed", "42", "--name", "new cohort"]
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-compile-cohort", str(original), *flags])
        dispatched = root / "cohort.json"
        dispatched.write_text(stdout.getvalue())
        cohort = MiniWoBSuite.load(dispatched)
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-verify-cohort", str(original), str(dispatched), *flags])
        receipt = json.loads(stdout.getvalue())
        self.assertEqual(receipt["template_suite_id"], template.id)
        self.assertEqual(receipt["cohort_suite_id"], cohort.id)
        self.assertEqual(receipt["seeds"], [42, 73])

    def test_cohort_audit_distinguishes_repeated_cases_from_shared_task_seeds(self):
        development = _suite(
            [
                _case("dev-shared", 42),
                _case("dev-only-button", 73),
                _case("dev-only-text", 200, task="enter-text"),
            ]
        )
        evaluation = _suite(
            [
                _case("shared-one", 42),
                _case("shared-two", 42),
                _case("new-button", 81),
                _case("new-link", 200, task="click-link"),
            ]
        )
        audit = audit_miniwob_cohorts(development, evaluation, details=True)
        self.assertEqual(audit["coverage"]["shared_task_seed_pairs"], 1)
        self.assertEqual(audit["coverage"]["evaluation_only_task_seed_pairs"], 2)
        self.assertEqual(audit["coverage"]["evaluation_cases_with_shared_task_seed"], 2)
        self.assertEqual(audit["coverage"]["shared_seed_values"], [42, 200])
        self.assertEqual(audit["coverage"]["shared_task_families"], ["click-button"])
        self.assertEqual(audit["coverage"]["evaluation_only_task_families"], ["click-link"])
        self.assertEqual(
            audit["shared_task_seeds"],
            [
                {
                    "task": "click-button",
                    "seed": 42,
                    "development_case_ids": ["dev-shared"],
                    "evaluation_case_ids": ["shared-one", "shared-two"],
                }
            ],
        )
        self.assertEqual(audit["tasks"]["enter-text"]["evaluation_seeds"], [])
        self.assertNotIn("shared_task_seeds", audit_miniwob_cohorts(development, evaluation))

    def test_audit_verification_rejects_rehashed_coverages_and_different_plans(self):
        before = _suite([_case("development", 42)])
        after = _suite([_case("evaluation", 42)])
        audit = audit_miniwob_cohorts(before, after, details=True)
        receipt = verify_miniwob_cohort_audit(before, after, audit)
        self.assertEqual(receipt["shared_task_seed_pairs"], 1)
        self.assertEqual(receipt["audit_id"], audit["audit_id"])
        newer = _suite([_case("evaluation", 73)])
        with self.assertRaisesRegex(ValueError, "differs from the verified suite plans"):
            verify_miniwob_cohort_audit(before, newer, audit)
        audit["coverage"]["shared_task_seed_pairs"] = 0
        audit.pop("audit_id")
        audit["audit_id"] = fingerprint(audit)
        with self.assertRaisesRegex(ValueError, "differs from the verified suite plans"):
            verify_miniwob_cohort_audit(before, after, audit)

    def test_cli_reports_an_overlap_even_when_enforcement_exits_with_failure(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        development, evaluation = root / "development.json", root / "evaluation.json"
        development.write_text(json.dumps(_suite([_case("training", 42)]).to_dict()))
        evaluation.write_text(json.dumps(_suite([_case("testing", 42)]).to_dict()))
        args = [str(development), str(evaluation)]
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                ["benchmark", "miniwob-audit-cohorts", *args, "--require-disjoint-task-seeds"]
            )
        self.assertEqual(code, 1)
        report = root / "audit.json"
        report.write_text(stdout.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            code = main(["benchmark", "miniwob-verify-cohort-audit", *args, str(report)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["shared_task_seed_pairs"], 1)
