import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _cutoff_trace
from test_browsergym_policy import _governed_cutoff

from webagentbench import verify_browsergym_steps, write_browsergym_steps
from webagentbench.browsergym import _case_evidence, _identity, _Images, _verify_trace
from webagentbench.cli import main
from webagentbench.model import fingerprint


class BrowserGymStepTableTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "steps.jsonl"
        cutoff = _cutoff_trace()
        trace = cutoff.to_dict()
        original = cutoff.suite.cases[0]
        initial = replace(original, case_id="reset-only", script=())
        suite = replace(cutoff.suite, cases=(original, initial))
        reset_only = _case_evidence(initial, {"reset": trace["cases"][0]["reset"], "steps": []})
        images = _Images()
        for digest, image in cutoff._images:
            images.add(digest, image)
        report = _identity(
            cutoff.dataset, cutoff.plan, suite, trace["runtime"], [*trace["cases"], reset_only]
        )
        self.trace = _verify_trace(cutoff.dataset, cutoff.plan, suite, report, images)

    def test_resets_and_transitions_preserve_actions_images_and_cutoffs(self):
        receipt = write_browsergym_steps(self.trace, self.path)
        contents = self.path.read_bytes()
        rows = [json.loads(line) for line in contents.splitlines()]
        self.assertEqual(verify_browsergym_steps(self.trace, self.path), receipt)
        self.assertEqual(receipt["sha256"], sha256(contents).hexdigest())
        self.assertEqual((receipt["reset_rows"], receipt["transition_rows"]), (2, 2))
        self.assertEqual([row["observation_index"] for row in rows], [0, 1, 2, 0])
        self.assertIsNone(rows[0]["action"])
        self.assertIsNone(rows[0]["reward"])
        self.assertIsNone(rows[0]["terminated"])
        self.assertEqual(rows[1]["action"], {"type": "click", "target": "add"})
        self.assertEqual(rows[1]["reward"], 0.0)
        self.assertFalse(rows[1]["truncated"])
        self.assertTrue(rows[2]["truncated"])
        self.assertEqual(rows[2]["end"], "time_limit")
        self.assertEqual(rows[3]["end"], self.trace.to_dict()["cases"][1]["end"])
        self.assertEqual(rows[3]["case_id"], "reset-only")
        self.assertEqual(rows[1]["previous_observation_id"], rows[0]["observation_id"])
        self.assertEqual(rows[2]["previous_observation_id"], rows[1]["observation_id"])
        self.assertIsNone(rows[3]["previous_observation_id"])
        for row in rows:
            self.assertEqual(row["observation_id"], fingerprint(row["observation"]))
            self.assertEqual(row["trace_id"], self.trace.id)
            self.assertTrue(self.trace.png(row["observation"]["image_id"]))

    def test_named_case_and_failed_writes_preserve_existing_table(self):
        receipt = write_browsergym_steps(self.trace, self.path, case_id="reset-only")
        self.assertEqual((receipt["reset_rows"], receipt["transition_rows"]), (1, 0))
        self.assertEqual(
            verify_browsergym_steps(self.trace, self.path, case_id="reset-only"), receipt
        )
        prior = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "no recorded case"):
            write_browsergym_steps(self.trace, self.path, case_id="absent")
        with (
            patch("webagentbench.browsergym_step_table._MAX_BYTES", 4),
            self.assertRaisesRegex(ValueError, "byte budget"),
        ):
            write_browsergym_steps(self.trace, self.path)
        self.assertEqual(self.path.read_bytes(), prior)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_observation_policy_preserves_which_rule_selected_each_action(self):
        trace = _governed_cutoff()
        receipt = write_browsergym_steps(trace, self.path)
        rows = [json.loads(line) for line in self.path.read_bytes().splitlines()]
        self.assertEqual(receipt, verify_browsergym_steps(trace, self.path))
        self.assertIsNone(rows[0]["decision"])
        self.assertEqual(rows[0]["goal"], trace.suite.cases[0].goal)
        for index, row in enumerate(rows[1:]):
            self.assertEqual(row["decision"]["rule"], 0)
            self.assertEqual(row["decision"]["observation_id"], rows[index]["observation_id"])

    def test_verifier_rejects_edited_reordered_or_appended_rows(self):
        write_browsergym_steps(self.trace, self.path)
        original = self.path.read_bytes()
        lines = original.splitlines(keepends=True)
        for changed, message in (
            (original.replace(b"reset-only", b"other-case"), "differs from recomputed"),
            (b"".join(reversed(lines)), "differs from recomputed"),
            (original + b"\n", "trailing data"),
        ):
            with self.subTest(message=message):
                self.path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, message):
                    verify_browsergym_steps(self.trace, self.path)

    def test_cli_verifies_named_case_and_protects_its_archive(self):
        archive = self.root / "trace.json"
        self.trace.save(archive)
        commands = ("browsergym-export-steps", "browsergym-verify-steps")
        receipts = []
        for name in commands:
            with redirect_stdout(StringIO()) as output:
                main(["benchmark", name, str(archive), str(self.path), "--case", "reset-only"])
            receipts.append(json.loads(output.getvalue()))
        self.assertEqual(receipts[0], receipts[1])
        self.assertEqual(receipts[0]["selected_case_id"], "reset-only")
        prior = archive.read_bytes()
        with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit) as refused:
            main(["benchmark", commands[0], str(archive), str(archive)])
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("output must differ", errors.getvalue())
        self.assertEqual(archive.read_bytes(), prior)
