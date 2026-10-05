import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browser_visual import _png
from test_browsergym import _FIXTURE, _inputs
from test_browsergym_feedback import _feedback, _label

from webagentbench import (
    BrowserGymFeedback,
    BrowserGymFeedbackRun,
    BrowserGymPolicyEvaluation,
    BrowserGymPolicyFit,
    BrowserGymPolicyFitSpec,
    BrowserGymSuite,
    BrowserPlan,
    evaluate_browsergym_policy_fit,
    run_browsergym_feedback,
    run_browsergym_suite,
)
from webagentbench.browsergym import _binding, _end, _identity, _Images, _verify_trace
from webagentbench.browsergym_feedback import _compile, _receipt
from webagentbench.browsergym_runtime import _VERSIONS
from webagentbench.browsergym_suite import _grade
from webagentbench.cli import main
from webagentbench.model import fingerprint, json_text


def _seal(dataset, plan, suite, *, include_seed=True):
    """Produce verifier-shaped traces using a small independent routing state machine."""
    images = _Images()
    png = _png(320, 200, (b"\0" + b"\x30\x20\x10" * 320) * 200)
    image = sha256(png).hexdigest()
    images.add(image, png)
    task = next(task for task in plan.tasks if task.case_id == "routing")
    rows = []
    for case in suite.cases:
        destination = "east" if case.seed % 2 else "west"
        values = {
            "requested": destination,
            "route": "",
            "checked": 0,
            "state": "working",
            "receipt": "pending",
        }
        heading = f"Source {case.seed}" if include_seed else "Source"

        def observe():
            return {
                "page": task.page,
                "values": dict(values),
                **_grade(task, values),
                "accessibility": [{"role": "heading", "name": heading}],
                "image_id": image,
            }

        reset = current = observe()
        policy = case.policy.bind(task) if case.policy is not None else None
        steps = []
        for index in range(case.max_steps if policy else len(case.script)):
            decision = None if policy is None else policy.choose(current)
            if policy is not None and decision is None:
                break
            action = case.script[index] if decision is None else decision.action
            if action in ("select-east", "select-west"):
                values["route"] = action.removeprefix("select-")
            elif action == "confirm":
                values["checked"] = 1
            elif action == "send":
                success = values["checked"] == 1 and values["route"] == destination
                values["state"] = "accepted" if success else "wrong"
                values["receipt"] = "route-recorded" if success else "rejected"
            else:
                raise AssertionError(f"Unexpected test action {action}")
            current = observe()
            step = {
                "action": action,
                "observation": current,
                "reward": float(current["status"] == "success"),
                "terminated": current["status"] != "in_progress",
                "truncated": index + 1 == case.max_steps,
            }
            if decision is not None:
                step["decision"] = decision.record()
            steps.append(step)
            if step["terminated"] or step["truncated"]:
                break
        rows.append(
            {
                **_binding(case),
                "reset": reset,
                "steps": steps,
                "end": _end(steps, policy=policy is not None),
            }
        )
    runtime = {
        "packages": {**_VERSIONS, "numpy": "fixture-numpy", "pillow": "fixture-pillow"},
        "chromium": "fixture-engine",
    }
    return _verify_trace(
        dataset, plan, suite, _identity(dataset, plan, suite, runtime, rows), images
    )


def _reviewed(
    source, case_id, *, action="select-east", continuation=("confirm", "send"), seal=True
):
    label = _label(source, case_id, 1, action, continuation)
    feedback = BrowserGymFeedback.from_dict(_feedback(source, label))
    if not seal:
        return run_browsergym_feedback(source, feedback)
    suite, corrections = _compile(source, feedback)
    corrected = _seal(source.dataset, source.plan, suite)
    report = _receipt(source, feedback, corrected, suite, corrections)
    return BrowserGymFeedbackRun(source, feedback, corrected, json_text(report))


class BrowserGymPolicyFitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset, cls.plan, _ = _inputs()
        cls.spec = BrowserGymPolicyFitSpec.load(_FIXTURE / "policy-fit.json")
        cls.case = BrowserGymSuite.load(_FIXTURE / "fit-training-suite.json").cases[0]
        cls.heldout_plan = BrowserPlan.load(_FIXTURE / "heldout" / "plan.json")
        cls.heldout = BrowserGymSuite.load(_FIXTURE / "heldout" / "suite.json")
        cls.training = (cls.training_run(117), cls.training_run(119))

    @classmethod
    def training_run(
        cls, seed, *, duplicate=False, extra_case=False, conflict=False, unsuccessful=False
    ):
        name = f"training-{seed}-duplicate" if duplicate else f"training-{seed}"
        case = replace(cls.case, case_id=name, seed=seed)
        if conflict:
            case = replace(case, script=("select-west", "send"))
        cases = (case, replace(case, case_id=f"{name}-unreviewed")) if extra_case else (case,)
        suite = BrowserGymSuite(cls.plan.id, cases)
        source = _seal(cls.dataset, cls.plan, suite)
        if conflict:
            return _reviewed(source, name, action="confirm", continuation=("select-east", "send"))
        if unsuccessful:
            return _reviewed(source, name, continuation=("send",))
        return _reviewed(source, name)

    def test_independent_seed_support_success_and_unreviewed_change(self):
        first, second = self.training
        fit = BrowserGymPolicyFit.fit(self.spec, self.training)
        self.assertEqual(fit.id, BrowserGymPolicyFit.fit(self.spec, [second, first]).id)
        support = fit.to_dict()["learned_support"]
        self.assertEqual([item["seeds"] for item in support], [[117, 119]])
        self.assertEqual(fit.policy.rules[0].action, "select-east")
        self.assertEqual(fit.policy.rules[1:], self.spec.base_policy.rules)
        for runs, message in (
            ([first], "distinct training seed support"),
            ([first, self.training_run(117, duplicate=True)], "distinct training seed support"),
            ([first, first], "training receipts must be unique"),
            ([first, self.training_run(119, extra_case=True)], "unreviewed training decision"),
            ([first, self.training_run(119, unsuccessful=True)], "corrections that succeeded"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                BrowserGymPolicyFit.fit(self.spec, runs)

    def test_contradictory_labels_and_invalid_feature_scope(self):
        spec = self.spec.to_dict()
        spec["base_policy"]["rules"][1]["action"] = "send"
        conflict = (self.training[0], self.training_run(119, conflict=True))
        with self.assertRaisesRegex(ValueError, "Contradictory BrowserGym feedback"):
            BrowserGymPolicyFit.fit(BrowserGymPolicyFitSpec.from_dict(spec), conflict)
        for change, message in (
            ({"min_seed_support": True}, "distinct seed support"),
            ({"min_seed_support": 1}, "distinct seed support"),
            ({"features": ["route", "route"]}, "must be unique"),
            ({"features": ["not-declared"]}, "outside the declared task observations"),
            ({"guards": []}, "fit guards"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                changed = BrowserGymPolicyFitSpec.from_dict({**spec, **change})
                BrowserGymPolicyFit.fit(changed, self.training)

    def test_portable_scores_and_fit_are_recomputed_after_rehashing(self):
        fit = BrowserGymPolicyFit.fit(self.spec, self.training)
        with (
            patch("webagentbench.browsergym_policy_eval.run_browsergym_suite", side_effect=_seal),
            tempfile.TemporaryDirectory() as temp,
        ):
            evaluation = evaluate_browsergym_policy_fit(
                fit, self.dataset, self.heldout_plan, self.heldout
            )
            root = Path(temp)
            fit_path, eval_path = root / "fit.json", root / "evaluation.json"
            fit.save(fit_path)
            loaded = BrowserGymPolicyFit.load(fit_path, training=self.training[::-1])
            self.assertEqual(loaded.to_dict(), fit.to_dict())
            evaluation.save(eval_path)
            self.assertEqual(
                BrowserGymPolicyEvaluation.load(eval_path, fit=loaded).id, evaluation.id
            )
            report = evaluation.to_dict()
            self.assertEqual(
                report["summary"],
                {
                    "paired": 3,
                    "baseline_passed": 1,
                    "learned_passed": 3,
                    "improved": 2,
                    "regressed": 0,
                    "learned_rule_uses": 2,
                },
            )
            tampered = json.loads(eval_path.read_bytes())
            tampered["report"]["summary"]["learned_passed"] = 1
            tampered["report"].pop("evaluation_id")
            tampered["report"]["evaluation_id"] = fingerprint(tampered["report"])
            eval_path.write_text(json_text(tampered), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "scores differ"):
                BrowserGymPolicyEvaluation.load(eval_path, fit=fit)
            changed = json.loads(fit_path.read_bytes())
            changed["learned_support"][0]["seeds"] = [21, 22]
            changed.pop("fit_id")
            changed["fit_id"] = fingerprint(changed)
            fit_path.write_text(json_text(changed), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from its verified human evidence"):
                BrowserGymPolicyFit.load(fit_path, training=self.training)

    def test_holdout_rejects_training_seed_duplicate_seed_and_duplicate_observed_state(self):
        fit = BrowserGymPolicyFit.fit(self.spec, self.training)
        first, second, third = self.heldout.cases
        for seed, message in ((117, "reuses a training seed"), (122, "distinct seeds")):
            suite = replace(self.heldout, cases=(replace(first, seed=seed), second, third))
            with (
                self.subTest(seed=seed),
                patch("webagentbench.browsergym_policy_eval.run_browsergym_suite") as run,
                self.assertRaisesRegex(ValueError, message),
            ):
                evaluate_browsergym_policy_fit(fit, self.dataset, self.heldout_plan, suite)
            run.assert_not_called()
        # Both odd seeds have the same start state when the observable seed signal is absent.
        baseline = _seal(self.dataset, self.heldout_plan, self.heldout, include_seed=False)
        with (
            patch(
                "webagentbench.browsergym_policy_eval.run_browsergym_suite",
                return_value=baseline,
            ) as run,
            self.assertRaisesRegex(ValueError, "distinct observed states"),
        ):
            evaluate_browsergym_policy_fit(fit, self.dataset, self.heldout_plan, self.heldout)
        self.assertEqual(run.call_count, 1)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymPolicyFitChromiumTests(unittest.TestCase):
    def test_cli_trains_two_reviews_and_pairs_genuinely_new_workflows(self):
        dataset, plan, _ = _inputs()
        baseline = BrowserGymSuite.load(_FIXTURE / "fit-training-suite.json")
        case = baseline.cases[0]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = []
            for seed in (117, 119):
                source = run_browsergym_suite(
                    dataset, plan, replace(baseline, cases=(replace(case, seed=seed),))
                )
                result = _reviewed(source, case.case_id, seal=False)
                source_path, correction_path = (
                    root / f"source-{seed}.json",
                    root / f"correction-{seed}.json",
                )
                source.save(source_path)
                result.save(correction_path)
                args.extend(("--training", str(source_path), str(correction_path)))
            fit, evaluation = root / "fit.json", root / "evaluation.json"
            spec = _FIXTURE / "policy-fit.json"
            heldout = _FIXTURE / "heldout"
            fit_command = ["benchmark", "browsergym-feedback-fit", str(spec)]
            with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit):
                main([*fit_command, str(spec), *args])
            self.assertIn("output must differ", stderr.getvalue())
            with redirect_stdout(StringIO()):
                self.assertEqual(main([*fit_command, str(fit), *args]), 0)
                self.assertEqual(
                    main(
                        [
                            "benchmark",
                            "browsergym-feedback-eval",
                            str(fit),
                            str(_FIXTURE / "dataset.json"),
                            str(heldout / "plan.json"),
                            str(heldout / "suite.json"),
                            str(evaluation),
                            *args,
                        ]
                    ),
                    0,
                )
            verify = ["benchmark", "browsergym-feedback-verify", str(fit), str(evaluation), *args]
            with (
                patch("webagentbench.browsergym_policy_eval.run_browsergym_suite") as runner,
                redirect_stdout(StringIO()) as captured,
            ):
                self.assertEqual(main(verify), 0)
            runner.assert_not_called()
            report = json.loads(captured.getvalue())
            self.assertIsNone(report["rerun"])
            for row in report["cases"]:
                destination_is_west = row["seed"] % 2 == 0
                self.assertIs(row["baseline"]["passed"], destination_is_west)
                self.assertTrue(row["learned"]["passed"])
                self.assertEqual(row["learned"]["learned_rule_uses"], int(not destination_is_west))
            saved = json.loads(evaluation.read_bytes())
            for first, second in zip(
                saved["baseline"]["trace"]["cases"], saved["learned"]["trace"]["cases"], strict=True
            ):
                self.assertEqual(first["reset"], second["reset"])
                self.assertIn(
                    {"role": "heading", "name": f"Shipment desk {first['seed']}"},
                    first["reset"]["accessibility"],
                )
            with redirect_stdout(StringIO()) as rerun:
                self.assertEqual(main([*verify, "--rerun"]), 0)
            self.assertEqual(
                json.loads(rerun.getvalue())["rerun"],
                {
                    "equal": True,
                    "evaluation_id": report["evaluation_id"],
                },
            )
