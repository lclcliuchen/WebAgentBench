import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browser_policy_http import _answer, _choice, _json, _reply, _server
from test_browsergym import _FIXTURE
from test_browsergym_policy import _policy_suite

from webagentbench import (
    BrowserGymModelRun,
    BrowserGymSuite,
    BrowserGymTrace,
    BrowserPolicyHTTPError,
    HTTPBrowserPolicyProvider,
    replay_browsergym_model,
    run_browsergym_model,
)
from webagentbench.browsergym_runtime import _environment_type
from webagentbench.cli import main
from webagentbench.model import fingerprint


def _inputs():
    dataset, plan, suite = _policy_suite()
    data = suite.to_dict()
    names = {"heldout-stock-script", "heldout-routing-script", "unavailable-policy-control"}
    data["cases"] = [case for case in data["cases"] if case["id"] in names]
    return dataset, plan, BrowserGymSuite.from_dict(data)


def _model(handler, request):
    values = {row["name"]: row["value"] for row in request["observations"]}
    if request["case_id"] == "unavailable-policy-control":
        action = None
    elif request["case_id"] == "heldout-stock-script":
        action = "add" if values["dom.count"] < values["dom.requested"] else "record"
    else:
        action = (f"select-{values['dom.requested']}", "confirm", "send")[request["step"]]
    response = {
        **_answer(json.dumps(_choice(request, action))),
        "usage": {
            "prompt_tokens": 20,
            "completion_tokens": 2,
            "total_tokens": 22,
        },
    }
    data = _json(response)
    _reply(handler, data, length=len(data))


