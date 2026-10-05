import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _FIXTURE, _inputs
from test_browsergym_policy_fit import _seal

from webagentbench import (
    BrowserGymModelRun,
    BrowserGymSuite,
    BrowserPlan,
    BrowserPolicyPrices,
    compare_browsergym_model_runs,
    run_browsergym_model,
    verify_browsergym_model_comparison,
)
from webagentbench.browser_policy import _PolicyCall
from webagentbench.browser_policy_usage import _TokenUsage, _UsageLedger, _UsageRecord
from webagentbench.browsergym_model import (
    _ModelSettings,
    _policy_id,
    _reconstruct,
    _request,
    _stop,
    _verify,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text

_BASE_RATES = BrowserPolicyPrices("USD", "1", "3", "0.5")
_NEW_RATES = BrowserPolicyPrices("USD", "1.5", "2", "0.5")


def _suite_cases(side, plan=None):
    observed = _FIXTURE / "heldout"
    dataset, _, _ = _inputs()
    if plan is None:
        plan = BrowserPlan.load(observed / "plan.json")
    first, second, third = BrowserGymSuite.load(observed / "suite.json").cases
    if side == "baseline":
        cases = (first, second, third, replace(third, case_id="shipment-125", seed=125))
    else:
        cases = (
            first,
            second,
            replace(third, seed=127),
            replace(third, case_id="shipment-124", seed=124),
        )
    return dataset, plan, BrowserGymSuite(plan.id, cases)


def _selection(side, case_id, requested, step):
    if case_id == "shipment-123":
        return None
    route = "west" if side == "baseline" else requested
    return (f"select-{route}", "confirm", "send")[step]


def _usage(side, case_id):
    if case_id == "shipment-123":
        return None
    return _TokenUsage(10, 2, 2) if side == "baseline" else _TokenUsage(11, 4, 1)


def _model_run_fixture(
    side, dataset, plan, source, *, max_calls=128, max_case_calls=16, include_seed=True
):
    settings = _ModelSettings(max_calls, max_case_calls, False)
    scripted = []
    used = 0
    for case in source.cases:
        requested = "east" if case.seed % 2 else "west"
        script = tuple(
            _selection(side, case.case_id, requested, step)
            for step in range(min(3, max_calls - used, max_case_calls, case.max_steps))
            if case.case_id != "shipment-123"
        )
        if not script and used < max_calls:
            used += 1
        used += len(script)
        scripted.append(replace(case, script=script, policy=None))
    trace = _seal(
        dataset, plan, BrowserGymSuite(plan.id, tuple(scripted)), include_seed=include_seed
    )
    task = next(task for task in plan.tasks if task.case_id == "routing")
    policy = _policy_id(source, settings)
    exchanges = []
    for case, row in zip(source.cases, trace.to_dict()["cases"], strict=True):
        observation = row["reset"]
        for index, step in enumerate(row["steps"]):
            request = _request(
                dataset.id, plan.id, policy, case, task, index, len(exchanges), observation, None
            )
            exchanges.append(_PolicyCall(request, step["action"]).to_dict())
            observation = step["observation"]
        count = len(row["steps"])
        if (
            row["end"] == "script_exhausted"
            and _stop(settings, count, len(exchanges), observation) is None
        ):
            request = _request(
                dataset.id, plan.id, policy, case, task, count, len(exchanges), observation, None
            )
            exchanges.append(_PolicyCall(request, None).to_dict())
    calls, stops = _reconstruct(source, trace, settings, exchanges)
    records = tuple(
        _UsageRecord(
            call.request.id,
            fingerprint(call.to_dict()["response"]),
            _usage(side, call.request.case_id),
        )
        for call in calls
    )
    rates = _BASE_RATES if side == "baseline" else _NEW_RATES
    return BrowserGymModelRun(
        source, trace, "fixture", side, settings, calls, stops, _UsageLedger(records, rates)
    )


class _LocalModel:
    provider_id = "fixture"

    def __init__(self, side):
        self.model_id = side

    def predict_with_usage_before(self, request, deadline):
        values = {name: value for name, _, value in request.observations}
        action = _selection(self.model_id, request.case_id, values["dom.requested"], request.step)
        usage = _usage(self.model_id, request.case_id)
        response = {"schema_version": 1, "request_id": request.id, "action_id": action}
        return response, None if usage is None else usage.to_dict()


class BrowserGymModelComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = _model_run_fixture("baseline", *_suite_cases("baseline"))
        cls.candidate = _model_run_fixture("candidate", *_suite_cases("candidate"))

    def test_rejects_an_incomplete_usage_inventory_before_reconstructing_calls(self):
        run = self.baseline
        report = run.to_dict()
        report["usage"]["records"].pop()
        with patch("webagentbench.browsergym_model._reconstruct") as reconstruct:
            with self.assertRaisesRegex(ValueError, "one record per verified inference call"):
                _verify(run.source_suite, run.trace, report)
        reconstruct.assert_not_called()

    def test_quality_and_cost_share_the_same_complete_case_mask(self):
        report = compare_browsergym_model_runs(self.baseline, self.candidate)
        self.assertEqual(
            report["coverage"],
            {
                "baseline_cases": 4,
                "candidate_cases": 4,
                "union_cases": 5,
                "native_matched_cases": 2,
                "matched_cases": 2,
                "matched_without_inference": 0,
                "exclusion_reasons": {
                    "baseline_unplanned": 1,
                    "candidate_unplanned": 1,
                    "case_contract_changed": 1,
                },
            },
        )
        self.assertEqual(
            report["quality"]["matched"]["transitions"],
            {
                "both_passed": 1,
                "both_unsuccessful": 0,
                "improved": 1,
                "regressed": 0,
            },
        )
        self.assertEqual(report["quality"]["task_groups"]["dispatch"], report["quality"]["matched"])
        rows = {row["case_id"]: row for row in report["cases"]}
        changed = rows["shipment-123"]
        self.assertEqual((changed["baseline"]["seed"], changed["candidate"]["seed"]), (123, 127))
        self.assertNotEqual(changed["baseline"]["reset_id"], changed["candidate"]["reset_id"])
        self.assertEqual(changed["baseline"]["model_stop"], "model_abstained")
        self.assertEqual(changed["baseline"]["usage"]["calls"], 1)
        self.assertEqual(changed["baseline"]["usage"]["token_coverage"], "unavailable")
        self.assertIsNone(rows["shipment-125"]["candidate"])
        before, after = report["matched_usage"]["baseline"], report["matched_usage"]["candidate"]
        self.assertEqual(
            (before["reported_total_tokens"], after["reported_total_tokens"]), (72, 90)
        )
        self.assertEqual(
            report["matched_usage"]["delta"],
            {
                "calls": 0,
                "total_tokens": 18,
                "estimated_cost": {"currency": "USD", "amount": "0.000051"},
            },
        )
        self.assertEqual(report["baseline"]["all_usage"]["cost_coverage"], "partial")
        self.assertEqual(
            verify_browsergym_model_comparison(self.baseline, self.candidate, report)[
                "comparison_id"
            ],
            report["comparison_id"],
        )

    def test_absent_usage_and_caching_availability_are_not_zero_token_observations(self):
        baseline = replace(self.baseline, usage=None)
        report = compare_browsergym_model_runs(baseline, self.candidate)
        left = report["matched_usage"]["baseline"]
        self.assertEqual(
            (left["calls"], left["calls_with_usage"], left["token_coverage"]), (6, 0, "unavailable")
        )
        self.assertEqual(
            report["matched_usage"]["delta"],
            {"calls": 0, "total_tokens": None, "estimated_cost": None},
        )
        self.assertEqual(
            report["matched_usage"]["delta_blockers"],
            {
                "total_tokens": "missing_reported_usage",
                "estimated_cost": "missing_rate_card",
            },
        )
        candidate_usage = self.candidate.usage
        changed = replace(candidate_usage.records[0], usage=_TokenUsage(11, 4, None))
        candidate = replace(
            self.candidate,
            usage=replace(candidate_usage, records=(changed, *candidate_usage.records[1:])),
        )
        report = compare_browsergym_model_runs(self.baseline, candidate)
        after = report["matched_usage"]["candidate"]
        self.assertEqual((after["token_coverage"], after["cost_coverage"]), ("complete", "partial"))
        self.assertEqual(report["matched_usage"]["delta"]["total_tokens"], 18)
        self.assertIsNone(report["matched_usage"]["delta"]["estimated_cost"])
        self.assertEqual(
            report["matched_usage"]["delta_blockers"]["estimated_cost"], "incomplete_pricing"
        )
        override = replace(_NEW_RATES, cached_prompt_per_million=None)
        report = compare_browsergym_model_runs(self.baseline, candidate, candidate_prices=override)
        self.assertEqual(report["matched_usage"]["candidate"]["cost_coverage"], "complete")
        self.assertIsNotNone(report["matched_usage"]["delta"]["estimated_cost"])
        verify_browsergym_model_comparison(self.baseline, candidate, report)
        foreign = replace(override, currency="EUR")
        report = compare_browsergym_model_runs(self.baseline, candidate, candidate_prices=foreign)
        self.assertEqual(report["matched_usage"]["candidate"]["cost_coverage"], "complete")
        self.assertIsNone(report["matched_usage"]["delta"]["estimated_cost"])
        self.assertEqual(
            report["matched_usage"]["delta_blockers"]["estimated_cost"], "currency_mismatch"
        )

    def test_different_fixtures_or_effective_call_budgets_are_not_paired(self):
        dataset, plan, suite = _suite_cases("baseline")
        source = replace(suite, cases=(suite.cases[-1],))
        before = _model_run_fixture("baseline", dataset, plan, source)
        after = _model_run_fixture("candidate", dataset, plan, source, max_case_calls=2)
        together = compare_browsergym_model_runs(before, after)
        self.assertEqual(together["coverage"]["native_matched_cases"], 1)
        self.assertEqual(together["coverage"]["matched_cases"], 0)
        self.assertEqual(together["cases"][0]["exclusion"], "effective_model_call_limit_changed")
        self.assertIsNone(together["matched_usage"]["delta"])
        different_reset = _model_run_fixture("candidate", dataset, plan, source, include_seed=False)
        changed = compare_browsergym_model_runs(before, different_reset)
        self.assertEqual(changed["coverage"]["exclusion_reasons"], {"reset_changed": 1})
        other = BrowserPlan.load(_FIXTURE / "plan.json")
        changed = _model_run_fixture("candidate", *_suite_cases("candidate", plan=other))
        with self.assertRaisesRegex(ValueError, "matching plan_id values"):
            compare_browsergym_model_runs(self.baseline, changed)

    def test_rehashing_does_not_bypass_usage_join_or_report_case_coverage(self):
        ledger = self.baseline.usage
        one, two, *rest = ledger.records
        tampered = replace(self.baseline, usage=replace(ledger, records=(two, one, *rest)))
        with self.assertRaisesRegex(ValueError, "differs from its verified inference call"):
            compare_browsergym_model_runs(tampered, self.candidate)
        first, *calls = self.baseline.calls
        forged = replace(first, request=replace(first.request, step=1))
        with self.assertRaisesRegex(ValueError, "differs from the verified native observation"):
            compare_browsergym_model_runs(
                replace(self.baseline, calls=(forged, *calls)), self.candidate
            )
        report = compare_browsergym_model_runs(self.baseline, self.candidate)
        report["cases"].pop()
        report.pop("comparison_id")
        report["comparison_id"] = fingerprint(report)
        with self.assertRaisesRegex(ValueError, "differs from recomputed evidence"):
            verify_browsergym_model_comparison(self.baseline, self.candidate, report)

    def test_run_order_and_total_call_budget_have_visible_pairing_effects(self):
        dataset, plan, suite = _suite_cases("baseline")
        both = replace(suite, cases=suite.cases[:2])
        before = _model_run_fixture("baseline", dataset, plan, both, max_calls=3)
        after = _model_run_fixture("candidate", dataset, plan, both, max_calls=3)
        report = compare_browsergym_model_runs(before, after)
        self.assertEqual(report["coverage"]["matched_cases"], 2)
        self.assertEqual(report["coverage"]["matched_without_inference"], 1)
        exhausted = report["cases"][1]
        for arm in ("baseline", "candidate"):
            self.assertEqual(exhausted[arm]["model_stop"], "total_call_budget")
            self.assertEqual(exhausted[arm]["usage"]["token_coverage"], "no_calls")

        one = replace(suite, cases=(suite.cases[1],))
        shorter = _model_run_fixture("candidate", dataset, plan, one, max_calls=3)
        report = compare_browsergym_model_runs(before, shorter)
        self.assertEqual(report["coverage"]["native_matched_cases"], 1)
        self.assertEqual(report["coverage"]["matched_cases"], 0)
        changed = report["cases"][1]
        self.assertEqual(changed["exclusion"], "effective_model_call_limit_changed")
        self.assertEqual(
            (
                changed["baseline"]["effective_call_limit"],
                changed["candidate"]["effective_call_limit"],
            ),
            (0, 3),
        )


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymModelComparisonChromiumTests(unittest.TestCase):
    def test_two_live_model_arms_compare_and_verify_as_sealed_complete_archives(self):
        runs = [
            run_browsergym_model(
                *_suite_cases(side), _LocalModel(side), record_usage=True, prices=rates
            )
            for side, rates in (("baseline", _BASE_RATES), ("candidate", _NEW_RATES))
        ]
        with tempfile.TemporaryDirectory() as directory:
            base, candidate, receipt = (
                Path(directory) / name for name in ("base", "candidate", "comparison")
            )
            for run, path in zip(runs, (base, candidate), strict=True):
                run.save(path)
                self.assertEqual(BrowserGymModelRun.load(path).id, run.id)
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(["benchmark", "browsergym-model-compare", str(base), str(candidate)]), 0
                )
            report = json.loads(output.getvalue())
            receipt.write_text(json_text(report), encoding="utf-8")
            self.assertEqual(report["coverage"]["matched_cases"], 2)
            self.assertEqual(report["quality"]["matched"]["transitions"]["improved"], 1)
            self.assertEqual(
                report["matched_usage"]["delta"]["estimated_cost"]["amount"], "0.000051"
            )
            for row in report["cases"][:2]:
                self.assertEqual(row["baseline"]["reset_id"], row["candidate"]["reset_id"])
                self.assertNotEqual(row["baseline"]["exchanges"], row["candidate"]["exchanges"])
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(
                    main(
                        [
                            "benchmark",
                            "browsergym-model-verify-comparison",
                            str(base),
                            str(candidate),
                            str(receipt),
                        ]
                    ),
                    0,
                )
            self.assertEqual(
                json.loads(output.getvalue())["comparison_id"], report["comparison_id"]
            )
