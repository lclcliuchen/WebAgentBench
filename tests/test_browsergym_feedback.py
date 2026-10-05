import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _FIXTURE, _cutoff_trace, _inputs

from webagentbench import (
    BrowserGymFeedback,
    BrowserGymFeedbackRun,
    BrowserGymSuite,
    BrowserGymTrace,
    browsergym_review,
    replay_browsergym_feedback,
    run_browsergym_feedback,
    run_browsergym_suite,
)
from webagentbench.browsergym_runtime import _act
from webagentbench.cli import main
from webagentbench.model import fingerprint


def _label(source, case_id, step, action, continuation=()):
    item = browsergym_review(source, case_id=case_id, step=step)["cases"][0]["decisions"][0]
    return {
        **item["label_template"],
        "alternative_action": action,
        "rationale": "Use the observed task state to choose the next action.",
        "continuation": list(continuation),
    }


def _feedback(source, *labels):
    return {
        "schema_version": 1,
        "source_trace_id": source.id,
        "source_suite_id": source.suite.id,
        "labels": list(labels),
    }


class BrowserGymFeedbackTests(unittest.TestCase):
    def test_review_extracts_exact_preceding_observation_and_verified_png(self):
        source = _cutoff_trace()
        case_id = "stock-cutoff"
        report = browsergym_review(source, case_id=case_id, step=1)
        case = source.to_dict()["cases"][0]
        decision = report["cases"][0]["decisions"][0]
        self.assertEqual(decision["observation"], case["steps"][0]["observation"])
        self.assertEqual(
            decision["label_template"]["observation_id"], fingerprint(decision["observation"])
        )
        self.assertEqual(decision["label_template"]["original_action"], "add")
        self.assertEqual(decision["remaining_steps"], 1)
        with self.assertRaisesRegex(ValueError, "outside the source action or open stop"):
            browsergym_review(source, case_id=case_id, step=2)
        with self.assertRaisesRegex(ValueError, "requires a case ID"):
            browsergym_review(source, step=0)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path, png = root / "source.json", root / "review.png"
            source.save(path)
            command = [
                "benchmark",
                "browsergym-review",
                str(path),
                "--case",
                case_id,
                "--step",
                "1",
                "--png",
            ]
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main([*command, str(png)]), 0)
            self.assertEqual(json.loads(stdout.getvalue()), report)
            self.assertEqual(
                sha256(png.read_bytes()).hexdigest(), decision["observation"]["image_id"]
            )
            original = path.read_bytes()
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
                main([*command, str(path)])
            self.assertIn("output must differ", error.getvalue())
            self.assertEqual(path.read_bytes(), original)

    def test_invalid_or_stale_feedback_is_rejected_before_starting_the_browser(self):
        source = _cutoff_trace()
        valid = _label(source, "stock-cutoff", 1, "record")
        for changes, message in (
            ({"case_contract_id": "0" * 64}, "case/action contract is stale"),
            ({"observation_id": "0" * 64}, "observation or original action is stale"),
            ({"original_action": None}, "observation or original action is stale"),
            ({"alternative_action": "outside-actions"}, "undeclared action"),
            ({"continuation": ["add"]}, "exceeds the original case"),
            ({"step": 2}, "outside the source action or open stop"),
        ):
            feedback = BrowserGymFeedback.from_dict(_feedback(source, {**valid, **changes}))
            with (
                self.subTest(message=message),
                patch("webagentbench.browsergym_feedback._run_bound_suite") as runner,
            ):
                with self.assertRaisesRegex(ValueError, message):
                    run_browsergym_feedback(source, feedback)
                runner.assert_not_called()
        data = _feedback(source, valid)
        data["source_trace_id"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "source trace or suite is stale"):
            run_browsergym_feedback(source, BrowserGymFeedback.from_dict(data))
        for change, message in (
            ({"rationale": "line\nbreak"}, "printable text"),
            ({"alternative_action": "add"}, "choose an alternative action"),
            ({"step": True}, "feedback step"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                BrowserGymFeedback.from_dict(_feedback(source, {**valid, **change}))
        with self.assertRaisesRegex(ValueError, "unique case and step"):
            BrowserGymFeedback.from_dict(_feedback(source, valid, valid))


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymFeedbackChromiumTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dataset, plan, _ = _inputs()
        raw = BrowserGymSuite.load(_FIXTURE / "policy-suite.json").to_dict()
        cases = {"heldout-routing-script", "unavailable-policy-control"}
        raw["cases"] = [case for case in raw["cases"] if case["id"] in cases]
        cls.source = run_browsergym_suite(dataset, plan, BrowserGymSuite.from_dict(raw))

    def test_human_alternatives_correct_a_failed_route_and_an_open_stop(self):
        source = self.source
        labels = [
            _label(source, "heldout-routing-script", 1, "select-east", ["confirm", "send"]),
            _label(source, "unavailable-policy-control", 0, "select-east", ["confirm", "send"]),
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path, feedback_path, result_path, changed_path = (
                root / name
                for name in ("source.json", "labels.json", "result.json", "changed.json")
            )
            source.save(source_path)
            feedback_path.write_text(json.dumps(_feedback(source, *labels[::-1])), encoding="ascii")
            args = [
                "benchmark",
                "browsergym-feedback",
                str(source_path),
                str(feedback_path),
                str(result_path),
            ]
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main(args), 0)
            rendered = json.loads(stdout.getvalue())
            result = BrowserGymFeedbackRun.load(result_path, source=source)
            self.assertEqual(result.to_dict(), rendered)
            rows = {item["source_case_id"]: item for item in rendered["corrections"]}
            routed, rescued = rows["heldout-routing-script"], rows["unavailable-policy-control"]
            self.assertEqual((routed["source_final_reward"], routed["final_reward"]), (0.0, 1.0))
            self.assertEqual(
                (rescued["source_end"], rescued["source_final_reward"], rescued["final_reward"]),
                ("policy_no_match", None, 1.0),
            )
            self.assertEqual(
                [
                    [step["action"] for step in run["steps"]]
                    for run in result.corrected.to_dict()["cases"]
                ],
                [
                    ["select-west", "select-east", "confirm", "send"],
                    ["select-east", "confirm", "send"],
                ],
            )
            with redirect_stdout(StringIO()) as replay_output:
                self.assertEqual(
                    main(
                        [
                            "benchmark",
                            "browsergym-feedback-replay",
                            str(source_path),
                            str(result_path),
                            "--rerun",
                        ]
                    ),
                    0,
                )
            self.assertTrue(json.loads(replay_output.getvalue())["rerun"]["equal"])
            self.assertEqual(
                replay_browsergym_feedback(source, result)["feedback_run_id"], result.id
            )
            result.save(changed_path)
            self.assertEqual(result_path.read_bytes(), changed_path.read_bytes())
            altered = json.loads(result_path.read_bytes())
            receipt = altered["receipt"]
            receipt["corrections"][0]["rationale"] = "Changed rationale"
            receipt.pop("feedback_run_id")
            receipt["feedback_run_id"] = fingerprint(receipt)
            changed_path.write_text(json.dumps(altered), encoding="ascii")
            with self.assertRaisesRegex(ValueError, "receipt does not match"):
                BrowserGymFeedbackRun.load(changed_path, source=source)
            with self.assertRaisesRegex(ValueError, "source trace or suite is stale"):
                BrowserGymFeedbackRun.load(result_path, source=_cutoff_trace())

    def test_live_prefix_drift_stops_before_the_reviewer_action(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "changed-source.json"
            self.source.save(path)
            bundle = json.loads(path.read_bytes())
            trace = bundle["trace"]
            case = trace["cases"][0]
            accessibility = case["steps"][0]["observation"]["accessibility"]
            combo = next(item for item in accessibility if item["role"] == "combobox")
            combo["name"] = "Stale depot name"
            trace.pop("trace_id")
            trace["trace_id"] = fingerprint(trace)
            path.write_text(json.dumps(bundle), encoding="ascii")
            accepted = BrowserGymTrace.load(path)
            label = _label(
                accepted, "heldout-routing-script", 1, "select-east", ["confirm", "send"]
            )
            feedback = BrowserGymFeedback.from_dict(_feedback(accepted, label))
            executed = []

            def record(page, action, deadline):
                executed.append((action.kind, action.value))
                return _act(page, action, deadline)

            with patch("webagentbench.browsergym_runtime._act", side_effect=record):
                with self.assertRaisesRegex(ValueError, "diverged before the reviewed action"):
                    run_browsergym_feedback(accepted, feedback)
            self.assertEqual(executed, [("select", "west")])


if __name__ == "__main__":
    unittest.main()