def _forge(path, target, change):
    data = json.loads(path.read_bytes())
    model = data["model"]
    change(model)
    model.pop("model_run_id")
    model["model_run_id"] = fingerprint(model)
    target.write_text(json.dumps(data), encoding="utf-8")


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymModelTests(unittest.TestCase):
    def test_checkpoint_replays_accepted_visual_decisions_without_duplicate_requests(self):
        dataset, plan, suite = _inputs()
        checkpoint = Path(self.enterContext(tempfile.TemporaryDirectory())) / "decisions.sqlite"
        interrupted = True
        replies = 0

        def model(handler, request):
            nonlocal replies
            if interrupted and replies == 4:
                _reply(handler, b"", status=503, length=0)
            else:
                _model(handler, request)
                replies += 1

        with _server(model) as (endpoint, attempts):
            with self.assertRaises(BrowserPolicyHTTPError):
                run_browsergym_model(
                    dataset,
                    plan,
                    suite,
                    HTTPBrowserPolicyProvider(endpoint, "sealed-model"),
                    visual=True,
                    record_usage=True,
                    checkpoint=checkpoint,
                )
            self.assertEqual(len(attempts), 5)
            interrupted = False
            resumed = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "sealed-model"),
                visual=True,
                record_usage=True,
                checkpoint=checkpoint,
            )
            retried = [
                json.loads(body["messages"][1]["content"][0]["text"]) for _, _, body in attempts[5:]
            ]
            self.assertEqual(retried, [call.request.to_dict() for call in resumed.calls[4:]])
            self.assertEqual(len(retried), 4)
            complete = run_browsergym_model(
                dataset,
                plan,
                suite,
                HTTPBrowserPolicyProvider(endpoint, "sealed-model"),
                visual=True,
                record_usage=True,
            )
        self.assertEqual(resumed.to_dict(), complete.to_dict())
        self.assertEqual(resumed.summary()["usage"]["reported_total_tokens"], 176)
        self.assertTrue(replay_browsergym_model(resumed, rerun=True)["rerun"]["equal"])
        self.assertNotIn(endpoint.encode("ascii"), checkpoint.read_bytes())
        self.assertNotIn(b"image_url", checkpoint.read_bytes())

    def test_real_visual_model_actions_and_abstention_are_exactly_replayable(self):
        dataset, plan, suite = _inputs()
        with _server(_model) as (endpoint, sent):
            model = HTTPBrowserPolicyProvider(endpoint, "sealed-model")
            evidence = run_browsergym_model(
                dataset, plan, suite, model, visual=True, record_usage=True
            )
        summary = evidence.summary()
        self.assertEqual(summary["grades"], {"abstained": 1, "passed": 2})
        self.assertEqual(summary["usage"]["reported_total_tokens"], 176)
        self.assertEqual(summary["model_calls"], 8)
        results = {row["id"]: row for row in summary["cases"]}
        self.assertEqual(results["heldout-stock-script"]["actions"], 4)
        self.assertEqual(results["heldout-routing-script"]["actions"], 3)
        self.assertEqual(results["unavailable-policy-control"]["stop"], "model_abstained")
        for exchange, (_, _, request) in zip(evidence.calls, sent, strict=True):
            message = request["messages"][1]["content"]
            self.assertEqual(json.loads(message[0]["text"]), exchange.request.to_dict())
            self.assertTrue(message[1]["image_url"]["url"].startswith("data:image/png;base64,"))
            self.assertEqual(
                exchange.request.image.png, evidence.trace.png(exchange.request.image.id)
            )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, packed, forged, compiled = (
                root / name for name in ("source", "packed", "forged", "compiled")
            )
            evidence.save(source)
            loaded = BrowserGymModelRun.load(source)
            loaded.save(packed)
            self.assertEqual(source.read_bytes(), packed.read_bytes())
            self.assertTrue(replay_browsergym_model(loaded, rerun=True)["rerun"]["equal"])
            with redirect_stdout(StringIO()):
                self.assertEqual(
                    main(["benchmark", "browsergym-model-export", str(source), str(compiled)]), 0
                )
            self.assertEqual(BrowserGymTrace.load(compiled).id, evidence.trace.id)
            for mutation, message in (
                (lambda row: row["calls"][0]["request"].update(step=1), "request differs"),
                (
                    lambda row: row["calls"][0]["response"].update(action_id="record"),
                    "differs from the executed action",
                ),
                (lambda row: row["settings"].update(max_calls=1), "inference record budget"),
                (
                    lambda row: row["stops"].update(
                        {"unavailable-policy-control": "case_call_budget"}
                    ),
                    "recomputed inference",
                ),
            ):
                with self.subTest(message=message):
                    _forge(source, forged, mutation)
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserGymModelRun.load(forged)

    def test_cli_budgets_allow_no_action_cases_without_extra_requests(self):
        dataset, plan, suite = _inputs()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, path = root / "suite", root / "run"
            source.write_text(json.dumps(suite.to_dict()), encoding="utf-8")
            with _server(_model) as (endpoint, sent), redirect_stdout(StringIO()) as stdout:
                self.assertEqual(
                    main(
                        [
                            "benchmark",
                            "browsergym-model-http",
                            str(_FIXTURE / "dataset.json"),
                            str(_FIXTURE / "plan.json"),
                            str(source),
                            str(path),
                            "--endpoint",
                            endpoint,
                            "--model",
                            "limited-model",
                            "--max-calls",
                            "1",
                            "--max-case-calls",
                            "1",
                        ]
                    ),
                    0,
                )
            self.assertEqual(len(sent), 1)
            result = BrowserGymModelRun.load(path)
            self.assertEqual(result.trace.dataset.id, dataset.id)
            self.assertEqual(result.trace.plan.id, plan.id)
            self.assertEqual(json.loads(stdout.getvalue())["model_calls"], 1)
            self.assertEqual(
                list(dict(result.stops).values()),
                ["case_call_budget", "total_call_budget", "total_call_budget"],
            )
            self.assertEqual([len(case.script) for case in result.trace.suite.cases], [1, 0, 0])

    def test_live_drift_is_detected_before_the_action_can_execute(self):
        dataset, plan, suite = _inputs()
        kind = _environment_type()
        original = kind.observation
        pages = []
        actions = []

        def capture_page(environment, raw):
            pages.append(environment.page)
            return original(environment, raw)

        class StaleProvider:
            provider_id = "private-fixture"
            model_id = "known-stale"

            def predict(self, request):
                pages[-1].get_by_test_id("count").evaluate("element => element.textContent = '99'")
                return _choice(request.to_dict(), "add")

        inner = kind.step

        def step(environment, action):
            actions.append(action)
            return inner(environment, action)

        with (
            patch.object(kind, "observation", capture_page),
            patch.object(kind, "step", step),
            self.assertRaisesRegex(ValueError, "observation changed"),
        ):
            run_browsergym_model(dataset, plan, suite, StaleProvider())
        self.assertEqual(actions, [])

    def test_provider_cannot_select_undeclared_action_and_cli_retains_destination(self):
        def invalid(handler, request):
            data = _json(_answer(json.dumps(_choice(request, "undeclared-control"))))
            _reply(handler, data, length=len(data))

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "existing.json"
            path.write_bytes(b"previous artifact")
            with (
                _server(invalid) as (endpoint, sent),
                redirect_stderr(StringIO()) as stderr,
                self.assertRaises(SystemExit),
            ):
                main(
                    [
                        "benchmark",
                        "browsergym-model-http",
                        str(_FIXTURE / "dataset.json"),
                        str(_FIXTURE / "plan.json"),
                        str(_FIXTURE / "suite.json"),
                        str(path),
                        "--endpoint",
                        endpoint,
                        "--model",
                        "invalid-controller",
                    ]
                )
            self.assertIn("invalid typed decision", stderr.getvalue())
            self.assertEqual(len(sent), 1)
            self.assertEqual(path.read_bytes(), b"previous artifact")
