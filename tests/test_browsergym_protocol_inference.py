import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from test_browsergym_comparison import _terminal_trace
from test_browsergym_protocol import _audit_inputs, _task_holdout_inputs

from webagentbench import (
    analyze_browsergym_protocol_phase,
    analyze_browsergym_study,
    verify_browsergym_protocol_inference,
)
from webagentbench.browsergym_comparison import _outcome
from webagentbench.browsergym_inference import _arm_comparisons
from webagentbench.browsergym_protocol_inference import _seed_groups
from webagentbench.cli import main
from webagentbench.model import fingerprint


class BrowserGymProtocolInferenceTests(unittest.TestCase):
    def test_analyzes_held_out_tasks_and_shared_task_reset_novelty_independently(self):
        protocol, development, evaluation = _task_holdout_inputs()
        held_out = analyze_browsergym_protocol_phase(
            protocol, "evaluation", evaluation, task_scope="held-out", details=True
        )
        self.assertEqual(held_out["format"], "webagentbench.browsergym-protocol-inference.v3")
        self.assertEqual(held_out["coverage"]["matched_cases"], 2)
        self.assertEqual(held_out["coverage"]["matched_task_exposure"], {"evaluation_only": 2})
        self.assertIsNone(held_out["coverage"]["cases_with_development_match"])
        self.assertEqual(
            held_out["coverage"]["exclusion_reasons"], {"task_outside_selected_scope": 2}
        )
        self.assertEqual(
            verify_browsergym_protocol_inference(protocol, evaluation, held_out)["analysis_id"],
            held_out["analysis_id"],
        )
        shared = analyze_browsergym_protocol_phase(
            protocol,
            "evaluation",
            evaluation,
            development=development,
            novel_only=True,
            task_scope="shared",
            cluster="seed-and-reset",
            details=True,
        )
        self.assertEqual(shared["coverage"]["matched_task_exposure"], {"shared": 1})
        self.assertEqual(
            shared["coverage"]["exclusion_reasons"],
            {"task_outside_selected_scope": 2, "development_reset_reused": 1},
        )
        self.assertEqual(shared["seed_clusters"], [[5]])
        actual = verify_browsergym_protocol_inference(
            protocol, evaluation, shared, development=development
        )
        self.assertEqual(actual["analysis_id"], shared["analysis_id"])
        with self.assertRaisesRegex(ValueError, "require an evaluation phase"):
            analyze_browsergym_protocol_phase(
                protocol, "development", development, task_scope="shared"
            )

    def test_cli_verifies_a_saved_held_out_task_selection(self):
        protocol, _, evaluation = _task_holdout_inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, first, second, report = (
                str(root / name)
                for name in ("protocol.json", "first.json", "second.json", "report.json")
            )
            Path(manifest).write_text(json.dumps(protocol.to_dict()))
            evaluation[0].save(first)
            evaluation[1].save(second)
            with redirect_stdout(StringIO()) as output:
                main(
                    [
                        "benchmark",
                        "browsergym-protocol-infer",
                        manifest,
                        "evaluation",
                        first,
                        "--block",
                        second,
                        "--task-scope",
                        "held-out",
                        "--details",
                    ]
                )
            Path(report).write_text(output.getvalue())
            original = json.loads(output.getvalue())
            with redirect_stdout(StringIO()) as output:
                main(
                    [
                        "benchmark",
                        "browsergym-protocol-verify-inference",
                        manifest,
                        first,
                        report,
                        "--block",
                        second,
                    ]
                )
            verified = json.loads(output.getvalue())
        self.assertEqual(original["task_scope"], "held-out")
        self.assertEqual(verified["analysis_id"], original["analysis_id"])
        self.assertEqual(verified["coverage"]["matched_task_exposure"], {"evaluation_only": 2})

    def test_connected_seed_and_reset_groups_contribute_one_paired_direction(self):
        before = _terminal_trace(accepted=False)
        after = _terminal_trace(accepted=True)
        dataset_case = next(case for case in before.dataset.cases if case.id == "stock")
        outcomes = {
            "fixed": _outcome(before.to_dict()["cases"][0], dataset_case),
            "observed": _outcome(after.to_dict()["cases"][0], dataset_case),
        }
        rows = [
            {"seed": seed, "task_id": task, "semantic_reset_id": reset, "outcomes": outcomes}
            for seed, task, reset in ((1, "a", "x"), (2, "a", "x"), (2, "b", "y"), (3, "b", "y"))
        ]
        groups = _seed_groups(rows)
        self.assertEqual(groups, ((1, 2, 3),))
        seed = _arm_comparisons(rows, "fixed", ["observed"], 0.95)["observed"]
        connected = _arm_comparisons(rows, "fixed", ["observed"], 0.95, groups)["observed"]
        self.assertEqual(seed["paired_probability_exact"], [1, 4])
        self.assertEqual(connected["paired_probability_exact"], [1, 1])
        self.assertEqual(
            connected["cluster_effects"], [{"seeds": [1, 2, 3], "delta_exact": [1, 1]}]
        )
        self.assertNotIn("seed_direction", connected["matched"])
        self.assertEqual(connected["cluster_direction"]["non_tied"], 1)

    def test_shared_semantic_resets_are_clustered_across_blocks_and_verify_offline(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        run = analyze_browsergym_protocol_phase(
            protocol,
            "evaluation",
            evaluation,
            development=development,
            cluster="seed-and-reset",
            details=True,
        )
        self.assertEqual(run["seed_clusters"], [[4], [5, 6]])
        self.assertEqual(run["coverage"]["matched_clusters"], 2)
        self.assertEqual(run["cases"][1]["semantic_reset_id"], run["cases"][2]["semantic_reset_id"])
        verified = verify_browsergym_protocol_inference(
            protocol, evaluation, run, development=development
        )
        self.assertEqual(verified["analysis_id"], run["analysis_id"])

    def test_cli_recomputes_novelty_from_all_phase_and_development_archives(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest, before, report = [
            directory / name for name in ("protocol.json", "dev.json", "inference.json")
        ]
        manifest.write_text(json.dumps(protocol.to_dict()))
        development[0].save(before)
        blocks = [directory / f"eval-{index}.json" for index in range(len(evaluation))]
        for path, trace in zip(blocks, evaluation, strict=True):
            trace.save(path)
        options = ["--development-archive", str(before)]
        for path in blocks[1:]:
            options.extend(("--block", str(path)))
        with redirect_stdout(StringIO()) as written:
            main(
                [
                    "benchmark",
                    "browsergym-protocol-infer",
                    str(manifest),
                    "evaluation",
                    str(blocks[0]),
                    *options,
                    "--novel-only",
                    "--cluster",
                    "seed-and-reset",
                ]
            )
        report.write_text(written.getvalue())
        with redirect_stdout(StringIO()) as verified:
            main(
                [
                    "benchmark",
                    "browsergym-protocol-verify-inference",
                    str(manifest),
                    str(blocks[0]),
                    str(report),
                    *options,
                ]
            )
        coverage = json.loads(verified.getvalue())["coverage"]
        self.assertEqual((coverage["matched_cases"], coverage["matched_clusters"]), (2, 1))

    def test_evaluation_across_blocks_excludes_semantic_development_reuse_when_requested(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        all_cases = analyze_browsergym_protocol_phase(
            protocol, "evaluation", evaluation, development=development, details=True
        )
        novel = analyze_browsergym_protocol_phase(
            protocol,
            "evaluation",
            evaluation,
            development=development,
            novel_only=True,
            details=True,
        )
        self.assertEqual(all_cases["coverage"]["matched_cases"], 3)
        self.assertEqual(novel["coverage"]["matched_cases"], 2)
        self.assertEqual(novel["coverage"]["matched_seeds"], 2)
        self.assertEqual(novel["coverage"]["cases_with_development_match"], 1)
        self.assertEqual(novel["coverage"]["exclusion_reasons"], {"development_reset_reused": 1})
        first, second, third = novel["cases"]
        self.assertEqual([row["block"] for row in novel["cases"]], [0, 1, 2])
        self.assertEqual(first["development_matches"], {"fixed": [3], "unchanged": [3]})
        self.assertEqual(first["exclusion"], "development_reset_reused")
        self.assertEqual(second["development_matches"], {})
        self.assertIsNone(third["exclusion"])
        self.assertEqual(
            verify_browsergym_protocol_inference(
                protocol, evaluation, novel, development=development
            )["analysis_id"],
            novel["analysis_id"],
        )

    def test_single_study_equivalence_and_unassessed_novelty(self):
        protocol, _, evaluation = _audit_inputs()
        single = analyze_browsergym_study(protocol.study("evaluation"), evaluation)
        phase = analyze_browsergym_protocol_phase(protocol, "evaluation", evaluation)
        self.assertEqual(phase["comparisons"], single["comparisons"])
        self.assertIsNone(phase["development"])
        self.assertIsNone(phase["coverage"]["cases_with_development_match"])
        with self.assertRaisesRegex(ValueError, "require evaluation and development archives"):
            analyze_browsergym_protocol_phase(protocol, "evaluation", evaluation, novel_only=True)

    def test_rejects_missing_block_and_recomputed_checksum_on_altered_evidence(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        with self.assertRaisesRegex(ValueError, "requires all 3 evaluation block archives"):
            analyze_browsergym_protocol_phase(protocol, "evaluation", evaluation[:2])
        result = analyze_browsergym_protocol_phase(
            protocol, "evaluation", evaluation, development=development
        )
        result["coverage"]["matched_cases"] += 1
        result["analysis_id"] = fingerprint(
            {key: value for key, value in result.items() if key != "analysis_id"}
        )
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_protocol_inference(
                protocol, evaluation, result, development=development
            )
