import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from test_browsergym import _cutoff_trace

from webagentbench import (
    BrowserGymProtocol,
    BrowserGymStudy,
    BrowserPlan,
    audit_browsergym_protocol,
    verify_browsergym_protocol_audit,
)
from webagentbench.browsergym import _case_evidence, _identity, _Images, _verify_trace
from webagentbench.cli import main

_FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "browsergym"


def _blocked_definition():
    body = BrowserGymProtocol.load(_FIXTURE / "protocol.json").to_dict()
    body.update(schema_version=2, seeds_per_block=2)
    body["seeds"]["evaluation"] = [241, 257, 271, 281, 313, 331, 349]
    return body


def _task_holdout_definition():
    body = _blocked_definition()
    body.update(
        schema_version=3,
        phase_tasks={"development": ["stock"], "evaluation": ["routing", "stock"]},
    )
    return body


def _audit_inputs(*, blocked=False):
    source = _cutoff_trace()
    case = source.suite.cases[0].to_dict()
    definition = {
        "schema_version": 1,
        "name": "reset-overlap",
        "plan_id": source.plan.id,
        "baseline": "fixed",
        "tasks": [{key: value for key, value in case.items() if key not in ("id", "seed")}],
        "seeds": {"development": [3], "evaluation": [4, 5, 6]},
        "variants": {"unchanged": {"tasks": {}}},
    }
    if blocked:
        definition.update(schema_version=2, seeds_per_block=1)
    protocol = BrowserGymProtocol.from_dict(definition)
    original = source.to_dict()
    row = original["cases"][0]
    digest = row["reset"]["image_id"]
    images = _Images()
    images.add(digest, source.png(digest))

    def build(study):
        suite = study.schedule()
        cases = []
        for member in suite.cases:
            initial = row["reset"]
            if member.seed in (5, 6):
                initial = {**initial, "values": {**initial["values"], "requested": 2}}
            cases.append(_case_evidence(member, {"reset": initial, "steps": row["steps"]}))
        report = _identity(source.dataset, source.plan, suite, original["runtime"], cases)
        return _verify_trace(source.dataset, source.plan, suite, report, images)

    development, evaluation = (
        tuple(map(build, protocol.studies(phase))) for phase in ("development", "evaluation")
    )
    if blocked:
        return protocol, development, evaluation
    return protocol, development[0], evaluation[0]


def _task_holdout_inputs():
    body = _task_holdout_definition()
    body.update(
        seeds={"development": [3], "evaluation": [4, 5]},
        seeds_per_block=1,
        variants={"unchanged": {"tasks": {}}},
    )
    for task in body["tasks"]:
        task.pop("policy", None)
        task["script"] = []
    protocol = BrowserGymProtocol.from_dict(body)
    reference = _cutoff_trace()
    original = reference.to_dict()
    stock = original["cases"][0]["reset"]
    routing = {
        "page": "routing.html",
        "values": {
            "requested": "east",
            "route": "",
            "checked": 0,
            "state": "working",
            "receipt": "pending",
        },
        "accessibility": [],
        "status": "in_progress",
        "answer": None,
        "image_id": stock["image_id"],
    }
    images = _Images()
    images.add(stock["image_id"], reference.png(stock["image_id"]))

    def build(study):
        suite = study.schedule()
        rows = []
        for case in suite.cases:
            reset = routing if case.task_id == "routing" else stock
            if case.task_id == "stock" and case.seed == 5:
                reset = {**stock, "values": {**stock["values"], "requested": 2}}
            rows.append(_case_evidence(case, {"reset": reset, "steps": []}))
        report = _identity(reference.dataset, reference.plan, suite, original["runtime"], rows)
        return _verify_trace(reference.dataset, reference.plan, suite, report, images)

    return (
        protocol,
        tuple(map(build, protocol.studies("development"))),
        tuple(map(build, protocol.studies("evaluation"))),
    )


