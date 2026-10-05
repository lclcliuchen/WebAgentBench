import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from test_miniwob_comparison import _case, _run

from webagentbench import diagnose_miniwob_runs, verify_miniwob_diagnostics
from webagentbench.cli import main
from webagentbench.model import fingerprint


def _different_action(identifier, seed):
    case, (goal, initial, steps, reason) = _case(identifier, seed, -1)
    action = {"type": "click", "label": "B"}
    case["policy"]["actions"] = [action]
    steps[0]["action"] = action
    return case, (goal, initial, steps, reason)


class MiniWoBDiagnosticsTests(unittest.TestCase):
    def test_locates_the_first_changed_action_and_preserves_both_outcomes(self):
        before = _run("baseline", _case("left", 42), _case("unchanged", 73))
        after = _run("candidate", _different_action("right", 42), _case("unchanged", 73))
        observed = diagnose_miniwob_runs(*before, *after)
        self.assertEqual(observed["coverage"]["same_behavior_cases"], 1)
        self.assertEqual(observed["coverage"]["first_difference_reasons"], {"action_changed": 1})
        row = diagnose_miniwob_runs(*before, *after, case_id="right")["cases"][0]
        self.assertEqual(row["common_prefix_steps"], 0)
        difference = row["first_difference"]
        self.assertEqual(
            difference["changed_fields"], ["action", "after.raw_reward", "after.reward"]
        )
        self.assertEqual(difference["baseline"]["action"]["label"], "A")
        self.assertEqual(difference["candidate"]["action"]["label"], "B")
        self.assertEqual(difference["candidate"]["raw_reward"], -1)

    def test_distinguishes_outcome_changes_sequence_length_and_end_reason(self):
        first = _run(
            "baseline",
            _case("reward", 1),
            _case("presence", 2, 0, reason="actions_exhausted"),
            _case("end", 3, 0, reason="actions_exhausted"),
        )
        second = _run(
            "candidate",
            _case("reward", 1, 0.5),
            _case("presence", 2),
            _case("end", 3, 0, reason="timeout"),
        )
        trace = diagnose_miniwob_runs(*first, *second)
        self.assertEqual(
            trace["coverage"]["first_difference_reasons"],
            {"end_changed": 1, "outcome_changed": 1, "transition_presence_changed": 1},
        )
        changes = {row["baseline"]["case_id"]: row["first_difference"] for row in trace["cases"]}
        self.assertEqual(changes["reward"]["changed_fields"], ["after.raw_reward"])
        self.assertIsNone(changes["presence"]["baseline"])
        self.assertEqual(changes["end"]["changed_fields"], ["reason"])

    def test_selected_frames_match_the_verified_step_and_reset_hashes(self):
        before = _run("baseline", _case("left", 42))
        after = _run("candidate", _different_action("right", 42))
        with self.assertRaisesRegex(ValueError, "frames require an explicit case selection"):
            diagnose_miniwob_runs(*before, *after, include_frames=True)
        compact = diagnose_miniwob_runs(*before, *after, case_id="right")
        selected = diagnose_miniwob_runs(*before, *after, case_id="right", include_frames=True)
        plain = compact["cases"][0]["first_difference"]["candidate"]
        expanded = selected["cases"][0]["first_difference"]["candidate"]
        self.assertNotIn("observation", plain)
        self.assertEqual(plain["observation_id"], fingerprint(expanded["observation"]))
        self.assertEqual(expanded["previous_observation"], after[1]["episodes"][0]["initial"])
        self.assertEqual(expanded["observation"], after[1]["episodes"][0]["steps"][0]["after"])

    def test_retains_reset_changes_and_pending_cases_without_pairing_their_steps(self):
        development = _case("observed", 1)
        evaluation = _case("observed", 1, labels=("A", "Another control"))
        waiting = _case("planned", 2)
        before, _ = _run("baseline", development, waiting)
        after, _ = _run("candidate", evaluation, waiting)
        _, baseline_trace = _run("baseline", development)
        _, candidate_trace = _run("candidate", evaluation)
        result = diagnose_miniwob_runs(
            before, baseline_trace, after, candidate_trace, allow_partial=True
        )
        self.assertEqual(
            result["coverage"]["exclusion_reasons"], {"both_pending": 1, "reset_mismatch": 1}
        )
        reset, pending = result["cases"]
        self.assertIsNone(reset["common_prefix_steps"])
        self.assertEqual(reset["first_difference"]["changed_fields"], ["initial.labels"])
        self.assertIsNone(reset["first_difference"]["action_index"])
        self.assertIsNone(pending["first_difference"])
        expanded = diagnose_miniwob_runs(
            before,
            baseline_trace,
            after,
            candidate_trace,
            allow_partial=True,
            case_id="observed",
            include_frames=True,
        )
        observed = expanded["cases"][0]["first_difference"]["candidate"]
        self.assertEqual(observed["observation"], candidate_trace["episodes"][0]["initial"])
        self.assertEqual(observed["observation_id"], fingerprint(observed["observation"]))
        with self.assertRaisesRegex(ValueError, "no planned or recorded case"):
            diagnose_miniwob_runs(
                before,
                baseline_trace,
                after,
                candidate_trace,
                allow_partial=True,
                case_id="unknown",
            )

    def test_verifies_the_requested_task_and_rejects_modified_observations(self):
        before = _run("baseline", _case("link", 42, task="click-link"), _case("button", 73))
        after = _run("candidate", _case("link", 42, -1, task="click-link"), _case("button", 73))
        report = diagnose_miniwob_runs(
            *before, *after, task="click-link", case_id="link", include_frames=True
        )
        self.assertEqual(report["selected_task"], "click-link")
        self.assertEqual(report["coverage"]["selected_cases"], 1)
        verified = verify_miniwob_diagnostics(*before, *after, report)
        self.assertEqual(verified["diagnostics_id"], report["diagnostics_id"])
        report["cases"][0]["first_difference"]["candidate"]["observation"]["labels"] = ["modified"]
        self.assertEqual(after[1]["episodes"][1]["steps"][0]["after"]["labels"], ["A", "B"])
        report.pop("diagnostics_id")
        report["diagnostics_id"] = fingerprint(report)
        with self.assertRaisesRegex(ValueError, "differ from the verified source trajectories"):
            verify_miniwob_diagnostics(*before, *after, report)

    def test_cli_round_trip_preserves_the_selected_case_frames(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        original = _run("baseline", _case("left", 42))
        updated = _run("candidate", _different_action("right", 42))
        arguments = []
        for role, (suite, trace) in (("baseline", original), ("candidate", updated)):
            suite_path, trace_path = root / f"{role}-suite.json", root / f"{role}-trace.json"
            suite_path.write_text(json.dumps(suite.to_dict()))
            trace_path.write_text(json.dumps(trace))
            arguments.extend((str(suite_path), str(trace_path)))
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-diagnose", *arguments, "--case", "left", "--frames"])
        saved = root / "diagnostics.json"
        saved.write_text(stdout.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertTrue(report["include_frames"])
        self.assertEqual(
            report["cases"][0]["first_difference"]["candidate"]["observation"]["raw_reward"], -1
        )
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-verify-diagnostics", *arguments, str(saved)])
        self.assertEqual(json.loads(stdout.getvalue())["diagnostics_id"], report["diagnostics_id"])
