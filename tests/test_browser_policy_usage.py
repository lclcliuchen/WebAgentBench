import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from time import monotonic

from test_browser_policy_http import (
    _EXAMPLE,
    _answer,
    _choice,
    _json,
    _reply,
    _request,
    _server,
)

from webagentbench import (
    BrowserPolicyEvidence,
    BrowserPolicyHTTPError,
    BrowserPolicyPrices,
    HTTPBrowserPolicyProvider,
    compare_browser_policy_usage,
    replay_browser_policy,
    summarize_browser_policy_usage,
    verify_browser_policy_usage_comparison,
)
from webagentbench.browser_policy_usage import _TokenUsage, _totals, _UsageRecord
from webagentbench.cli import main
from webagentbench.model import fingerprint

_RATES = BrowserPolicyPrices("USD", "2.5000", "8", "0.500000")


def _usage(prompt, completion, cached=None):
    record = {"prompt_tokens": prompt, "completion_tokens": completion}
    if cached is not None:
        record["prompt_tokens_details"] = {"cached_tokens": cached}
    return record


class BrowserPolicyUsageTests(unittest.TestCase):
    def test_prices_normalize_decimal_strings_and_reject_ambiguous_amounts(self):
        self.assertEqual(_RATES.to_dict()["prompt_per_million"], "2.5")
        self.assertEqual(_RATES.to_dict()["cached_prompt_per_million"], "0.5")
        self.assertEqual(BrowserPolicyPrices.from_dict(_RATES.to_dict()), _RATES)
        with self.assertRaisesRegex(ValueError, "uppercase"):
            BrowserPolicyPrices("usd", "1", "2")
        for invalid in (True, 1.0, "1e-3", "NaN", "0.0000001", "−1", "-1", "01", "1.", "1234567"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "decimal"):
                BrowserPolicyPrices("USD", invalid, "2")

    def test_exact_estimates_preserve_missing_usage_and_unknown_cache_breakdown(self):
        records = (
            _UsageRecord("a", "b", _TokenUsage(100, 7, 60)),
            _UsageRecord("a", "b", _TokenUsage(70, 5, None)),
            _UsageRecord("a", "b", None),
        )
        summary = _totals(records, _RATES)
        self.assertEqual(summary["calls_with_usage"], 2)
        self.assertEqual(summary["calls_with_cached_breakdown"], 1)
        self.assertEqual(summary["reported_total_tokens"], 182)
        self.assertEqual(summary["reported_cached_prompt_tokens"], 60)
        self.assertEqual(
            summary["estimated_cost"],
            {
                "calls_priced": 1,
                "priced_subtotal": "0.000186",
                "complete": False,
                "currency": "USD",
            },
        )
        flat = _totals(records[:2], BrowserPolicyPrices("USD", "2.5", "8"))["estimated_cost"]
        self.assertEqual(flat["priced_subtotal"], "0.000521")
        self.assertTrue(flat["complete"])
        self.assertIsNone(_totals(records, None)["estimated_cost"])
        free = (_UsageRecord("a", "b", _TokenUsage(0, 0, None)),)
        self.assertEqual(_totals(free, _RATES)["estimated_cost"]["priced_subtotal"], "0")
        self.assertTrue(_totals(free, _RATES)["estimated_cost"]["complete"])

    def test_optional_provider_usage_does_not_change_the_typed_decision(self):
        request = _request()
        for usage in (
            True,
            _usage(True, 1),
            _usage(3, -1),
            _usage(3, 1, 4),
            {**_usage(3, 1), "total_tokens": 5},
            {**_usage(3, 1), "prompt_tokens_details": []},
        ):

            def respond(handler, doc):
                data = _json({**_answer(json.dumps(_choice(doc))), "usage": usage})
                _reply(handler, data, length=len(data))

            with self.subTest(usage=usage), _server(respond) as (endpoint, calls):
                provider = HTTPBrowserPolicyProvider(endpoint, "fixture-model")
                self.assertEqual(provider.predict(request)["action_id"], "put-parcel")
                with self.assertRaisesRegex(BrowserPolicyHTTPError, "invalid token usage"):
                    provider.predict_with_usage_before(request, monotonic() + 1)
                self.assertEqual(len(calls), 2)


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
class BrowserPolicyUsageChromiumTests(unittest.TestCase):
    def _capture(
        self, output, rates, *, omit_second=False, abstain=False, model_id="fixture-policy"
    ):
        def model(handler, request):
            state = {item["name"]: item["value"] for item in request["observations"]}
            if state["parcel"]:
                action, usage = "check-parcel", None if omit_second else _usage(70, 5, 0)
            else:
                action, usage = None if abstain else "put-parcel", _usage(100, 7, 60)
            data = _json({**_answer(json.dumps(_choice(request, action))), "usage": usage})
            _reply(handler, data, length=len(data))

        with _server(model) as (endpoint, requests), redirect_stdout(StringIO()):
            self.assertEqual(
                main(
                    [
                        "benchmark",
                        "browser-policy-http",
                        str(_EXAMPLE / "visual" / "dataset.json"),
                        str(_EXAMPLE / "visual" / "plan.json"),
                        str(_EXAMPLE / "policy" / "spec.json"),
                        str(output),
                        "--endpoint",
                        endpoint,
                        "--model",
                        model_id,
                        "--prices",
                        str(rates),
                    ]
                ),
                0,
            )
        self.assertEqual(len(requests), 1 if abstain else 2)
        return BrowserPolicyEvidence.load(output)

    def test_ledger_replays_reprices_and_rejects_rehashed_cross_request_records(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rates, archive, forged = (
            root / name for name in ("rates.json", "archive.json", "forged.json")
        )
        rates.write_text(json.dumps(_RATES.to_dict()), encoding="utf-8")
        evidence = self._capture(archive, rates)
        report = summarize_browser_policy_usage(evidence)
        self.assertEqual(report["totals"]["estimated_cost"]["priced_subtotal"], "0.000401")
        self.assertEqual(report["cases"][0]["status"], "passed")
        self.assertEqual(report["cases"][0]["calls"], 2)
        replayed = replay_browser_policy(evidence, rerun=True)
        self.assertEqual(replayed["verified_usage_records"], 2)
        self.assertTrue(replayed["rerun"]["equal"])
        # Report alternatives retain the original prior evidence identity.
        rates.write_text(
            json.dumps(BrowserPolicyPrices("EUR", "1", "1").to_dict()), encoding="utf-8"
        )
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(
                main(["benchmark", "browser-policy-usage", str(archive), "--prices", str(rates)]), 0
            )
        repriced = json.loads(stdout.getvalue())
        self.assertEqual(repriced["evidence_id"], report["evidence_id"])
        self.assertNotEqual(repriced["report_id"], report["report_id"])
        self.assertEqual(repriced["totals"]["estimated_cost"]["priced_subtotal"], "0.000182")
        bundle = json.loads(archive.read_bytes())
        bundle["evidence"]["usage"]["records"].reverse()
        bundle["evidence"].pop("evidence_id")
        bundle["evidence"]["evidence_id"] = fingerprint(bundle["evidence"])
        forged.write_text(json.dumps(bundle), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "usage record differs"):
            BrowserPolicyEvidence.load(forged)

    def test_missing_provider_usage_is_visible_and_price_input_alias_is_refused(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rates, archive = root / "rates.json", root / "archive.json"
        rates.write_text(json.dumps(_RATES.to_dict()), encoding="utf-8")
        original = rates.read_bytes()
        evidence = self._capture(archive, rates, omit_second=True)
        usage = summarize_browser_policy_usage(evidence)["totals"]
        self.assertEqual((usage["calls"], usage["calls_with_usage"]), (2, 1))
        self.assertEqual(usage["estimated_cost"]["priced_subtotal"], "0.000186")
        self.assertFalse(usage["estimated_cost"]["complete"])
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit):
            self._capture(rates, rates)
        self.assertIn("output must differ", stderr.getvalue())
        self.assertEqual(rates.read_bytes(), original)

    def test_matched_comparison_reports_accuracy_and_cost_before_its_json_is_rechecked(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rates, left, right, report = (
            root / name for name in ("rates.json", "left.json", "right.json", "comparison.json")
        )
        rates.write_text(json.dumps(_RATES.to_dict()), encoding="utf-8")
        baseline = self._capture(left, rates)
        candidate = self._capture(right, rates, abstain=True, model_id="abstaining-model")
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(
                main(["benchmark", "browser-policy-compare-usage", str(left), str(right)]), 0
            )
        comparison = json.loads(stdout.getvalue())
        self.assertEqual(
            comparison["coverage"], {"planned_cases": 1, "matched_cases": 1, "exclusions": {}}
        )
        self.assertEqual(comparison["transitions"]["regressed"], 1)
        self.assertEqual(
            comparison["matched_usage"]["delta"],
            {
                "total_tokens": -75,
                "estimated_cost": {"currency": "USD", "amount": "-0.000215"},
            },
        )
        report.write_text(stdout.getvalue(), encoding="utf-8")
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(
                main(
                    [
                        "benchmark",
                        "browser-policy-verify-usage-comparison",
                        str(left),
                        str(right),
                        str(report),
                    ]
                ),
                0,
            )
        self.assertEqual(
            json.loads(stdout.getvalue())["comparison_id"], comparison["comparison_id"]
        )
        comparison["transitions"]["regressed"] = 0
        comparison.pop("comparison_id")
        comparison["comparison_id"] = fingerprint(comparison)
        with self.assertRaisesRegex(ValueError, "differs from recomputed evidence"):
            verify_browser_policy_usage_comparison(baseline, candidate, comparison)
        repriced = compare_browser_policy_usage(
            baseline, candidate, candidate_prices=BrowserPolicyPrices("EUR", "1", "1")
        )
        self.assertIsNone(repriced["matched_usage"]["delta"]["estimated_cost"])
        self.assertEqual(repriced["matched_usage"]["delta"]["total_tokens"], -75)
