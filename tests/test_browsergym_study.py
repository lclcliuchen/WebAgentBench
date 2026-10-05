import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path

from test_browsergym import _FIXTURE, _cutoff_trace

from webagentbench import (
    BrowserGymStudy,
    compare_browsergym_study,
    extract_browsergym_study_arm,
    verify_browsergym_study,
    verify_browsergym_study_arm,
)
from webagentbench.browsergym import _case_evidence, _identity, _Images, _verify_trace
from webagentbench.cli import main


def _archive(*, recorded=(0, 1)):
    source = _cutoff_trace()
    case = source.suite.cases[0]
    study = BrowserGymStudy.from_dict(
        {
            "schema_version": 1,
            "name": "workshop",
            "baseline": "control",
            "cohort": source.suite.to_dict(),
            "variants": {"pause": {"cases": {case.case_id: {"script": []}}}},
        }
    )
    suite = study.schedule()
    suite = replace(suite, cases=tuple(suite.cases[index] for index in recorded))
    previous = source.to_dict()
    cutoff = previous["cases"][0]
    reset = cutoff["reset"]
    images = _Images()
    image_id = reset["image_id"]
    images.add(image_id, source.png(image_id))
    cases = [
        _case_evidence(member, {"reset": reset, "steps": cutoff["steps"] if member.script else []})
        for member in suite.cases
    ]
    report = _identity(source.dataset, source.plan, suite, previous["runtime"], cases)
    return study, _verify_trace(source.dataset, source.plan, suite, report, images)


