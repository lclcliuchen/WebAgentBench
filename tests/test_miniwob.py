import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from agentlab import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from agentlab.miniwob import (
    _FIXED_DEPENDENCIES,
    _ORIGIN,
    _episode_summary,
    _load_fixtures,
    _report,
    _route_fixtures,
)
from agentlab.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "suite.json"


def _case(**changes):
    return {
        "id": "button",
        "task": "click-button",
        "seed": 42,
        "max_actions": 1,
        "timeout_ms": 5000,
        "policy": {"type": "script", "actions": [{"type": "click", "label": "Keep"}]},
        **changes,
    }


def _suite(*cases):
    return MiniWoBSuite.from_dict(
        {"schema_version": 1, "name": "MiniWoB test", "cases": list(cases)}
    )


def _sample_trace():
    suite = _suite(_case())
    initial = {
        "labels": ["Keep", "Discard"],
        "checked": [],
        "value": None,
        "reward": 0.0,
        "raw_reward": 0.0,
        "terminated": False,
    }
    after = {**initial, "reward": 1.0, "raw_reward": 1.0, "terminated": True}
    episode = _episode_summary(
        suite.cases[0],
        'Click on the "Keep" button.',
        initial,
        [{"action": {"type": "click", "label": "Keep"}, "after": after}],
        "terminated",
    )
    runtime = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}
    return suite, _report(suite, runtime, [episode])


def _rehash(trace):
    trace["run_id"] = fingerprint(
        {name: value for name, value in trace.items() if name != "run_id"}
    )


class MiniWoBTests(unittest.TestCase):
    def test_manifest_order_is_canonical_and_seed_is_identifying(self):
        first = _case()
        second = _case(id="second", seed=73)
        original = _suite(first, second)
        self.assertEqual(original.id, _suite(second, first).id)
        self.assertNotEqual(original.id, _suite(first, {**second, "seed": 74}).id)
        self.assertIn("miniwob/click-button.html", original.assets)
        self.assertNotIn("miniwob/click-option.html", original.assets)
        self.assertEqual(len(MiniWoBSuite.load(EXAMPLE).cases), 8)

    def test_invalid_task_seed_action_and_budget_are_rejected(self):
        for case in (
            _case(task="https://unused.invalid"),
            _case(task="../click-button"),
            _case(seed=2**32),
            _case(seed=True),
            _case(max_actions=33),
            _case(timeout_ms=0),
            _case(policy={"type": "script", "actions": [{"type": "submit"}]}),
            _case(
                policy={"type": "script", "actions": [{"type": "click", "selector": "#selector"}]}
            ),
            _case(policy={"type": "script", "actions": [{"type": "eval", "code": "0"}]}),
        ):
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    _suite(case)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            _suite(_case(), _case())

    def test_action_shapes_keep_text_and_labels_as_data(self):
        self.assertEqual(
            MiniWoBAction.from_dict({"type": "fill", "text": "name; item"}).to_dict(),
            {"type": "fill", "text": "name; item"},
        )
        with self.assertRaises(ValueError):
            MiniWoBAction.from_dict({"type": "click", "label": "", "text": "extra"})

    def test_assets_reject_changed_contents_and_outside_symlinks(self):
        suite = _suite(_case())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assets = root / "html"
            assets.mkdir()
            first = assets / next(iter(suite.assets))
            first.parent.mkdir()
            first.write_bytes(b"changed fixture")
            with self.assertRaisesRegex(ValueError, "checksum differs"):
                _load_fixtures(suite, assets)
            outside = root / "external.js"
            outside.write_bytes(b"fixture bytes")
            first.unlink()
            first.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "regular file inside"):
                _load_fixtures(suite, assets)

    def test_fixture_routes_accept_only_exact_get_and_resource_type(self):
        context = Mock()
        allowed = f"{_ORIGIN}/miniwob/click-button.html"
        _route_fixtures(context, {allowed: (b"page", "text/html", "document")})
        serve = context.route.call_args.args[1]
        for url, method, resource in (
            ("https://unused.invalid/index.html", "GET", "document"),
            (f"{allowed}?query=1", "GET", "document"),
            (allowed, "POST", "document"),
            (allowed, "GET", "script"),
        ):
            with self.subTest(url=url, method=method, resource=resource):
                route = Mock(
                    request=SimpleNamespace(url=url, method=method, resource_type=resource)
                )
                serve(route)
                route.abort.assert_called_once_with()
                route.fulfill.assert_not_called()
        route = Mock(request=SimpleNamespace(url=allowed, method="GET", resource_type="document"))
        serve(route)
        route.abort.assert_not_called()
        self.assertEqual(route.fulfill.call_args.kwargs["body"], b"page")
        self.assertIn(
            "connect-src 'none'",
            route.fulfill.call_args.kwargs["headers"]["Content-Security-Policy"],
        )

    def test_offline_replay_rejects_actions_and_raw_rewards_even_after_rehash(self):
        suite, trace = _sample_trace()
        self.assertEqual(replay_miniwob(suite, trace)["successes"], 1)
        tampered = copy.deepcopy(trace)
        tampered["episodes"][0]["steps"][0]["action"]["label"] = "Discard"
        _rehash(tampered)
        with self.assertRaisesRegex(ValueError, "differs from the policy"):
            replay_miniwob(suite, tampered)
        trace["episodes"][0]["steps"][0]["after"]["raw_reward"] = -1.0
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "reward or termination"):
            replay_miniwob(suite, trace)

    def test_offline_replay_rejects_an_actually_absent_control_and_bad_asset_identity(self):
        suite, trace = _sample_trace()
        tampered = copy.deepcopy(trace)
        tampered["episodes"][0]["initial"]["labels"] = ["Discard"]
        _rehash(tampered)
        with self.assertRaisesRegex(ValueError, "absent or ambiguous"):
            replay_miniwob(suite, tampered)
        trace["assets"].pop("miniwob/click-button.html")
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "asset identities"):
            replay_miniwob(suite, trace)


@unittest.skipUnless(
    os.environ.get("AGENTLAB_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialMiniWoBTests(unittest.TestCase):
    def test_actual_six_tasks_record_success_terminal_failure_and_budget(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["AGENTLAB_MINIWOB_ASSETS"])
        trace = run_miniwob(suite, assets)
        self.assertEqual(
            trace["metrics"],
            {
                "episodes": 8,
                "terminated": 7,
                "truncated": 1,
                "successes": 6,
                "success_rate": 0.75,
            },
        )
        by_id = {item["id"]: item for item in trace["episodes"]}
        self.assertEqual(len(by_id["sequence"]["steps"]), 2)
        self.assertEqual(by_id["sequence"]["reward"], 1.0)
        self.assertEqual(by_id["text-failure"]["raw_reward"], -1.0)
        self.assertTrue(by_id["text-failure"]["terminated"])
        self.assertEqual(by_id["sequence-budget"]["reason"], "step_limit")
        self.assertTrue(by_id["sequence-budget"]["truncated"])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "trace.json"
            output.write_text(json.dumps(trace), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agentlab",
                    "benchmark",
                    "miniwob-replay",
                    str(EXAMPLE),
                    str(output),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual(json.loads(result.stdout)["run_id"], trace["run_id"])
