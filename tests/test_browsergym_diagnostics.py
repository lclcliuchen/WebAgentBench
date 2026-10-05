import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path

from test_browser_visual import _png
from test_browsergym import _cutoff_trace
from test_browsergym_comparison import _reframe, _terminal_trace
from test_browsergym_policy import _dom, _governed_cutoff, _rule, _rules

from webagentbench import (
    BrowserGymPolicy,
    compare_browsergym_traces,
    diagnose_browsergym_traces,
    verify_browsergym_diagnostics,
)
from webagentbench.browsergym import _case_evidence
from webagentbench.cli import main
from webagentbench.model import fingerprint


class BrowserGymDiagnosticsTests(unittest.TestCase):
    def test_cli_recomputes_the_original_named_case_diagnosis_offline(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        baseline, candidate, report = [
            directory / name for name in ("a.json", "b.json", "diff.json")
        ]
        _terminal_trace(accepted=True).save(baseline)
        _terminal_trace(accepted=False).save(candidate)
        arguments = (str(baseline), str(candidate))
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-diagnose", *arguments, "--case", "stock-limit-success"])
        report.write_text(output.getvalue())
        with redirect_stdout(StringIO()) as check:
            main(["benchmark", "browsergym-verify-diagnostics", *arguments, str(report)])
        self.assertEqual(
            json.loads(check.getvalue())["diagnostics_id"],
            json.loads(report.read_text())["diagnostics_id"],
        )

    def test_first_action_reports_both_typed_transition_checksums(self):
        baseline = _terminal_trace(accepted=True)
        candidate = _terminal_trace(accepted=False)
        report = diagnose_browsergym_traces(baseline, candidate, case_id="stock-limit-success")
        row = report["cases"][0]
        difference = row["first_difference"]
        self.assertEqual(row["common_prefix_steps"], 0)
        self.assertEqual(difference["action_index"], 0)
        self.assertEqual(difference["reason"], "action_changed")
        self.assertIn("terminated", difference["changed_fields"])
        self.assertEqual(difference["baseline"]["action_id"], "add")
        self.assertEqual(difference["candidate"]["action_id"], "record")
        self.assertEqual(
            difference["baseline"]["before_observation_id"],
            difference["candidate"]["before_observation_id"],
        )
        self.assertEqual(
            verify_browsergym_diagnostics(baseline, candidate, report)["coverage"],
            report["coverage"],
        )

    def test_screenshot_only_difference_follows_a_completed_shared_prefix(self):
        baseline = _cutoff_trace()
        row = baseline.to_dict()["cases"][0]
        picture = _png(320, 200, (b"\0" + b"\x30\x20\x10" * 320) * 200)
        identifier = sha256(picture).hexdigest()
        row["steps"][1]["observation"]["image_id"] = identifier
        candidate = _reframe(baseline, baseline.suite.cases, [row])
        candidate = replace(candidate, _images=(*candidate._images, (identifier, picture)))
        diagnosed = diagnose_browsergym_traces(baseline, candidate)["cases"][0]
        difference = diagnosed["first_difference"]
        self.assertEqual(diagnosed["common_prefix_steps"], 1)
        self.assertEqual(difference["reason"], "screenshot_changed")
        self.assertEqual(difference["changed_fields"], ["observation.image_id"])
        self.assertEqual(difference["candidate"]["after_image_id"], identifier)
        self.assertEqual(difference["candidate"]["action_id"], "add")

    def test_same_action_can_change_a_dataset_answer_or_a_native_reward(self):
        baseline = _terminal_trace(accepted=True)
        candidate = _terminal_trace(accepted=True, receipt="wrong-receipt")
        answer = diagnose_browsergym_traces(baseline, candidate)["cases"][0]
        self.assertEqual(answer["common_prefix_steps"], 3)
        self.assertEqual(answer["first_difference"]["reason"], "observation_changed")
        self.assertIn("observation.answer", answer["first_difference"]["changed_fields"])
        self.assertEqual(answer["candidate"]["dataset_grade"], "incorrect")
        self.assertEqual(answer["candidate"]["reward"], 1.0)

        wrong = _terminal_trace(accepted=False).to_dict()["cases"][0]["steps"][0]
        native = baseline.to_dict()["cases"][0]
        native["steps"][-1] = {**wrong, "truncated": True}
        different = _reframe(baseline, baseline.suite.cases, [native])
        outcome = diagnose_browsergym_traces(baseline, different)["cases"][0]
        self.assertEqual(outcome["first_difference"]["reason"], "outcome_changed")
        self.assertIn("reward", outcome["first_difference"]["changed_fields"])
        self.assertEqual(outcome["first_difference"]["candidate"]["reward"], 0.0)

    def test_a_missing_transition_and_an_end_only_difference_are_distinct(self):
        baseline = _cutoff_trace()
        record = baseline.to_dict()["cases"][0]
        original = baseline.suite.cases[0]
        empty = replace(original, script=())
        observation = {"reset": record["reset"], "steps": []}
        candidate = _reframe(baseline, (empty,), [_case_evidence(empty, observation)])
        first = diagnose_browsergym_traces(baseline, candidate)["cases"][0]["first_difference"]
        self.assertEqual(first["reason"], "transition_presence_changed")
        self.assertIsNone(first["candidate"])
        policy = BrowserGymPolicy.from_dict(_rules(_rule("add", _dom("count", "eq", value=999))))
        unmatched = replace(empty, policy=policy)
        other = _reframe(baseline, (unmatched,), [_case_evidence(unmatched, observation)])
        changed = diagnose_browsergym_traces(candidate, other)["cases"][0]
        self.assertEqual(changed["first_difference"]["reason"], "end_changed")
        self.assertEqual(changed["baseline"]["end"], "script_exhausted")
        self.assertEqual(changed["candidate"]["end"], "policy_no_match")

    def test_diagnostics_share_pairing_rules_and_recompute_saved_content(self):
        baseline = _cutoff_trace()
        original = baseline.suite.cases[0]
        governed = _governed_cutoff()
        same = diagnose_browsergym_traces(baseline, governed)
        self.assertEqual(same["coverage"]["same_behavior_cases"], 1)
        self.assertEqual(same["cases"][0]["common_prefix_steps"], 2)
        source = baseline.to_dict()["cases"][0]
        source["reset"]["accessibility"] = []
        changed = _reframe(baseline, (original,), [source])
        excluded = diagnose_browsergym_traces(baseline, changed)
        ordinary = compare_browsergym_traces(baseline, changed)
        self.assertEqual(
            excluded["coverage"]["exclusion_reasons"], ordinary["coverage"]["exclusion_reasons"]
        )
        self.assertIsNone(excluded["cases"][0]["common_prefix_steps"])
        with self.assertRaisesRegex(ValueError, "no recorded case"):
            diagnose_browsergym_traces(baseline, governed, case_id="absent")
        same["cases"][0]["common_prefix_steps"] = 3
        same["diagnostics_id"] = fingerprint(
            {key: value for key, value in same.items() if key != "diagnostics_id"}
        )
        with self.assertRaisesRegex(ValueError, "differ from recomputed"):
            verify_browsergym_diagnostics(baseline, governed, same)
