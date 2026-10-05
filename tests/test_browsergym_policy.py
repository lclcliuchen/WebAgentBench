import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

from test_browsergym import _FIXTURE, _cutoff_trace, _inputs

from webagentbench import (
    BrowserGymPolicy,
    BrowserGymSuite,
    BrowserGymTrace,
    replay_browsergym_trace,
    run_browsergym_suite,
)
from webagentbench.browsergym import _binding, _identity, _Images, _verify_trace
from webagentbench.cli import main
from webagentbench.model import fingerprint


def _rules(*rules):
    return {"schema_version": 1, "rules": list(rules)}


def _rule(action, *when):
    return {"when": list(when), "action": action}


def _dom(observation, op, **comparison):
    return {"source": "dom", "observation": observation, "op": op, **comparison}


def _ax(role, name, op="present"):
    return {"source": "accessibility", "role": role, "name": name, "op": op}


def _policy_suite():
    dataset, plan, _ = _inputs()
    suite = BrowserGymSuite.load(_FIXTURE / "policy-suite.json")
    return dataset, plan, suite


def _governed_cutoff():
    scripted = _cutoff_trace()
    source = scripted.to_dict()
    spec = scripted.suite.to_dict()
    case = spec["cases"][0]
    case.pop("script")
    case["policy"] = _rules(_rule("add", _dom("count", "lt", value_from="requested")))
    suite = BrowserGymSuite.from_dict(spec)
    suite.require_plan(scripted.plan)
    case = suite.cases[0]
    row = source["cases"][0]
    row.update(_binding(case))
    previous = row["reset"]
    for step in row["steps"]:
        step["decision"] = {"rule": 0, "observation_id": fingerprint(previous)}
        previous = step["observation"]
    report = _identity(scripted.dataset, scripted.plan, suite, source["runtime"], [row])
    images = _Images()
    image_id = row["reset"]["image_id"]
    images.add(image_id, scripted.png(image_id))
    return _verify_trace(scripted.dataset, scripted.plan, suite, report, images)


