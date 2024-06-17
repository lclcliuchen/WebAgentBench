import json
import os
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from agentlab.benchmark import BenchmarkDataset, evaluate_predictions
from agentlab.browser import BrowserOutcome, BrowserPlan, run_browser_benchmark
from agentlab.browser_episode import EpisodeStep, EpisodeTrace
from agentlab.browser_policy import (
    BrowserPolicyEvidence,
    BrowserPolicySpec,
    RecordedBrowserPolicyProvider,
    replay_browser_policy,
    run_browser_policy,
)
from agentlab.cli import main
from agentlab.model import fingerprint

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"


def _inputs():
    dataset = BenchmarkDataset.load(_EXAMPLE / "visual" / "dataset.json")
    plan = BrowserPlan.load(_EXAMPLE / "visual" / "plan.json")
    spec = BrowserPolicySpec.load(_EXAMPLE / "policy" / "spec.json", plan=plan)
    provider = RecordedBrowserPolicyProvider.load(_EXAMPLE / "policy" / "responses.json")
    return dataset, plan, spec, provider


def _response(request, action):
    return {"schema_version": 1, "request_id": request.id, "action_id": action}


class _LocalProvider:
    provider_id = "test-fixture"
    model_id = "parcel-test"

    def __init__(self, choose):
        self.requests = []
        self.choose = choose

    def predict(self, request):
        self.requests.append(request)
        return self.choose(request)


@contextmanager
def _local_execution(_plan, *, episode_policy):
    def execute(task, _timeout):
        parcel, confirmed = "", 0
        state = task.policy.initial_state
        steps = []
        for index in range(task.max_steps + 1):
            frame = (("confirmed", confirmed), ("parcel", parcel))
            decision, reason, value = episode_policy(task, task.page, state, frame, index)
            steps.append(EpisodeStep(task.page, state, frame, decision))
            if reason is not None:
                error = None if reason == "success" else reason
                return BrowserOutcome(
                    task.case_id,
                    value,
                    index,
                    task.page,
                    error,
                    "policy" if error else None,
                    EpisodeTrace(reason, tuple(steps)),
                )
            action = decision.action
            if action.kind == "fill":
                parcel = action.value
            elif action.kind in ("check", "uncheck"):
                confirmed = int(action.kind == "check")
            else:
                raise AssertionError(f"Unexpected fixture action {action.kind!r}")
            state = decision.next_state
        raise AssertionError("Fixture episode exceeded its action bound")

    yield "fixture-chromium", execute