class BrowserGymStudyTests(unittest.TestCase):
    def test_cli_exports_and_verifies_an_arm_without_replacing_the_schedule(self):
        study, archived = _archive(recorded=(1,))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest, source, destination = [
            root / name for name in ("study.json", "source.json", "arm.json")
        ]
        manifest.write_text(json.dumps(study.to_dict()))
        archived.save(source)
        common = [str(manifest), str(source), "pause"]
        receipts = []
        for operation in ("browsergym-study-export-arm", "browsergym-study-verify-arm"):
            with redirect_stdout(StringIO()) as output:
                main(["benchmark", operation, *common, str(destination), "--allow-partial"])
            receipts.append(json.loads(output.getvalue()))
        self.assertEqual(receipts[0], receipts[1])
        self.assertEqual(receipts[0]["recorded_cases"], 1)
        prior = source.read_bytes()
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as denied:
            main(
                [
                    "benchmark",
                    "browsergym-study-export-arm",
                    *common,
                    str(source),
                    "--allow-partial",
                ]
            )
        self.assertEqual(denied.exception.code, 2)
        self.assertIn("output must differ", error.getvalue())
        self.assertEqual(source.read_bytes(), prior)

    def test_standalone_arm_matches_study_report_and_retains_original_case_ids(self):
        study, scheduled = _archive()
        report = compare_browsergym_study(study, scheduled)
        control = extract_browsergym_study_arm(study, scheduled, "control")
        pause = extract_browsergym_study_arm(study, scheduled, "pause")
        self.assertEqual(control.id, _cutoff_trace().id)
        self.assertEqual([case.case_id for case in pause.suite.cases], ["stock-cutoff"])
        self.assertEqual(pause.id, report["trace_ids"]["pause"])
        self.assertEqual(pause.to_dict()["cases"][0]["steps"], [])
        verified = verify_browsergym_study_arm(study, scheduled, "pause", pause)
        self.assertEqual(verified["schedule_trace_id"], scheduled.id)
        self.assertEqual(verified["missing_cases"], [])
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_study_arm(study, scheduled, "pause", control)

    def test_partial_arm_requires_explicit_scope_and_recorded_cases(self):
        study, partial = _archive(recorded=(1,))
        with self.assertRaisesRegex(ValueError, "complete study schedule"):
            extract_browsergym_study_arm(study, partial, "pause")
        candidate = extract_browsergym_study_arm(study, partial, "pause", allow_partial=True)
        self.assertEqual(candidate.suite.cases[0].case_id, "stock-cutoff")
        with self.assertRaisesRegex(ValueError, "no recorded cases"):
            extract_browsergym_study_arm(study, partial, "control", allow_partial=True)
        with self.assertRaisesRegex(ValueError, "no declared arm"):
            extract_browsergym_study_arm(study, partial, "unknown", allow_partial=True)

    def test_rotates_arms_with_identical_seeds_and_task_contracts(self):
        study = BrowserGymStudy.load(_FIXTURE / "study.json")
        cases = study.schedule().cases
        self.assertEqual(len(cases), 12)
        self.assertEqual(len({case.case_id for case in cases}), 12)
        self.assertEqual(BrowserGymStudy.from_dict(study.to_dict()).id, study.id)
        self.assertIsNone(cases[0].policy)
        self.assertIsNotNone(cases[1].policy)
        self.assertIsNotNone(cases[3].policy)
        self.assertIsNone(cases[4].policy)
        self.assertEqual(cases[6].script, ("select-west", "send"))
        for index, original in enumerate(study.cohort.cases):
            group = cases[index * 3 : index * 3 + 3]
            for member in group:
                self.assertEqual(
                    (member.task_id, member.seed, member.actions, member.max_steps),
                    (original.task_id, original.seed, original.actions, original.max_steps),
                )

    def test_rejects_unplanned_cohort_changes_and_repeated_task_seeds(self):
        study = BrowserGymStudy.load(_FIXTURE / "study.json")
        body = study.to_dict()
        body["variants"]["foreign"] = {"cases": {"external": {"script": []}}}
        with self.assertRaisesRegex(ValueError, "declared cohort"):
            BrowserGymStudy.from_dict(body)
        body["variants"]["foreign"] = {"tasks": {"stock": {"seed": 91}}}
        with self.assertRaisesRegex(ValueError, "supply a script or policy"):
            BrowserGymStudy.from_dict(body)
        body["variants"].pop("foreign")
        body["cohort"]["cases"][1]["seed"] = body["cohort"]["cases"][0]["seed"]
        with self.assertRaisesRegex(ValueError, "distinct task and seed"):
            BrowserGymStudy.from_dict(body)

    def test_report_pairs_native_results_and_binds_every_declared_variant(self):
        study, archive = _archive()
        report = compare_browsergym_study(study, archive, confidence=0.9, details=True)
        comparison = report["comparisons"]["pause"]
        self.assertEqual(comparison["coverage"]["matched_cases"], 1)
        self.assertEqual(comparison["cases"][0]["baseline"]["end"], "time_limit")
        self.assertEqual(comparison["cases"][0]["candidate"]["end"], "script_exhausted")
        self.assertEqual(comparison["matched"]["mean_action_delta"]["delta_exact"], [-2, 1])
        self.assertEqual(
            verify_browsergym_study(study, archive, report)["report_id"], report["report_id"]
        )
        report["comparisons"]["pause"]["coverage"]["matched_cases"] = 2
        with self.assertRaisesRegex(ValueError, "recomputed evidence"):
            verify_browsergym_study(study, archive, report)
        other = study.to_dict()
        other["name"] = "different-cohort"
        with self.assertRaisesRegex(ValueError, "complete study schedule"):
            compare_browsergym_study(BrowserGymStudy.from_dict(other), archive)

    def test_cli_loads_portable_trace_and_recomputes_saved_report_offline(self):
        study, archive = _archive()
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "study.json"
            manifest.write_text(json.dumps(study.to_dict()), encoding="utf-8")
            trace = Path(directory) / "trace.json"
            archive.save(trace)
            with redirect_stdout(StringIO()) as output:
                main(
                    ["benchmark", "browsergym-study-report", str(manifest), str(trace), "--details"]
                )
            report = Path(directory) / "report.json"
            report.write_text(output.getvalue(), encoding="utf-8")
            with redirect_stdout(StringIO()) as verification:
                main(
                    ["benchmark", "browsergym-study-verify", str(manifest), str(trace), str(report)]
                )
            self.assertEqual(json.loads(verification.getvalue())["study_id"], study.id)

    def test_progress_report_keeps_missing_arms_out_of_native_effects(self):
        study, partial = _archive(recorded=(1,))
        with self.assertRaisesRegex(ValueError, "complete study schedule"):
            compare_browsergym_study(study, partial)
        report = compare_browsergym_study(study, partial, allow_partial=True)
        self.assertEqual(report["comparisons"]["pause"], None)
        self.assertEqual(report["trace_ids"]["control"], None)
        self.assertEqual(
            report["progress"]["pause"],
            {
                "baseline_only": [],
                "both_recorded": [],
                "candidate_only": ["stock-cutoff"],
                "neither_recorded": [],
            },
        )
        self.assertEqual(
            verify_browsergym_study(study, partial, report)["report_id"], report["report_id"]
        )

    def test_progress_checks_schedule_order_even_with_native_verified_cases(self):
        study, reordered = _archive(recorded=(1, 0))
        with self.assertRaisesRegex(ValueError, "differ from the sealed study schedule"):
            compare_browsergym_study(study, reordered, allow_partial=True)
