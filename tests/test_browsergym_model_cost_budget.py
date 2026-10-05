import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_browser_policy_http import _server
from test_browsergym_model import _inputs, _model

from webagentbench import (
    BrowserGymCostBudget,
    BrowserGymModelRun,
    BrowserPolicyPrices,
    HTTPBrowserPolicyProvider,
    replay_browsergym_model,
    run_browsergym_model,
)
from webagentbench.browser_policy_usage import _TokenUsage
from webagentbench.browsergym_model_budget import _CostMeter

_PRICES = BrowserPolicyPrices("USD", "1", "3")
_DISCOUNTED = BrowserPolicyPrices("USD", "1", "3", "0.5")


class BrowserGymCostBudgetTests(unittest.TestCase):
    def test_exact_threshold_and_cached_prompt_pricing(self):
        budget = BrowserGymCostBudget(_DISCOUNTED, case_cost="0.000011000000")
        self.assertEqual(budget.case_cost, "0.000011")
        self.assertEqual(BrowserGymCostBudget.from_dict(budget.to_dict()), budget)
        meter = _CostMeter(budget)
        meter.observe("one", _TokenUsage(7, 2, 4))
        self.assertEqual(meter.stop("one"), "case_cost_budget")
        self.assertEqual(meter.admission("two")["remaining_case_cost"], "0.000011")
        observed = meter.summary(("one", "two"))
        self.assertEqual(observed["cases"]["one"]["priced_subtotal"], "0.000011")
        self.assertEqual(observed["cases"]["one"]["estimated_overage"], "0")
        for invalid in ("-1", "1e-4", "0.0000000000001", 1):
            with (
                self.subTest(amount=invalid),
                self.assertRaisesRegex(ValueError, "decimal strings"),
            ):
                BrowserGymCostBudget(_PRICES, total_cost=invalid)

    def test_conflicting_rate_cards_fail_before_starting_a_browser(self):
        dataset, plan, suite = _inputs()
        provider = HTTPBrowserPolicyProvider("http://127.0.0.1:9/model", "fixture")
        with patch("webagentbench.browsergym_model._run_bound_suite") as runner:
            with self.assertRaisesRegex(ValueError, "require the same rate card"):
                run_browsergym_model(
                    dataset,
                    plan,
                    suite,
                    provider,
                    prices=_DISCOUNTED,
                    cost_budget=BrowserGymCostBudget(_PRICES, total_cost="1"),
                )
        runner.assert_not_called()


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "requires BrowserGym")
class BrowserGymCostBudgetChromiumTests(unittest.TestCase):
    def test_cost_cutoff_replays_exact_decimal_estimates(self):
        dataset, plan, suite = _inputs()
        with _server(_model) as (endpoint, requests):
            run = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "cost-fixture"),
                cost_budget=BrowserGymCostBudget(_PRICES, total_cost="0.000050"),
            )
        self.assertEqual(len(requests), 2)
        self.assertEqual({reason for _, reason in run.stops}, {"total_cost_budget"})
        summary = run.summary()
        self.assertEqual(summary["usage"]["reported_total_tokens"], 44)
        self.assertEqual(
            summary["cost_budget"]["run"],
            {
                "threshold": "0.00005",
                "priced_subtotal": "0.000052",
                "calls_without_estimate": 0,
                "remaining_cost": "0",
                "estimated_overage": "0.000002",
            },
        )
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output = root / "model.json"
        run.save(output)
        self.assertTrue(
            replay_browsergym_model(BrowserGymModelRun.load(output), rerun=True)["rerun"]["equal"]
        )

    def test_missing_cache_breakdown_stops_cost_admission_while_preserving_usage(self):
        dataset, plan, suite = _inputs()
        with _server(_model) as (endpoint, requests):
            run = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "cost-fixture"),
                cost_budget=BrowserGymCostBudget(_DISCOUNTED, total_cost="0.01"),
            )
        self.assertEqual(len(requests), 1)
        self.assertEqual({reason for _, reason in run.stops}, {"total_cost_estimate_unavailable"})
        summary = run.summary()
        self.assertEqual(summary["usage"]["reported_total_tokens"], 22)
        self.assertEqual(summary["cost_budget"]["run"]["calls_without_estimate"], 1)
        self.assertIsNone(summary["cost_budget"]["run"]["remaining_cost"])
