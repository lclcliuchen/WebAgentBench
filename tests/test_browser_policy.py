import json
import os
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from webagentbench.benchmark import BenchmarkDataset, evaluate_predictions
from webagentbench.browser import BrowserOutcome, BrowserPlan, run_browser_benchmark
from webagentbench.browser_episode import EpisodeStep, EpisodeTrace
from webagentbench.browser_policy import (
    BrowserPolicyEvidence,
    BrowserPolicySpec,
    RecordedBrowserPolicyProvider,
    replay_browser_policy,
    run_browser_policy,
)
from webagentbench.cli import main
from webagentbench.model import fingerprint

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
        parcel = (
            None
            if any(signal.name == "parcel" and signal.optional for signal in task.observations)
            else ""
        )
        confirmed = 0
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
        self.enterContext(patch("webagentbench.browser_policy._open_chromium", _local_execution))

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
        with patch("webagentbench.browser_policy._MAX_REQUEST_BYTES", 32):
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
                (
                    lambda doc: doc["evidence"].update(plan_id="0" * 64),
                    "does not match its dataset and episode plan",
                ),
                (
                    lambda doc: doc["evidence"]["run"]["outcomes"][0].update(id="other-case"),
                    "does not match its planned case",
                ),
                (
                    lambda doc: doc["evidence"]["run"]["outcomes"][0]["episode"]["steps"][0].update(
                        state="unplanned-state"
                    ),
                    "invalid state, fixture, or action index",
                ),
                (
                    lambda doc: doc["evidence"].update(compiled_plan_id="0" * 64),
                    "identity differs from its verified contents",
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

    def test_spec_and_provider_reject_ambiguous_inputs_before_execution(self):
        provider = self.provider.to_dict()
        for data, message in (
            ({**provider, "provider": "fixture\nunsourced"}, "printable labels"),
            (
                {**provider, "records": provider["records"] + [provider["records"][0]]},
                "duplicate request IDs",
            ),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                RecordedBrowserPolicyProvider.from_dict(data)
        with tempfile.TemporaryDirectory() as directory:
            invalid = Path(directory) / "responses.json"
            invalid.write_bytes(b"\xff")
            with self.assertRaisesRegex(ValueError, "not valid JSON"):
                RecordedBrowserPolicyProvider.load(invalid)

        base = self.spec.to_dict()
        case = base["cases"][0]
        for bad, message in (
            ({**base, "max_calls": True}, "Total model calls"),
            ({**base, "cases": [{**case, "max_calls": 17}]}, "Per-case model calls"),
            ({**base, "cases": [case, case]}, "case IDs must be unique"),
            (
                {**base, "cases": [{**case, "actions": case["actions"] + [case["actions"][0]]}]},
                "Duplicate model action",
            ),
            ({**base, "cases": [{**case, "case_id": "other-case"}]}, "cover each planned case"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                BrowserPolicySpec.from_dict(bad, plan=self.plan)

    def test_missing_optional_value_stops_without_executing_a_model_action(self):
        task = self.plan.tasks[0]
        observations = tuple(
            replace(signal, optional=True) if signal.name == "parcel" else signal
            for signal in task.observations
        )
        plan = replace(self.plan, tasks=(replace(task, observations=observations),))
        case = self.spec.to_dict()["cases"][0]
        case["actions"] = [
            {"id": "copy", "action": {"type": "fill", "target": "entry", "value_from": "parcel"}},
        ]
        spec = BrowserPolicySpec.from_dict(
            {**self.spec.to_dict(), "plan_id": plan.id, "cases": [case]}, plan=plan
        )
        provider = _LocalProvider(lambda request: _response(request, "copy"))
        evidence = run_browser_policy(self.dataset, plan, spec, provider)
        outcome = evidence.run.outcomes[0]
        self.assertEqual(evidence.stops, (("put-toggle", "missing_action_value"),))
        self.assertEqual(outcome.completed_actions, 0)
        self.assertIsNone(outcome.episode.steps[0].decision)
        self.assertEqual(len(provider.requests), 1)
        self.assertIsNone(evidence.calls[0].request.to_dict()["observations"][1]["value"])
        self.assertTrue(replay_browser_policy(evidence, rerun=True)["rerun"]["equal"])

    def test_portable_assets_require_bounded_canonical_bytes_and_unique_paths(self):
        evidence = run_browser_policy(self.dataset, self.plan, self.spec, self.provider)
        with tempfile.TemporaryDirectory() as directory:
            original, changed = Path(directory) / "original.json", Path(directory) / "changed.json"
            evidence.save(original)
            template = original.read_bytes()
            for encoded, reason in (
                ({}, "encoded byte budget"),
                ("!!==", "not valid base64"),
                ("AB==", "not canonical base64"),
            ):
                bundle = json.loads(template)
                bundle["assets"][next(iter(bundle["assets"]))] = encoded
                changed.write_text(json.dumps(bundle), encoding="ascii")
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    BrowserPolicyEvidence.load(changed)

            for mutate, reason in (
                (
                    lambda plan: plan["fixtures"].append(plan["fixtures"][0]),
                    "duplicate fixture paths",
                ),
                (lambda plan: plan["fixtures"].reverse(), "plan or dataset is not canonical"),
            ):
                bundle = json.loads(template)
                mutate(bundle["plan"])
                changed.write_text(json.dumps(bundle), encoding="ascii")
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    BrowserPolicyEvidence.load(changed)
            with patch("webagentbench.browser_policy._MAX_TOTAL_BYTES", 1):
                with self.assertRaisesRegex(ValueError, "decoded byte budget"):
                    BrowserPolicyEvidence.load(original)

    def test_failed_save_keeps_previous_evidence_and_removes_staging_file(self):
        evidence = run_browser_policy(self.dataset, self.plan, self.spec, self.provider)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "evidence.json"
            evidence.save(destination)
            before = destination.read_bytes()

            with patch("webagentbench.browser_policy._MAX_BUNDLE_BYTES", len(before) - 1):
                with self.assertRaisesRegex(ValueError, "exceeds its byte budget"):
                    evidence.save(destination)
            with patch(
                "webagentbench.browser_policy.Path.replace",
                side_effect=PermissionError("destination denied"),
            ):
                with self.assertRaisesRegex(PermissionError, "destination denied"):
                    evidence.save(destination)
            with self.assertRaises(FileNotFoundError):
                evidence.save(root / "missing-parent" / "evidence.json")
            self.assertEqual(destination.read_bytes(), before)
            self.assertEqual(list(root.iterdir()), [destination])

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


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "Chromium fixture test")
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
