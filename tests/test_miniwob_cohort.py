import unittest
from itertools import count
from unittest.mock import patch

from test_miniwob_store import _case, _suite

from agentlab import MiniWoBSuite, compile_miniwob_cohort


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
            patch("agentlab.miniwob_cohort._MANIFEST_BYTES", 100),
            self.assertRaisesRegex(ValueError, "manifest byte budget"),
        ):
            compile_miniwob_cohort(template, [0, 2**32 - 1])
