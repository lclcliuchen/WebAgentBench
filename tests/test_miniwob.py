import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from webagentbench import MiniWoBAction, MiniWoBSuite, replay_miniwob, run_miniwob
from webagentbench.cli import main
from webagentbench.miniwob import (
    _FIXED_DEPENDENCIES,
    _ORIGIN,
    TASKS,
    _choose_action,
    _episode_summary,
    _Frame,
    _load_fixtures,
    _report,
    _route_fixtures,
)
from webagentbench.model import fingerprint

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "miniwob" / "suite.json"
OBSERVATION_EXAMPLE = EXAMPLE.with_name("observation-suite.json")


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


def _sample_trace(*cases):
    suite = _suite(*(cases or (_case(),)))
    initial = {
        "labels": ["Keep", "Discard"],
        "checked": [],
        "value": None,
        "reward": 0.0,
        "raw_reward": 0.0,
        "terminated": False,
    }
    after = {**initial, "reward": 1.0, "raw_reward": 1.0, "terminated": True}
    episodes = [
        _episode_summary(
            case,
            'Click on the "Keep" button.',
            initial,
            [{"action": {"type": "click", "label": "Keep"}, "after": after}],
            "terminated",
        )
        for case in suite.cases
    ]
    runtime = {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}
    return suite, _report(suite, runtime, episodes)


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

    def test_rules_are_ordered_roundtripped_and_check_actual_checkbox_state(self):
        check = {"type": "check", "label": "Tea"}
        submit = {"type": "submit"}
        rules = [
            {
                "when": [{"type": "checked", "label": "Tea", "state": False}],
                "action": check,
            },
            {
                "when": [{"type": "label", "label": "Tea"}],
                "action": submit,
            },
        ]
        case = _case(task="click-checkboxes", policy={"type": "rules", "rules": rules})
        suite = _suite(case)
        self.assertEqual(MiniWoBSuite.from_dict(suite.to_dict()).id, suite.id)
        reversed_case = {**case, "policy": {"type": "rules", "rules": rules[::-1]}}
        self.assertNotEqual(_suite(reversed_case).id, suite.id)
        for checked, expected in ((False, check), (True, submit)):
            frame = _Frame(("Tea",), (checked,), None, 0, 0, False)
            self.assertEqual(_choose_action(suite.cases[0], "", frame, []).to_dict(), expected)

    def test_rule_validation_rejects_undeclared_observations_and_actions(self):
        action = {"type": "click", "label": "Keep"}
        for condition in (
            {"type": "checked", "label": "Keep", "state": True},
            {"type": "label", "label": "Keep", "selector": "button"},
            {"type": "context", "text": "unobserved"},
            {"type": "step", "index": True},
        ):
            with self.subTest(condition=condition), self.assertRaises(ValueError):
                _suite(
                    _case(
                        policy={"type": "rules", "rules": [{"when": [condition], "action": action}]}
                    )
                )
        for rules in (
            [{"when": [], "action": action}] * 2,
            [{"when": [], "action": {"type": "fill", "text": "outside field"}}],
        ):
            with self.assertRaises(ValueError):
                _suite(_case(policy={"type": "rules", "rules": rules}))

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

    def test_case_replay_verifies_the_source_then_reruns_only_the_selected_contract(self):
        suite, trace = _sample_trace(_case(), _case(id="other", seed=73))
        receipt = replay_miniwob(suite, trace, case_id="other")
        self.assertEqual(receipt["source_run_id"], trace["run_id"])
        self.assertEqual(receipt["episode"], trace["episodes"][1])
        self.assertEqual(receipt["episodes"], 1)
        self.assertNotEqual(receipt["run_id"], trace["run_id"])
        self.assertNotEqual(receipt["suite_id"], suite.id)
        with self.assertRaisesRegex(ValueError, "has no case 'unlisted'"):
            replay_miniwob(suite, trace, case_id="unlisted")
        _, targeted = _sample_trace(_case(id="other", seed=73))
        with patch("webagentbench.miniwob.run_miniwob", return_value=targeted) as run:
            repeated = replay_miniwob(
                suite, trace, case_id="other", rerun=True, assets=Path("html")
            )
        self.assertEqual(repeated, receipt | {"rerun": True})
        target, assets = run.call_args.args
        self.assertEqual(assets, Path("html"))
        self.assertEqual(target.cases, suite.cases[1:])

    def test_case_replay_rejects_invalid_evidence_in_an_unselected_episode(self):
        suite, trace = _sample_trace(_case(), _case(id="other", seed=73))
        trace["episodes"][0]["steps"][0]["action"]["label"] = "Discard"
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "differs from the policy"):
            replay_miniwob(suite, trace, case_id="other")

    def test_partial_replay_retains_planned_scope_under_case_selection(self):
        planned = _suite(_case(), _case(id="other", seed=73), _case(id="pending", seed=108))
        observed, trace = _sample_trace(_case(), _case(id="other", seed=73))
        with self.assertRaisesRegex(ValueError, "one result per suite case"):
            replay_miniwob(planned, trace)
        receipt = replay_miniwob(planned, trace, allow_partial=True)
        self.assertEqual(receipt["suite_id"], observed.id)
        self.assertEqual(receipt["planned_suite_id"], planned.id)
        self.assertEqual(receipt["run_id"], trace["run_id"])
        self.assertEqual((receipt["planned_episodes"], receipt["recorded_episodes"]), (3, 2))
        one = replay_miniwob(planned, trace, allow_partial=True, case_id="other")
        self.assertEqual(
            (one["planned_episodes"], one["recorded_episodes"], one["episodes"]), (3, 2, 1)
        )
        self.assertEqual(one["source_run_id"], trace["run_id"])
        with self.assertRaisesRegex(ValueError, "has no case 'pending'"):
            replay_miniwob(planned, trace, allow_partial=True, case_id="pending")

    def test_partial_replay_requires_original_case_contracts_and_fixture_identities(self):
        _, trace = _sample_trace(_case(id="other", seed=73))
        wrong_seed = _suite(_case(), _case(id="other", seed=74))
        with self.assertRaisesRegex(ValueError, "case identity"):
            replay_miniwob(wrong_seed, trace, allow_partial=True)
        compatible = _suite(_case(), _case(id="other", seed=73))
        trace["assets"].pop("miniwob/click-button.html")
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "asset identities"):
            replay_miniwob(compatible, trace, allow_partial=True)

    def test_case_replay_cli_displays_one_verified_episode_from_the_source(self):
        suite, trace = _sample_trace(_case(), _case(id="other", seed=73))
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            manifest, archive = root / "suite.json", root / "trace.json"
            manifest.write_text(json.dumps(suite.to_dict()), encoding="utf-8")
            archive.write_text(json.dumps(trace), encoding="utf-8")
            with redirect_stdout(StringIO()) as stream:
                main(
                    ["benchmark", "miniwob-replay", str(manifest), str(archive), "--case", "other"]
                )
        receipt = json.loads(stream.getvalue())
        self.assertEqual(receipt, replay_miniwob(suite, trace, case_id="other"))

    def test_rule_replay_recomputes_branch_after_each_observation(self):
        manifest = MiniWoBSuite.load(OBSERVATION_EXAMPLE).to_dict()
        case = next(item for item in manifest["cases"] if item["id"] == "choose")
        suite = _suite(case)
        initial = {
            "labels": ["Croatia", "Other"],
            "checked": [],
            "value": "Other",
            "reward": 0.0,
            "raw_reward": 0.0,
            "terminated": False,
        }
        observed = {**initial, "value": "Croatia"}
        after = {**observed, "reward": 1.0, "raw_reward": 1.0, "terminated": True}
        episode = _episode_summary(
            suite.cases[0],
            "Select Croatia from the list and click Submit.",
            initial,
            [
                {"action": {"type": "select", "label": "Croatia"}, "after": observed},
                {"action": {"type": "submit"}, "after": after},
            ],
            "terminated",
        )
        trace = _report(
            suite, {**_FIXED_DEPENDENCIES, "numpy": "2.5.5", "chromium": "160.0.8195.19"}, [episode]
        )
        self.assertEqual(replay_miniwob(suite, trace)["successes"], 1)
        episode["initial"]["value"] = "Croatia"
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "differs from the policy"):
            replay_miniwob(suite, trace)

    def test_context_and_dynamic_controls_only_apply_to_supported_tasks(self):
        suite, trace = _sample_trace()
        trace["episodes"][0]["initial"]["context"] = ["unobserved text"]
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "MiniWoB frame"):
            replay_miniwob(suite, trace)
        self.assertEqual(TASKS["read-table"].context_size, 10)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_MINIWOB_ASSETS"), "pinned MiniWoB asset root is opt-in"
)
class OfficialMiniWoBTests(unittest.TestCase):
    def test_actual_six_tasks_record_success_terminal_failure_and_budget(self):
        suite = MiniWoBSuite.load(EXAMPLE)
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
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
                    "webagentbench",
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

    def test_observation_suite_matches_official_rewards_and_live_replay(self):
        suite = MiniWoBSuite.load(OBSERVATION_EXAMPLE)
        assets = Path(os.environ["WEBAGENTBENCH_MINIWOB_ASSETS"])
        trace = run_miniwob(suite, assets)
        self.assertEqual(trace["metrics"]["successes"], 7)
        self.assertEqual(trace["metrics"]["terminated"], 8)
        self.assertEqual(trace["metrics"]["truncated"], 1)
        by_id = {item["id"]: item for item in trace["episodes"]}
        self.assertEqual(by_id["arithmetic-failure"]["raw_reward"], -1.0)
        self.assertEqual(by_id["no-matching-rule"]["reason"], "actions_exhausted")
        self.assertEqual(by_id["no-matching-rule"]["steps"], [])

        revealed = by_id["tabs-reveal"]
        self.assertNotIn("dignissim", revealed["initial"]["labels"])
        self.assertIn("dignissim", revealed["steps"][0]["after"]["labels"])
        self.assertEqual(
            [step["action"]["label"] for step in revealed["steps"]], ["Tab #2", "dignissim"]
        )
        direct = by_id["tabs-direct"]
        self.assertEqual([step["action"]["label"] for step in direct["steps"]], ["tortor"])
        table = by_id["table"]
        self.assertIn("Male", table["initial"]["context"])
        self.assertEqual(table["steps"][0]["action"], {"type": "fill", "text": "Male"})
        self.assertEqual(
            replay_miniwob(suite, trace, assets=assets, rerun=True)["run_id"], trace["run_id"]
        )

        table["steps"][0]["after"]["context"][0] = "unobserved text"
        _rehash(trace)
        with self.assertRaisesRegex(ValueError, "visible context changed"):
            replay_miniwob(suite, trace)
