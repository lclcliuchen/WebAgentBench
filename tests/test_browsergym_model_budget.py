import json
import os
import tempfile
import unittest
from pathlib import Path

from test_browser_policy_http import _answer, _choice, _json, _reply, _server
from test_browsergym_model import _inputs, _model

from webagentbench import (
    BrowserGymModelRun,
    BrowserGymTokenBudget,
    BrowserPolicyHTTPError,
    HTTPBrowserPolicyProvider,
    replay_browsergym_model,
    run_browsergym_model,
)
from webagentbench.browser_policy_usage import _TokenUsage
from webagentbench.browsergym_model_budget import _TokenMeter
from webagentbench.model import fingerprint


class BrowserGymTokenBudgetTests(unittest.TestCase):
    def test_zero_is_a_valid_threshold_and_reported_cache_tokens_count_toward_it(self):
        self.assertEqual(_TokenMeter(BrowserGymTokenBudget(0)).stop("case"), "total_token_budget")
        meter = _TokenMeter(BrowserGymTokenBudget(10, 9))
        meter.observe("one", _TokenUsage(7, 2, 4))
        self.assertEqual(meter.stop("one"), "case_token_budget")
        self.assertIsNone(meter.stop("two"))
        meter.observe("two", _TokenUsage(1, 0, None))
        self.assertEqual(meter.stop("two"), "total_token_budget")
        self.assertEqual(
            meter.summary(("one", "two"))["cases"]["one"],
            {
                "threshold": 9,
                "reported_tokens": 9,
                "calls_without_usage": 0,
                "remaining_tokens": 0,
                "reported_overage_tokens": 0,
            },
        )

    def test_missing_usage_stops_only_the_budgeted_scope(self):
        local = _TokenMeter(BrowserGymTokenBudget(case_tokens=8))
        local.observe("one", None)
        self.assertEqual(local.stop("one"), "case_token_usage_unavailable")
        self.assertIsNone(local.stop("two"))
        self.assertIsNone(local.summary(("one",))["cases"]["one"]["remaining_tokens"])
        overall = _TokenMeter(BrowserGymTokenBudget(20, 8))
        overall.observe("one", None)
        self.assertEqual(overall.stop("two"), "total_token_usage_unavailable")
        for args in ((None, None), (True, None), (5, -1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                BrowserGymTokenBudget(*args)


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "requires BrowserGym")
class BrowserGymTokenBudgetChromiumTests(unittest.TestCase):
    def test_reports_a_crossed_threshold_and_replays_without_a_provider(self):
        dataset, plan, suite = _inputs()
        with _server(_model) as (endpoint, requests):
            run = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "quota-fixture"),
                token_budget=BrowserGymTokenBudget(45),
            )
        self.assertEqual(len(requests), 3)
        self.assertEqual(run.summary()["usage"]["reported_total_tokens"], 66)
        self.assertEqual(
            run.summary()["token_budget"]["run"],
            {
                "threshold": 45,
                "reported_tokens": 66,
                "calls_without_usage": 0,
                "remaining_tokens": 0,
                "reported_overage_tokens": 21,
            },
        )
        self.assertEqual({reason for _, reason in run.stops}, {"total_token_budget"})
        receipt = replay_browsergym_model(run, rerun=True)
        self.assertTrue(receipt["rerun"]["equal"])

        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        archived = directory / "run.json"
        run.save(archived)
        self.assertEqual(BrowserGymModelRun.load(archived).id, run.id)
        document = json.loads(archived.read_bytes())
        model = document["model"]
        model["usage"]["records"][0]["usage"]["prompt_tokens"] = 60
        model.pop("model_run_id")
        model["model_run_id"] = fingerprint(model)
        archived.write_text(json.dumps(document))
        with self.assertRaisesRegex(ValueError, "continues beyond a decision or stop boundary"):
            BrowserGymModelRun.load(archived)

    def test_a_case_without_usage_stops_while_later_cases_receive_their_own_quota(self):
        dataset, plan, suite = _inputs()

        def model(handler, request):
            if request["case_id"] == "heldout-stock-script":
                body = _json(_answer(json.dumps(_choice(request, "add"))))
                _reply(handler, body, length=len(body))
            else:
                _model(handler, request)

        with _server(model) as (endpoint, requests):
            run = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "quota-fixture"),
                token_budget=BrowserGymTokenBudget(case_tokens=35),
            )
        self.assertEqual(len(requests), 4)
        self.assertEqual(
            dict(run.stops),
            {
                "heldout-stock-script": "case_token_usage_unavailable",
                "heldout-routing-script": "case_token_budget",
                "unavailable-policy-control": "model_abstained",
            },
        )
        self.assertEqual(run.summary()["usage"]["reported_total_tokens"], 66)
        budget = run.summary()["token_budget"]
        self.assertEqual(budget["run"]["calls_without_usage"], 1)
        self.assertEqual(budget["cases"]["heldout-routing-script"]["reported_overage_tokens"], 9)
        self.assertTrue(replay_browsergym_model(run, rerun=True)["rerun"]["equal"])

    def test_checkpoint_recounts_accepted_usage_before_admitting_fresh_calls(self):
        dataset, plan, suite = _inputs()
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkpoint = directory / "decisions.sqlite"
        interrupted = True

        def model(handler, request):
            if interrupted and request["call_index"] == 1:
                _reply(handler, b"", status=503, length=0)
            else:
                _model(handler, request)

        with _server(model) as (endpoint, requests):
            budget = BrowserGymTokenBudget(45)
            with self.assertRaises(BrowserPolicyHTTPError):
                run_browsergym_model(
                    dataset,
                    plan,
                    suite,
                    HTTPBrowserPolicyProvider(endpoint, "quota-fixture"),
                    token_budget=budget,
                    checkpoint=checkpoint,
                )
            self.assertEqual(len(requests), 2)
            interrupted = False
            resumed = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "quota-fixture"),
                token_budget=budget,
                checkpoint=checkpoint,
            )
            self.assertEqual(len(requests), 4)
            typed = [json.loads(body["messages"][1]["content"]) for _, _, body in requests]
            self.assertEqual([call["call_index"] for call in typed], [0, 1, 1, 2])
            self.assertEqual(typed[1]["request_id"], typed[2]["request_id"])
            with self.assertRaisesRegex(ValueError, "another workload or runtime"):
                run_browsergym_model(
                    dataset,
                    plan,
                    suite,
                    HTTPBrowserPolicyProvider(endpoint, "quota-fixture"),
                    token_budget=BrowserGymTokenBudget(46),
                    checkpoint=checkpoint,
                )
            self.assertEqual(len(requests), 4)
            reference = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "quota-fixture"),
                token_budget=budget,
            )
        self.assertEqual(resumed.to_dict(), reference.to_dict())
        self.assertEqual(resumed.summary()["token_budget"]["run"]["reported_tokens"], 66)
