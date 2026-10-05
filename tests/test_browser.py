import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from webagentbench import (
    BenchmarkDataset,
    BrowserPlan,
    RecordedPredictions,
    evaluate_predictions,
    run_browser_benchmark,
)
from webagentbench.browser import _ORIGIN, _local_routes
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"


def _file(root, name, contents):
    path = root / name
    path.write_text(contents, encoding="utf-8")
    return {"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _write_plan(root, dataset, fixtures, tasks):
    manifest = {
        "schema_version": 1,
        "dataset_id": dataset.id,
        "fixtures": fixtures,
        "tasks": tasks,
    }
    path = root / "plan.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def _task(case_id, *, actions=(), observation="text", target="result"):
    return {
        "id": case_id,
        "page": "page.html",
        "actions": list(actions),
        "observation": {"type": observation, "target": target},
    }


def _dataset(*cases):
    return BenchmarkDataset.from_dict(
        {
            "schema_version": 1,
            "name": "local",
            "cases": [{"id": case, "expected": expected} for case, expected in cases],
        }
    )


class BrowserPlanTests(unittest.TestCase):
    def test_packaged_example_is_bound_to_dataset_and_file_hashes(self):
        dataset = BenchmarkDataset.load(EXAMPLE / "dataset.json")
        plan = BrowserPlan.load(EXAMPLE / "plan.json")
        self.assertEqual(plan.dataset_id, dataset.id)
        plan.require_dataset(dataset)
        self.assertEqual(len(plan.tasks), 4)
        self.assertEqual(len(plan.fixtures), 3)

    def test_plan_identity_is_canonical_except_for_action_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = _dataset(("a", "text"), ("b", "text"))
            fixtures = [
                _file(root, "page.html", "page"),
                _file(root, "page.js", "script"),
            ]
            actions = [
                {"type": "click", "target": "start"},
                {"type": "click", "target": "finish"},
            ]
            tasks = [_task("a", actions=actions), _task("b")]
            original = BrowserPlan.load(_write_plan(root, dataset, fixtures, tasks))
            reordered = BrowserPlan.load(_write_plan(root, dataset, fixtures[::-1], tasks[::-1]))
            changed = BrowserPlan.load(
                _write_plan(
                    root,
                    dataset,
                    fixtures,
                    [_task("a", actions=actions[::-1]), tasks[1]],
                )
            )
            self.assertEqual(original.id, reordered.id)
            self.assertNotEqual(original.id, changed.id)

    def test_snapshot_stays_stable_and_changed_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = _file(root, "page.html", "initial")
            path = _write_plan(root, _dataset(("a", "text")), [fixture], [_task("a")])
            stored = BrowserPlan.load(path)
            _file(root, "page.html", "updated")
            self.assertEqual(stored.fixtures[0].body, b"initial")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                BrowserPlan.load(path)

    def test_authoring_rebuilds_the_pinned_episode_plan_in_canonical_order(self):
        root = EXAMPLE.parent / "browsergym"
        dataset = BenchmarkDataset.load(root / "dataset.json")
        recorded = BrowserPlan.load(root / "plan.json")
        paths = [fixture.path for fixture in reversed(recorded.fixtures)]
        tasks = [task.to_dict() for task in reversed(recorded.tasks)]
        rebuilt = BrowserPlan.from_fixtures(dataset, root, paths, tasks)
        self.assertEqual(rebuilt.id, recorded.id)
        self.assertEqual(rebuilt, recorded)

    def test_authoring_a_changed_fixture_yields_a_new_plan_with_its_own_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = _dataset(("a", "text"))
            _file(root, "page.html", "first result")
            original = BrowserPlan.from_fixtures(
                dataset, root, ("page.html",), [_task("a")], schema_version=1
            )
            manifest = root / "authored.json"
            manifest.write_text(json.dumps(original.to_dict()), encoding="utf-8")
            self.assertEqual(BrowserPlan.load(manifest), original)
            _file(root, "page.html", "new result")
            updated = BrowserPlan.from_fixtures(
                dataset, root, ("page.html",), [_task("a")], schema_version=1
            )
            self.assertNotEqual(original.id, updated.id)
            self.assertEqual(original.fixtures[0].body, b"first result")
            self.assertEqual(updated.fixtures[0].body, b"new result")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                BrowserPlan.load(manifest)

    def test_authoring_checks_case_ids_fixture_roots_and_capture_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root = parent / "fixtures"
            root.mkdir()
            dataset = _dataset(("a", "text"))
            _file(root, "page.html", "page")
            _file(root, "page.js", "code")
            _file(parent, "outside.html", "other page")
            (root / "linked.html").symlink_to(parent / "outside.html")
            failures = (
                (("page.html",), [_task("unknown")], "unknown case"),
                (("page.js",), [_task("a")], "declared HTML fixture"),
                (("page.html", "page.html"), [_task("a")], "Duplicate fixture path"),
                (("../outside.html",), [_task("a")], "relative path"),
                (("linked.html",), [_task("a")], "inside the fixture directory"),
                ((), [_task("a")], "fixture paths"),
            )
            for paths, tasks, message in failures:
                with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, message):
                    BrowserPlan.from_fixtures(dataset, root, paths, tasks, schema_version=1)
            with (
                patch("webagentbench.browser._MAX_TOTAL_BYTES", 6),
                self.assertRaisesRegex(ValueError, "6-byte limit"),
            ):
                BrowserPlan.from_fixtures(
                    dataset, root, ("page.html", "page.js"), [_task("a")], schema_version=1
                )

    def test_fixture_paths_cannot_reference_other_origins_or_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture_root = root / "fixtures"
            fixture_root.mkdir()
            fixture = _file(root, "page.html", "text")
            (fixture_root / "page.html").symlink_to(root / "page.html")
            dataset = _dataset(("a", "text"))
            for reference in (
                "https://unused.invalid/index.html",
                "../page.html",
                "%2e%2e/page.html",
                "page.html",
            ):
                with self.subTest(reference=reference):
                    path = _write_plan(
                        root, dataset, [{**fixture, "path": reference}], [_task("a")]
                    )
                    with self.assertRaisesRegex(ValueError, "relative path|inside the fixture"):
                        BrowserPlan.load(path, fixture_root=fixture_root)

    def test_rejects_other_action_types_selectors_and_excess_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = _dataset(("a", "text"))
            fixture = _file(root, "page.html", "text")
            rejected = (
                [{"type": "script", "target": "result"}],
                [{"type": "click", "target": "a[href]"}],
                [{"type": "click", "target": "result", "value": "extra"}],
                [{"type": "fill", "target": "result", "value": True}],
                [{"type": "click", "target": "result"}] * 33,
            )
            for actions in rejected:
                with self.subTest(actions=actions[:1]):
                    path = _write_plan(root, dataset, [fixture], [_task("a", actions=actions)])
                    with self.assertRaises(ValueError):
                        BrowserPlan.load(path)

    def test_run_rejects_wrong_dataset_and_unknown_cases_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = _dataset(("a", "text"))
            fixture = _file(root, "page.html", "text")
            plan = BrowserPlan.load(_write_plan(root, dataset, [fixture], [_task("unknown")]))
            with self.assertRaisesRegex(ValueError, "dataset_id does not match"):
                run_browser_benchmark(_dataset(("a", "different")), plan)
            with self.assertRaisesRegex(ValueError, "unknown case 'unknown'"):
                run_browser_benchmark(dataset, plan)

    def test_routes_allow_exact_local_fixture_get_with_matching_resource_type(self):
        plan = BrowserPlan.load(EXAMPLE / "plan.json")
        fixtures = {f"{_ORIGIN}/{fixture.path}": fixture for fixture in plan.fixtures}
        context = Mock()
        _local_routes(context, fixtures)
        serve = context.route.call_args.args[1]
        valid_url = f"{_ORIGIN}/pages/order.html"
        for url, method, kind in (
            ("https://unused.invalid/pages/order.html", "GET", "document"),
            (f"{valid_url}?query=1", "GET", "document"),
            (valid_url, "POST", "document"),
            (valid_url, "GET", "script"),
        ):
            with self.subTest(url=url, method=method, kind=kind):
                route = Mock(request=SimpleNamespace(url=url, method=method, resource_type=kind))
                serve(route)
                route.abort.assert_called_once_with()
                route.fulfill.assert_not_called()
        route = Mock(request=SimpleNamespace(url=valid_url, method="GET", resource_type="document"))
        serve(route)
        route.abort.assert_not_called()
        self.assertEqual(route.fulfill.call_args.kwargs["body"], fixtures[valid_url].body)
        self.assertEqual(route.fulfill.call_args.kwargs["status"], 200)
        websocket = Mock()
        context.route_web_socket.call_args.args[1](websocket)
        websocket.close.assert_called_once_with()


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1",
    "Chromium integration tests are opt-in",
)
class ChromiumTests(unittest.TestCase):
    def test_example_runs_and_replays_as_a_standard_prediction_artifact(self):
        dataset = BenchmarkDataset.load(EXAMPLE / "dataset.json")
        plan = BrowserPlan.load(EXAMPLE / "plan.json")
        first = run_browser_benchmark(dataset, plan)
        second = run_browser_benchmark(dataset, plan)
        trace = first.to_dict()
        self.assertEqual(trace, second.to_dict())
        self.assertEqual(trace["plan_id"], plan.id)
        self.assertEqual(
            {row.case_id: row.value for row in first.outcomes},
            {
                "calculated-total": 38,
                "document-navigation": "Receipt preview",
                "reference-field-value": "REF-001",
                "retention-setting": 0,
            },
        )
        self.assertEqual(first.outcomes[1].page, "pages/receipt.html")
        prediction = RecordedPredictions.from_dict(trace["predictions"])
        self.assertEqual(prediction.id, trace["prediction_id"])
        report = evaluate_predictions(dataset, prediction, require_complete=True)
        self.assertEqual(report["metrics"]["passed"], 4)
        run_id = trace.pop("run_id")
        self.assertEqual(fingerprint(trace), run_id)

    def test_context_isolation_and_failure_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixtures = [
                _file(
                    root,
                    "page.html",
                    """
                    <!doctype html><meta charset="utf-8"><script src="page.js" defer></script>
                    <p data-testid="result">initial</p><button data-testid="change">Change value</button>
                """,
                ),
                _file(
                    root,
                    "page.js",
                    """
                    const output = document.querySelector("[data-testid='result']");
                    output.textContent = localStorage.getItem("value") ?? "initial";
                    document.querySelector("[data-testid='change']").onclick = () => {
                        localStorage.setItem("value", "changed");
                        output.textContent = "changed";
                    };
                """,
                ),
            ]
            dataset = _dataset(
                ("a-modify", "changed"),
                ("b-fresh", "initial"),
                ("c-bad", 0),
                ("d-timeout", "initial"),
                ("e-after", "initial"),
            )
            tasks = [
                _task("a-modify", actions=[{"type": "click", "target": "change"}]),
                _task("b-fresh"),
                _task("c-bad", observation="number"),
                _task("d-timeout", actions=[{"type": "click", "target": "missing"}]),
                _task("e-after"),
            ]
            plan = BrowserPlan.load(_write_plan(root, dataset, fixtures, tasks))
            run = run_browser_benchmark(dataset, plan, timeout_ms=1500)
            values = {outcome.case_id: outcome.value for outcome in run.outcomes}
            self.assertEqual(
                values,
                {
                    "a-modify": "changed",
                    "b-fresh": "initial",
                    "c-bad": None,
                    "d-timeout": None,
                    "e-after": "initial",
                },
            )
            self.assertEqual(run.outcomes[2].error, "invalid_number")
            self.assertEqual(run.outcomes[2].stage, "observation")
            self.assertEqual(run.outcomes[3].error, "timeout")
            self.assertEqual(run.outcomes[3].stage, "action")
            self.assertEqual(run.outcomes[3].completed_actions, 0)
            self.assertEqual(
                evaluate_predictions(dataset, run.predictions)["metrics"]["abstained"],
                2,
            )

    def test_unlisted_document_is_never_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = _file(
                root,
                "page.html",
                """
                <!doctype html><meta charset="utf-8">
                <a href="unlisted.html" data-testid="next">Open</a>
            """,
            )
            _file(root, "unlisted.html", '<p data-testid="result">unlisted</p>')
            dataset = _dataset(("a", "unlisted"))
            plan = BrowserPlan.load(
                _write_plan(
                    root,
                    dataset,
                    [fixture],
                    [_task("a", actions=[{"type": "click", "target": "next"}])],
                )
            )
            result = run_browser_benchmark(dataset, plan, timeout_ms=1500).outcomes[0]
            self.assertIsNone(result.value)
            self.assertIsNotNone(result.error)
            self.assertEqual(result.page, "page.html")
