import os
import unittest

from test_browsergym_model_comparison import _LocalModel, _suite_cases

from webagentbench import (
    BrowserGymTokenBudget,
    compare_browsergym_model_runs,
    diagnose_browsergym_model_runs,
    run_browsergym_model,
    verify_browsergym_model_comparison,
)
from webagentbench.browser_policy_usage import _TokenUsage


class _MeteredDispatchPolicy(_LocalModel):
    def __init__(self, tokens):
        super().__init__(f"dispatch-{tokens}-tokens")
        self.tokens = tokens

    def predict_with_usage_before(self, request, deadline):
        response, usage = super().predict_with_usage_before(request, deadline)
        if usage is not None:
            usage = _TokenUsage(self.tokens - 1, 1, 0).to_dict()
        return response, usage


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "requires BrowserGym")
class BrowserGymTokenBudgetComparisonTests(unittest.TestCase):
    def test_prior_usage_changes_the_eligible_cases_in_a_shared_run_budget(self):
        dataset, plan, suite = _suite_cases("baseline")
        budget = BrowserGymTokenBudget(total_tokens=50)
        high = run_browsergym_model(
            dataset, plan, suite, _MeteredDispatchPolicy(22), token_budget=budget
        )
        low = run_browsergym_model(
            dataset, plan, suite, _MeteredDispatchPolicy(5), token_budget=budget
        )
        report = compare_browsergym_model_runs(high, low)
        self.assertEqual(report["coverage"]["native_matched_cases"], 4)
        self.assertEqual(report["coverage"]["matched_cases"], 1)
        self.assertEqual(
            report["coverage"]["exclusion_reasons"], {"effective_model_token_limit_changed": 3}
        )
        first, second, _, last = report["cases"]
        self.assertEqual(
            first["baseline"]["token_admission"], first["candidate"]["token_admission"]
        )
        self.assertEqual(second["baseline"]["token_admission"]["remaining_total_tokens"], 0)
        self.assertEqual(second["candidate"]["token_admission"]["remaining_total_tokens"], 35)
        self.assertEqual(
            last["candidate"]["token_admission"]["stop"], "total_token_usage_unavailable"
        )
        self.assertEqual(
            verify_browsergym_model_comparison(high, low, report)["comparison_id"],
            report["comparison_id"],
        )
        diagnostics = diagnose_browsergym_model_runs(high, low)
        self.assertEqual(
            diagnostics["coverage"]["exclusion_reasons"], report["coverage"]["exclusion_reasons"]
        )
        self.assertEqual(diagnostics["coverage"]["same_behavior_cases"], 1)