class BrowserGymPolicyTests(unittest.TestCase):
    def test_ordered_predicates_bind_to_typed_dom_and_exact_accessibility_names(self):
        _, plan, suite = _policy_suite()
        suite.require_plan(plan)
        task = next(task for task in plan.tasks if task.case_id == "stock")
        policy = BrowserGymPolicy.from_dict(
            _rules(
                _rule("add", _dom("count", "lt", value_from="requested")),
                _rule(
                    "record",
                    _dom("count", "eq", value_from="requested"),
                    _ax("button", "Record count"),
                ),
                _rule("inspect", _ax("button", "Record count", "missing")),
            )
        ).bind(task)
        ax = [{"role": "button", "name": "Record count"}]
        observed = {"values": {"requested": 3, "count": 2}, "accessibility": ax}
        first = policy.choose(observed)
        self.assertEqual((first.action, first.rule), ("add", 0))
        self.assertEqual(first.observation_id, fingerprint(observed))
        revised = {"values": {"requested": 3, "count": 3}, "accessibility": ax}
        self.assertEqual(policy.choose(revised).action, "record")
        self.assertEqual(policy.choose({**revised, "accessibility": []}).action, "inspect")
        self.assertIsNone(
            policy.choose({"values": {"requested": None, "count": 3}, "accessibility": ax})
        )
        first_match = BrowserGymPolicy.from_dict(
            _rules(_rule("inspect", _ax("button", "Record count")), _rule("alternate"))
        ).bind(task)
        self.assertEqual(first_match.choose(observed).action, "inspect")

    def test_policy_schema_rejects_out_of_scope_targets_and_mistyped_comparisons(self):
        _, plan, suite = _policy_suite()
        for mutate, message in (
            (lambda case: case.update(script=["add"]), "exactly one script or observation policy"),
            (
                lambda case: case["policy"].update(schema_version=True),
                "Unsupported BrowserGym observation policy",
            ),
            (
                lambda case: case["policy"].update(rules=[_rule("arbitrary")]),
                "undeclared action ID",
            ),
            (
                lambda case: case["policy"].update(rules=[_rule("add"), _rule("record")]),
                "must be the final rule",
            ),
            (
                lambda case: case["policy"].update(rules=[_rule("record", _ax("iframe", "Entry"))]),
                "recorded scope",
            ),
            (
                lambda case: case["policy"].update(
                    rules=[_rule("record", _ax("button", "Entry", "contains"))]
                ),
                "allow present or missing",
            ),
            (
                lambda case: case["policy"].update(
                    rules=[_rule("record", {"source": "css", "selector": "#other"})]
                ),
                "predicate source",
            ),
            (
                lambda case: case["policy"].update(
                    rules=[_rule("add", _dom("count", "lt", value=2, value_from="requested"))]
                ),
                "exactly one value or value_from",
            ),
            (
                lambda case: case["policy"].update(
                    rules=[_rule("add", _dom("count", "lt", value_from="undeclared"))]
                ),
                "undeclared observation",
            ),
            (
                lambda case: case["policy"].update(
                    rules=[_rule("add", _dom("count", "lt", value_from="state"))]
                ),
                "observations of the same type",
            ),
            (
                lambda case: case["policy"].update(
                    rules=[_rule("add", _dom("state", "lt", value="working"))]
                ),
                "Ordering requires a numeric observation",
            ),
        ):
            source = suite.to_dict()
            mutate(source["cases"][1])
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                BrowserGymSuite.from_dict(source).require_plan(plan)

    def test_archive_recomputes_policy_binding_rule_and_preceding_observation(self):
        trace = _governed_cutoff()
        source = trace.to_dict()["cases"][0]
        self.assertEqual(source["end"], "time_limit")
        self.assertEqual(source["steps"][-1]["decision"]["rule"], 0)
        with tempfile.TemporaryDirectory() as temp:
            original, forged = Path(temp) / "trace.json", Path(temp) / "forged.json"
            trace.save(original)
            self.assertEqual(BrowserGymTrace.load(original).id, trace.id)
            for tamper, message in (
                (lambda case: case.update(policy_id="0" * 64), "case identity"),
                (
                    lambda case: case["steps"][0]["decision"].update(rule=True),
                    "policy decision disagrees",
                ),
                (
                    lambda case: case["steps"][0]["decision"].update(observation_id="0" * 64),
                    "policy decision disagrees",
                ),
                (
                    lambda case: case["reset"]["accessibility"][0].update(name="Renamed"),
                    "policy decision disagrees",
                ),
                (
                    lambda case: case["steps"][0].update(action="record"),
                    "policy decision disagrees",
                ),
                (
                    lambda case: case.update(steps=case["steps"][:1], end="policy_no_match"),
                    "action is available",
                ),
            ):
                with self.subTest(message=message):
                    bundle = json.loads(original.read_bytes())
                    report = bundle["trace"]
                    tamper(report["cases"][0])
                    report.pop("trace_id")
                    report["trace_id"] = fingerprint(report)
                    forged.write_text(json.dumps(bundle), encoding="ascii")
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserGymTrace.load(forged)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymPolicyChromiumTests(unittest.TestCase):
    def test_heldout_stock_and_route_policies_beat_same_seed_scripts(self):
        dataset, plan, suite = _policy_suite()
        trace = run_browsergym_suite(dataset, plan, suite)
        cases = {case["id"]: case for case in trace.to_dict()["cases"]}
        for task, seed, expected, actions, last_flags in (
            ("stock", 73, 3, ["add", "add", "add", "record"], (True, True)),
            ("routing", 117, "east", ["select-east", "confirm", "send"], (True, False)),
        ):
            with self.subTest(task=task):
                script = cases[f"heldout-{task}-script"]
                policy = cases[f"heldout-{task}-policy"]
                self.assertEqual(script["seed"], seed)
                self.assertEqual(script["reset"], policy["reset"])
                self.assertEqual(policy["reset"]["values"]["requested"], expected)
                self.assertEqual(script["steps"][-1]["reward"], 0.0)
                self.assertEqual(script["steps"][-1]["observation"]["status"], "wrong_action")
                self.assertTrue(script["steps"][-1]["terminated"])
                self.assertEqual(policy["steps"][-1]["reward"], 1.0)
                self.assertEqual(
                    (policy["steps"][-1]["terminated"], policy["steps"][-1]["truncated"]),
                    last_flags,
                )
                self.assertEqual([step["action"] for step in policy["steps"]], actions)
                prior = policy["reset"]
                for step in policy["steps"]:
                    self.assertEqual(step["decision"]["observation_id"], fingerprint(prior))
                    prior = step["observation"]
        stopped = cases["unavailable-policy-control"]
        self.assertEqual(stopped["steps"], [])
        self.assertEqual(stopped["end"], "policy_no_match")
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "trace.json"
            trace.save(archive)
            restored = BrowserGymTrace.load(archive)
            self.assertTrue(replay_browsergym_trace(restored, rerun=True)["rerun"]["equal"])

    def test_missing_policy_target_times_out_and_preserves_existing_output(self):
        _, _, suite = _policy_suite()
        raw = suite.to_dict()
        case = raw["cases"][1]
        case["timeout_ms"] = 800
        case["actions"] = [
            {"id": "inspect", "action": {"type": "click", "target": "unavailable-button"}}
        ]
        case["policy"] = _rules(_rule("inspect"))
        raw["cases"] = [case]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            suite_path, output = root / "timeout.json", root / "evidence.json"
            suite_path.write_text(json.dumps(raw), encoding="ascii")
            output.write_bytes(b"existing-evidence")
            command = [
                "benchmark",
                "browsergym",
                str(_FIXTURE / "dataset.json"),
                str(_FIXTURE / "plan.json"),
                str(suite_path),
                str(output),
            ]
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as stopped:
                main(command)
            self.assertEqual(stopped.exception.code, 2)
            self.assertRegex(error.getvalue(), "deadline|timeout")
            self.assertEqual(output.read_bytes(), b"existing-evidence")


if __name__ == "__main__":
    unittest.main()