class BrowserPolicyTests(unittest.TestCase):
    def setUp(self):
        self.dataset, self.plan, self.spec, self.provider = _inputs()
        self.enterContext(patch("agentlab.browser_policy._open_chromium", _local_execution))

    def test_requests_match_the_versioned_fixture_provider_and_observations(self):
        evidence = run_browser_policy(self.dataset, self.plan, self.spec, self.provider)
        self.assertEqual(evidence.run.outcomes[0].value, 1)
        self.assertEqual(
            [call.action_id for call in evidence.calls], ["put-parcel", "check-parcel"]
        )
        for index, call in enumerate(evidence.calls):
            request = call.request.to_dict()
            self.assertEqual(request["call_index"], index)
            self.assertEqual(request["policy_id"], self.spec.id)
            self.assertEqual(request["plan_id"], self.plan.id)
            self.assertEqual(
                request["observations"],
                [
                    {"name": "confirmed", "type": "checked", "value": 0},
                    {"name": "parcel", "type": "value", "value": ("", "Field parcel")[index]},
                ],
            )
            self.assertEqual(
                fingerprint({k: v for k, v in request.items() if k != "request_id"}),
                request["request_id"],
            )
        self.assertEqual(evidence.run.plan_id, evidence.compiled_plan.id)
        self.assertNotEqual(evidence.run.plan_id, self.plan.id)
        replayed = replay_browser_policy(evidence, rerun=True)
        self.assertTrue(replayed["rerun"]["equal"])
        self.assertEqual(replayed["verified_calls"], 2)

    def test_budget_and_explicit_abstention_have_distinct_recorded_causes(self):
        for spec, action, reason, expected_count in (
            (replace(self.spec, max_calls=1), "put-parcel", "total_call_budget", 1),
            (
                replace(self.spec, cases=(replace(self.spec.cases[0], max_calls=1),)),
                "put-parcel",
                "case_call_budget",
                1,
            ),
            (self.spec, None, "model_abstained", 1),
        ):
            provider = _LocalProvider(lambda request: _response(request, action))
            with self.subTest(reason=reason):
                evidence = run_browser_policy(self.dataset, self.plan, spec, provider)
                self.assertEqual(len(provider.requests), expected_count)
                self.assertEqual(evidence.stops, (("put-toggle", reason),))
                self.assertEqual(evidence.run.outcomes[0].error, "no_matching_rule")
                self.assertTrue(replay_browser_policy(evidence, rerun=True)["rerun"]["equal"])

    def test_invalid_response_does_not_advance_to_another_request(self):
        for respond, message in (
            (lambda request: _response(request, "unknown"), "select a declared action"),
            (lambda request: _response(request, False), "select a declared action"),
            (
                lambda request: {**_response(request, "put-parcel"), "target": "unused"},
                "contain exactly",
            ),
            (
                lambda request: {**_response(request, "put-parcel"), "request_id": "0" * 64},
                "does not match",
            ),
            (
                lambda request: {**_response(request, "put-parcel"), "schema_version": True},
                "Unsupported",
            ),
        ):
            provider = _LocalProvider(respond)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                run_browser_policy(self.dataset, self.plan, self.spec, provider)
            self.assertEqual(len(provider.requests), 1)

    def test_plan_bound_spec_and_missing_or_oversized_request_fail(self):
        data = self.spec.to_dict()
        raw_options = data["cases"][0]["actions"]
        raw_options[0]["action"] = {"type": "fill", "target": "entry", "value_from": "unobserved"}
        with self.assertRaisesRegex(ValueError, "undeclared action source"):
            BrowserPolicySpec.from_dict(data, plan=self.plan)
        raw_options[0]["action"] = {"type": "navigate", "target": "unused"}
        with self.assertRaisesRegex(ValueError, "Browser action must be"):
            BrowserPolicySpec.from_dict(data)
        with self.assertRaisesRegex(ValueError, "must match an episode plan"):
            replace(self.spec, plan_id="1" * 64).require_plan(self.plan)
        with self.assertRaisesRegex(ValueError, "missing for request"):
            run_browser_policy(
                self.dataset, self.plan, replace(self.spec, max_calls=1), self.provider
            )
        provider = _LocalProvider(lambda request: _response(request, None))
        with patch("agentlab.browser_policy._MAX_REQUEST_BYTES", 32):
            with self.assertRaisesRegex(ValueError, "per-call byte budget"):
                run_browser_policy(self.dataset, self.plan, self.spec, provider)
        self.assertEqual(provider.requests, [])

    def test_portable_evidence_rejects_rehashed_calls_and_invalid_fixtures(self):
        evidence = run_browser_policy(self.dataset, self.plan, self.spec, self.provider)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original, repacked, changed = (
                root / name for name in ("a.json", "b.json", "changed.json")
            )
            evidence.save(original)
            restored = BrowserPolicyEvidence.load(original)
            restored.save(repacked)
            self.assertEqual(original.read_bytes(), repacked.read_bytes())
            self.assertEqual(restored.id, evidence.id)
            self.assertEqual(restored.response_provider(), evidence.response_provider())
            for edit, message in (
                (
                    lambda doc: doc["evidence"]["calls"][0]["request"]["observations"][0].update(
                        value=1
                    ),
                    "differs from the verified episode observation",
                ),
                (
                    lambda doc: doc["evidence"]["calls"][0]["response"].update(
                        action_id="uncheck-parcel"
                    ),
                    "does not produce the verified browser decision",
                ),
                (
                    lambda doc: doc["evidence"]["calls"].reverse(),
                    "differs from the verified episode observation",
                ),
                (lambda doc: doc["assets"].clear(), "asset inventory"),
                (
                    lambda doc: doc["assets"].update({next(iter(doc["assets"])): "AA=="}),
                    "checksum mismatch",
                ),
            ):
                with self.subTest(message=message):
                    bundle = json.loads(original.read_bytes())
                    edit(bundle)
                    receipt = bundle["evidence"]
                    receipt.pop("evidence_id")
                    receipt["evidence_id"] = fingerprint(receipt)
                    changed.write_text(json.dumps(bundle), encoding="ascii")
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserPolicyEvidence.load(changed)

    def test_cli_verifies_receipt_and_protects_hardlinked_inputs(self):
        paths = [
            _EXAMPLE / "visual" / "dataset.json",
            _EXAMPLE / "visual" / "plan.json",
            _EXAMPLE / "policy" / "spec.json",
            _EXAMPLE / "policy" / "responses.json",
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output, alias, response = (
                root / name for name in ("policy.json", "alias.json", "responses.json")
            )
            before = paths[-1].read_bytes()
            response.write_bytes(before)
            alias.hardlink_to(response)
            arguments = ["benchmark", "browser-policy", *map(str, (*paths[:-1], response))]
            error = self.enterContext(redirect_stderr(StringIO()))
            with self.assertRaises(SystemExit) as rejected:
                main([*arguments, str(alias)])
            self.assertEqual(rejected.exception.code, 2)
            self.assertIn("Browser policy output must differ", error.getvalue())
            self.assertEqual(response.read_bytes(), before)
            with redirect_stdout(StringIO()) as run_output:
                self.assertEqual(main([*arguments, str(output)]), 0)
            with redirect_stdout(StringIO()) as verify_output:
                self.assertEqual(main(["benchmark", "browser-replay-policy", str(output)]), 0)
            run, verified = json.loads(run_output.getvalue()), json.loads(verify_output.getvalue())
            self.assertEqual(verified["verified_calls"], 2)
            self.assertEqual(verified["evidence_id"], run["evidence_id"])
            self.assertIsNone(verified["rerun"])


@unittest.skipUnless(os.environ.get("AGENTLAB_TEST_BROWSER") == "1", "Chromium fixture test")
class BrowserPolicyChromiumTests(unittest.TestCase):
    def test_recorded_model_matches_scripted_result_and_exact_local_replay(self):
        dataset, plan, spec, provider = _inputs()
        scripted = run_browser_benchmark(dataset, plan)
        modeled = run_browser_policy(dataset, plan, spec, provider)
        self.assertEqual(scripted.predictions.to_dict(), modeled.run.predictions.to_dict())
        self.assertEqual(
            evaluate_predictions(dataset, modeled.run.predictions)["metrics"]["passed"], 1
        )
        self.assertEqual(
            modeled.run.to_dict(), run_browser_benchmark(dataset, modeled.compiled_plan).to_dict()
        )
        self.assertEqual([call.action_id for call in modeled.calls], ["put-parcel", "check-parcel"])
        alternative = _LocalProvider(
            lambda request: _response(request, "uncheck-parcel" if request.step == 0 else None)
        )
        other = run_browser_policy(dataset, plan, spec, alternative)
        self.assertEqual(other.run.outcomes[0].error, "no_matching_rule")
        self.assertEqual(other.stops, (("put-toggle", "model_abstained"),))
        self.assertEqual(other.run.outcomes[0].episode.steps[0].decision.action.kind, "uncheck")
        self.assertNotEqual(other.compiled_plan.id, modeled.compiled_plan.id)
        with tempfile.TemporaryDirectory() as temp:
            artifact = Path(temp) / "portable.json"
            modeled.save(artifact)
            replay = replay_browser_policy(BrowserPolicyEvidence.load(artifact), rerun=True)
        self.assertEqual(replay["run_id"], modeled.run.to_dict()["run_id"])
        self.assertTrue(replay["rerun"]["equal"])


if __name__ == "__main__":
    unittest.main()