class BrowserGymProtocolTests(unittest.TestCase):
    def test_explicit_phase_tasks_keep_their_order_and_global_template_identity(self):
        manifest = _task_holdout_definition()
        protocol = BrowserGymProtocol.from_dict(manifest)
        development = protocol.study("development")
        evaluation = protocol.study("evaluation", block=0)
        self.assertEqual(protocol.task_ids("development"), ("stock",))
        self.assertEqual(protocol.task_ids("evaluation"), ("routing", "stock"))
        self.assertEqual([case.task_id for case in development.cohort.cases], ["stock", "stock"])
        self.assertEqual(
            [case.task_id for case in evaluation.cohort.cases[:2]], ["routing", "stock"]
        )
        self.assertEqual(
            [case.case_id for case in evaluation.cohort.cases[:2]],
            ["case-2-seed-241", "case-1-seed-241"],
        )
        self.assertEqual(
            tuple(arm for arm, _ in development.variants),
            tuple(arm for arm, _ in evaluation.variants),
        )
        self.assertEqual(protocol.to_dict(), manifest)
        self.assertEqual(BrowserGymProtocol.from_dict(protocol.to_dict()).id, protocol.id)

    def test_phase_task_validation_does_not_discard_unrecognized_overrides_or_tasks(self):
        for tasks, message in (
            (["stock", "stock"], "distinct within"),
            (["unknown"], "declared task identifiers"),
            (["stock"], "schedule every declared task"),
        ):
            manifest = _task_holdout_definition()
            manifest["phase_tasks"]["evaluation"] = tasks
            with self.subTest(tasks=tasks), self.assertRaisesRegex(ValueError, message):
                BrowserGymProtocol.from_dict(manifest)
        manifest = _task_holdout_definition()
        manifest["variants"]["observed"]["tasks"]["missing"] = {"script": []}
        with self.assertRaisesRegex(ValueError, "overrides must reference declared tasks"):
            BrowserGymProtocol.from_dict(manifest)

    def test_cli_lists_the_predeclared_task_holdout_and_each_block_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "protocol.json"
            path.write_text(json.dumps(_task_holdout_definition()))
            with redirect_stdout(StringIO()) as output:
                main(["benchmark", "browsergym-protocol-blocks", str(path), "development"])
            report = json.loads(output.getvalue())
        self.assertEqual(
            report["task_split"],
            {
                "development": ["stock"],
                "evaluation": ["routing", "stock"],
                "shared": ["stock"],
                "development_only": [],
                "evaluation_only": ["routing"],
            },
        )
        self.assertEqual([block["scheduled_cases"] for block in report["blocks"]], [6])

    def test_audit_distinguishes_unseen_tasks_from_new_resets_on_shared_tasks(self):
        protocol, development, evaluation = _task_holdout_inputs()
        report = audit_browsergym_protocol(protocol, development, evaluation, details=True)
        self.assertEqual(report["format"], "webagentbench.browsergym-protocol-audit.v3")
        self.assertEqual(report["task_split"]["evaluation_only"], ["routing"])
        overlap = report["overlap"]
        self.assertEqual(overlap["evaluation_cases_with_development_match"], 1)
        self.assertEqual(overlap["evaluation_cases_on_held_out_tasks"], 2)
        self.assertEqual(overlap["evaluation_cases_with_new_reset_on_shared_tasks"], 1)
        self.assertEqual(overlap["evaluation_cases_novel_to_development"], 3)
        self.assertEqual(
            [row["task_exposure"] for row in report["cases"]["evaluation"]],
            ["evaluation_only", "shared", "evaluation_only", "shared"],
        )
        verified = verify_browsergym_protocol_audit(protocol, development, evaluation, report)
        self.assertEqual(verified["audit_id"], report["audit_id"])

    def test_cli_lists_block_bindings_and_compiles_the_requested_study(self):
        body = _blocked_definition()
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest = directory / "blocked.json"
        manifest.write_text(json.dumps(body))
        common = [str(manifest), "evaluation"]
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-protocol-blocks", *common])
        index = json.loads(output.getvalue())
        self.assertEqual(sum(row["scheduled_cases"] for row in index["blocks"]), 42)
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-protocol-compile", *common, "--block", "3"])
        study = BrowserGymStudy.from_dict(json.loads(output.getvalue()))
        self.assertEqual(index["blocks"][3]["study_id"], study.id)
        self.assertEqual(index["blocks"][3]["suite_id"], study.schedule().id)
        self.assertEqual(index["blocks"][3]["seeds"], [349])

    def test_predeclared_seed_blocks_exceed_a_single_schedule_without_losing_cases(self):
        protocol = BrowserGymProtocol.from_dict(_blocked_definition())
        studies = protocol.studies("evaluation")
        self.assertEqual([len(study.schedule().cases) for study in studies], [12, 12, 12, 6])
        self.assertEqual(
            [list(dict.fromkeys(case.seed for case in study.cohort.cases)) for study in studies],
            [[241, 257], [271, 281], [313, 331], [349]],
        )
        self.assertEqual(
            len({case.case_id for study in studies for case in study.cohort.cases}), 14
        )
        self.assertEqual(protocol.study("evaluation", block=2).id, studies[2].id)
        self.assertEqual(protocol.study("development"), protocol.studies("development")[0])
        self.assertEqual(BrowserGymProtocol.from_dict(protocol.to_dict()).id, protocol.id)
        with self.assertRaisesRegex(ValueError, "requires a block index"):
            protocol.study("evaluation")
        with self.assertRaisesRegex(ValueError, "block must be from 0 to 3"):
            protocol.study("evaluation", block=4)

    def test_seed_blocks_apply_the_existing_case_budget_to_every_study(self):
        body = _blocked_definition()
        body["seeds_per_block"] = 6
        with self.assertRaisesRegex(ValueError, "BrowserGym cases"):
            BrowserGymProtocol.from_dict(body)
        body["seeds_per_block"] = 0
        with self.assertRaisesRegex(ValueError, "seeds per block"):
            BrowserGymProtocol.from_dict(body)

    def test_compiles_seed_disjoint_studies_with_the_same_task_contracts(self):
        protocol = BrowserGymProtocol.load(_FIXTURE / "protocol.json")
        development, evaluation = (protocol.study(phase) for phase in ("development", "evaluation"))
        self.assertNotEqual(development.id, evaluation.id)
        self.assertEqual({case.seed for case in development.cohort.cases}, {100, 101})
        self.assertEqual({case.seed for case in evaluation.cohort.cases}, {102, 103})
        self.assertEqual({case.task_id for case in evaluation.cohort.cases}, {"stock", "routing"})
        self.assertEqual(len(development.schedule().cases), 12)
        self.assertEqual(protocol.studies("evaluation"), (evaluation,))
        self.assertEqual(BrowserGymProtocol.from_dict(protocol.to_dict()).id, protocol.id)
        self.assertEqual(BrowserGymStudy.from_dict(evaluation.to_dict()).id, evaluation.id)

        plan = BrowserPlan.load(_FIXTURE / "plan.json")
        evaluation.schedule().require_plan(plan)
        for before, after in zip(development.cohort.cases, evaluation.cohort.cases, strict=True):
            self.assertEqual(
                (before.registration, before.actions), (after.registration, after.actions)
            )

    def test_rejects_seed_overlap_fixed_template_seeds_and_phase_specific_policy_edits(self):
        protocol = BrowserGymProtocol.load(_FIXTURE / "protocol.json")
        body = protocol.to_dict()
        body["seeds"]["evaluation"] = [101, 102]
        with self.assertRaisesRegex(ValueError, "distinct within and across phases"):
            BrowserGymProtocol.from_dict(body)
        body["seeds"]["evaluation"] = [102, 103]
        body["tasks"][0]["seed"] = 0
        with self.assertRaisesRegex(ValueError, "leave case IDs and seeds"):
            BrowserGymProtocol.from_dict(body)
        body["tasks"][0].pop("seed")
        body["variants"]["observed"] = {"cases": {}}
        with self.assertRaisesRegex(ValueError, "BrowserGym protocol variant"):
            BrowserGymProtocol.from_dict(body)

    def test_bound_phase_identity_changes_when_other_phase_seeds_change(self):
        reference = BrowserGymProtocol.load(_FIXTURE / "protocol.json")
        amended = reference.to_dict()
        amended["seeds"]["development"] = [80, 81]
        other = BrowserGymProtocol.from_dict(amended)
        self.assertNotEqual(reference.id, other.id)
        self.assertNotEqual(reference.study("evaluation").id, other.study("evaluation").id)
        with self.assertRaisesRegex(ValueError, "development or evaluation"):
            other.study("training")

    def test_audit_detects_semantic_overlap_despite_distinct_seeds(self):
        protocol, development, evaluation = _audit_inputs()
        report = audit_browsergym_protocol(protocol, development, evaluation, details=True)
        self.assertEqual(
            report["overlap"],
            {
                "development_task_states": 1,
                "evaluation_task_states": 2,
                "evaluation_cases_with_development_match": 1,
                "evaluation_cases_novel_to_development": 2,
                "evaluation_cases_repeated_at_other_evaluation_seeds": 2,
            },
        )
        first, second, third = report["cases"]["evaluation"]
        self.assertEqual(first["development_matches"], {"fixed": [3], "unchanged": [3]})
        self.assertEqual(second["other_evaluation_seeds"], {"fixed": [6], "unchanged": [6]})
        self.assertEqual(third["other_evaluation_seeds"], {"fixed": [5], "unchanged": [5]})
        self.assertEqual(
            verify_browsergym_protocol_audit(protocol, development, evaluation, report)["audit_id"],
            report["audit_id"],
        )
        report["overlap"]["evaluation_cases_novel_to_development"] = 3
        with self.assertRaisesRegex(ValueError, "differs from recomputed"):
            verify_browsergym_protocol_audit(protocol, development, evaluation, report)

    def test_audit_rejects_swapped_phases(self):
        protocol, development, evaluation = _audit_inputs()
        with self.assertRaisesRegex(ValueError, "development trace is invalid"):
            audit_browsergym_protocol(protocol, evaluation, development)

    def test_audit_retains_seed_overlap_across_verified_archive_blocks(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        report = audit_browsergym_protocol(protocol, development, evaluation, details=True)
        self.assertEqual(report["overlap"]["evaluation_cases_with_development_match"], 1)
        self.assertEqual(
            report["overlap"]["evaluation_cases_repeated_at_other_evaluation_seeds"], 2
        )
        self.assertEqual(report["phases"]["evaluation"]["scheduled_cases"], 6)
        self.assertEqual([row["block"] for row in report["cases"]["evaluation"]], [0, 1, 2])
        first, second, third = report["cases"]["evaluation"]
        self.assertEqual(first["development_matches"], {"fixed": [3], "unchanged": [3]})
        self.assertEqual(second["other_evaluation_seeds"], {"fixed": [6], "unchanged": [6]})
        self.assertEqual(third["other_evaluation_seeds"], {"fixed": [5], "unchanged": [5]})
        verified = verify_browsergym_protocol_audit(protocol, development, evaluation, report)
        self.assertEqual(verified["trace_ids"]["evaluation"], [trace.id for trace in evaluation])
        with self.assertRaisesRegex(ValueError, "requires all 3 evaluation block archives"):
            audit_browsergym_protocol(protocol, development, evaluation[:-1])
        with self.assertRaisesRegex(ValueError, "evaluation block 0 trace is invalid"):
            audit_browsergym_protocol(protocol, development, evaluation[::-1])

    def test_cli_audits_block_archives_in_their_declared_order(self):
        protocol, development, evaluation = _audit_inputs(blocked=True)
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manifest = directory / "protocol.json"
        manifest.write_text(json.dumps(protocol.to_dict()))
        source = directory / "development.json"
        development[0].save(source)
        blocks = [directory / f"evaluation-{index}.json" for index in range(len(evaluation))]
        for path, trace in zip(blocks, evaluation, strict=True):
            trace.save(path)
        with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit) as stopped:
            main(
                [
                    "benchmark",
                    "browsergym-protocol-audit",
                    str(manifest),
                    str(source),
                    str(directory / "missing.json"),
                ]
            )
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("requires all 3 evaluation block archives", errors.getvalue())
        arguments = [str(manifest), str(source), str(blocks[0])]
        for path in blocks[1:]:
            arguments.extend(("--evaluation-block", str(path)))
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-protocol-audit", *arguments, "--details"])
        report = directory / "audit.json"
        report.write_text(output.getvalue())
        with redirect_stdout(StringIO()) as output:
            main(["benchmark", "browsergym-protocol-verify-audit", *arguments, str(report)])
        result = json.loads(output.getvalue())
        self.assertEqual(result["trace_ids"]["evaluation"], [trace.id for trace in evaluation])
        loaded_directly = audit_browsergym_protocol(protocol, source, blocks, details=True)
        self.assertEqual(loaded_directly, json.loads(report.read_text()))

    def test_cli_compiles_audit_phases_and_verifies_both_archives(self):
        protocol, development, evaluation = _audit_inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            definition = root / "protocol.json"
            definition.write_text(json.dumps(protocol.to_dict()), encoding="utf-8")
            before, after = root / "development.json", root / "evaluation.json"
            development.save(before)
            evaluation.save(after)

            def command(name, *args):
                with redirect_stdout(StringIO()) as received:
                    main(["benchmark", name, str(definition), *map(str, args)])
                return json.loads(received.getvalue())

            generated = command("browsergym-protocol-compile", "evaluation")
            self.assertEqual(
                BrowserGymStudy.from_dict(generated).schedule().id, evaluation.suite.id
            )
            audit = command("browsergym-protocol-audit", before, after, "--details")
            report = root / "audit.json"
            report.write_text(json.dumps(audit), encoding="utf-8")
            result = command("browsergym-protocol-verify-audit", before, after, report)
            self.assertEqual(result["audit_id"], audit["audit_id"])
