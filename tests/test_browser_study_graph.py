import copy
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from webagentbench import BrowserOutcome, BrowserPlan, BrowserRunStore
from webagentbench.browser import _open_chromium
from webagentbench.browser_study import BrowserStudy, BrowserStudyStore
from webagentbench.browser_study_graph import BrowserStudyDependency

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"
_OLD_STUDY_ID = "4f359e46a158649d10a857a5d5acb5fef27cd7184529cce15c9f0fd39be0ad40"
_ORDER = ("setup", "left", "right", "join")


@contextmanager
def _fake_browser(_plan, *, different=False):
    def execute(task, _timeout):
        values = {
            "document-navigation": "Receipt preview",
            "reference-field-value": "REF-001",
            "retention-setting": int(different),
        }
        if task.case_id == "calculated-total":
            quantity = next(action.value for action in task.actions if action.target == "quantity")
            value = 38 if quantity == "3" else 42
        else:
            value = values[task.case_id]
        return BrowserOutcome(task.case_id, value, len(task.actions), task.page)

    yield "test-chromium", execute


def _by_variant(report):
    return {item["variant"]: item for item in report["runs"]}


class BrowserStudyGraphTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.inputs = self.root / "inputs"
        shutil.copytree(_EXAMPLE, self.inputs)
        self.manifest = self.inputs / "study-dag.json"
        self.study = BrowserStudy.load(self.manifest)
        self.directory = self.root / "catalog"

    def initialize(self, study=None):
        with BrowserStudyStore(self.directory, create=True) as store:
            self.assertTrue(store.initialize(self.study if study is None else study))
            store.prepare()

    def _member(self, variant):
        return next(item for item in self.study.runs if item.variant == variant)

    def _failure(self, *, requires="passed", descendant=False):
        candidate = BrowserPlan.load(self.inputs / "study-candidate-plan.json")
        members = []
        for item in self.study.runs:
            if item.variant == "left":
                item = replace(item, plan=candidate)
            elif item.variant == "join":
                edges = tuple(
                    replace(edge, requires=requires) if edge.variant == "left" else edge
                    for edge in item.depends_on
                )
                item = replace(item, depends_on=edges)
            members.append(item)
        if descendant:
            members.append(
                replace(
                    self._member("join"),
                    variant="next",
                    depends_on=(BrowserStudyDependency("join", 42, "completed"),),
                )
            )
        return BrowserStudy.from_runs(self.study.name, members)

    def test_legacy_study_id_format_and_work_store_remain_unchanged(self):
        original = BrowserStudy.load(self.inputs / "study.json")
        self.assertEqual(original.id, _OLD_STUDY_ID)
        self.assertTrue(all("depends_on" not in item for item in original.to_dict()["runs"]))
        self.initialize(original)
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run(limit=1)["claimed"], 1)
                self.assertNotIn("graph", store.report())
        with sqlite3.connect(self.directory / "study.sqlite") as database:
            tables = {name for name, in database.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("dependency_gates", tables)
        self.assertFalse((self.directory / "study-worker.sqlite").exists())

    def test_graph_is_canonical_and_rejects_invalid_references_and_cycles(self):
        data = json.loads(self.manifest.read_text())
        reordered = copy.deepcopy(data)
        reordered["runs"].reverse()
        for row in reordered["runs"]:
            row.get("depends_on", []).reverse()
        self.manifest.write_text(json.dumps(reordered))
        self.assertEqual(BrowserStudy.load(self.manifest).id, self.study.id)
        self.assertEqual(tuple(member.variant for member in self.study.execution_order()), _ORDER)

        for replacement, error in (
            (
                [{"variant": "unknown", "seed": 42, "requires": "passed"}],
                "Unknown study dependency",
            ),
            ([{"variant": "join", "seed": 42, "requires": "passed"}], "depends on itself"),
            ([{"variant": "setup", "seed": 73, "requires": "passed"}], "Unknown study dependency"),
            ([{"variant": "setup", "seed": 42, "requires": "unknown"}], "completed or passed"),
            (
                [{"variant": "left", "seed": 42, "requires": "passed"}] * 2,
                "Duplicate study dependency",
            ),
            ("setup", "must be a list"),
        ):
            with self.subTest(replacement=replacement):
                changed = copy.deepcopy(data)
                changed["runs"][0]["depends_on"] = replacement
                self.manifest.write_text(json.dumps(changed))
                with self.assertRaisesRegex(ValueError, error):
                    BrowserStudy.load(self.manifest)

        data["runs"][-1]["depends_on"] = [{"variant": "join", "seed": 42, "requires": "passed"}]
        self.manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "contain a cycle"):
            BrowserStudy.load(self.manifest)

    def test_ready_only_after_verified_predecessors_and_bounded_resume(self):
        self.initialize()
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run(limit=2)["claimed"], 2)
                rows = _by_variant(store.report())
                self.assertEqual(rows["setup"]["attempted"], 2)
                self.assertEqual(rows["setup"]["schedule"]["state"], "ready")
                for stage in ("left", "right", "join"):
                    self.assertEqual(rows[stage]["schedule"]["state"], "waiting")
                    self.assertEqual(rows[stage]["attempted"], 0)
                    self.assertIsNone(rows[stage]["schedule"]["gate_id"])
                self.assertEqual(store.run(limit=3)["claimed"], 3)
                rows = _by_variant(store.report())
                self.assertEqual(rows["setup"]["schedule"]["state"], "completed")
                self.assertEqual(rows["left"]["attempted"], 1)
                self.assertIsNotNone(rows["left"]["schedule"]["gate_id"])
                predecessor = rows["left"]["schedule"]["depends_on"][0]
                self.assertEqual(predecessor["run_id"], rows["setup"]["run_id"])
                self.assertEqual(rows["right"]["schedule"]["state"], "ready")
                self.assertEqual(rows["join"]["schedule"]["state"], "waiting")
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run()["claimed"], 11)
                self.assertEqual(store.run()["claimed"], 0)
                report = store.report()
                self.assertEqual(report["graph"]["counts"]["completed"], 4)
                self.assertEqual(
                    store.export("join", 42).to_dict()["run_id"],
                    _by_variant(report)["join"]["run_id"],
                )

    def test_required_pass_blocks_descendants_but_completion_allows_drain(self):
        self.initialize(self._failure(descendant=True))
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run()["claimed"], 12)
                rows = _by_variant(store.report())
                self.assertEqual(rows["left"]["passed"], 3)
                self.assertEqual(rows["join"]["schedule"]["state"], "blocked")
                self.assertEqual(rows["next"]["schedule"]["state"], "blocked")
                self.assertEqual(rows["next"]["schedule"]["depends_on"][0]["status"], "blocked")
                self.assertEqual(rows["join"]["schedule"]["depends_on"][0]["status"], "unmet")
                self.assertEqual(store.run()["claimed"], 0)
            with BrowserStudyStore(self.root / "completion", create=True) as store:
                store.initialize(self._failure(requires="completed"))
                store.prepare()
                self.assertEqual(store.run()["claimed"], 16)
                self.assertEqual(
                    _by_variant(store.report())["join"]["schedule"]["state"], "completed"
                )

    def test_completed_dependency_allows_timeout_but_passed_dependency_blocks(self):
        setup = self._member("setup")
        manifest = setup.plan.to_dict()
        retention = next(task for task in manifest["tasks"] if task["id"] == "retention-setting")
        retention["actions"][0]["target"] = "missing-control"
        fixtures = {fixture.path: fixture.body for fixture in setup.plan.fixtures}
        setup_plan = BrowserPlan._from_manifest(manifest, fixtures.__getitem__)
        changed = [
            replace(item, plan=setup_plan) if item.key == setup.key else item
            for item in self.study.runs
        ]
        self.initialize(BrowserStudy.from_runs(self.study.name, changed))

        @contextmanager
        def browser(plan):
            with _fake_browser(plan) as (version, execute):

                def timeout(task, deadline):
                    if task.actions and task.actions[0].target == "missing-control":
                        return BrowserOutcome(task.case_id, None, 0, task.page, "timeout", "action")
                    return execute(task, deadline)

                yield version, timeout

        with patch("webagentbench.browser_store._open_chromium", browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run()["claimed"], 8)
                rows = _by_variant(store.report())
        self.assertEqual(rows["setup"]["timeout"], 1)
        self.assertEqual(rows["left"]["schedule"]["state"], "blocked")
        self.assertEqual(rows["right"]["schedule"]["state"], "completed")
        self.assertEqual(rows["right"]["schedule"]["depends_on"][0]["status"], "met")
        self.assertEqual(rows["join"]["schedule"]["state"], "blocked")

    def test_rewritten_predecessor_cannot_validate_a_saved_dependent_gate(self):
        self.initialize()
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run()["claimed"], 16)
        member = self._member("setup")
        path = self.directory / "runs" / f"{member.id}.sqlite"
        path.unlink()

        def changed(plan):
            return _fake_browser(plan, different=True)

        with patch("webagentbench.browser_store._open_chromium", changed):
            with BrowserRunStore(path, create=True) as store:
                store.initialize(member.dataset, member.plan)
                self.assertEqual(store.run()["claimed"], 4)
        with BrowserStudyStore(self.directory) as store:
            for operation in (store.report, store.run, lambda: store.export("join", 42)):
                with self.assertRaisesRegex(ValueError, "Verified predecessor outcomes changed"):
                    operation()

    def test_dependent_cannot_enter_study_by_bypassing_the_gate(self):
        self.initialize()
        member = self._member("left")
        path = self.directory / "runs" / f"{member.id}.sqlite"
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserRunStore(path) as store:
                self.assertEqual(store.run(limit=1)["claimed"], 1)
        with BrowserStudyStore(self.directory, readonly=True) as store:
            with self.assertRaisesRegex(ValueError, "outcomes without a dependency gate"):
                store.report()

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_controlled_chromium_interrupt_then_resume_fork_join(self):
        self.initialize()
        calls = []
        original = BrowserStudyStore._run_member
        active = None

        def record(store, member, *args):
            nonlocal active
            active = member.variant
            calls.append(active)
            return original(store, member, *args)

        @contextmanager
        def browser(plan):
            with _open_chromium(plan) as (version, execute):

                def interrupt(task, timeout):
                    outcome = execute(task, timeout)
                    if active == "join":
                        raise KeyboardInterrupt()
                    return outcome

                yield version, interrupt

        with (
            patch.object(BrowserStudyStore, "_run_member", record),
            patch("webagentbench.browser_store._open_chromium", browser),
            BrowserStudyStore(self.directory) as store,
        ):
            with self.assertRaises(KeyboardInterrupt):
                store.run()
            partial = _by_variant(store.report())
            self.assertEqual(tuple(calls), _ORDER)
            self.assertEqual(partial["join"]["attempted"], 0)
            self.assertEqual(partial["join"]["schedule"]["state"], "ready")
            gate = partial["join"]["schedule"]["gate_id"]
            self.assertIsNotNone(gate)
        with BrowserStudyStore(self.directory) as store:
            self.assertEqual(store.run()["claimed"], 4)
            resumed = store.report(details=True)
            self.assertEqual(_by_variant(resumed)["join"]["schedule"]["gate_id"], gate)
        with BrowserStudyStore(self.root / "fresh", create=True) as store:
            store.initialize(self.study)
            store.prepare()
            self.assertEqual(store.run()["claimed"], 16)
            fresh = store.report(details=True)
        self.assertEqual(resumed, fresh)
        with BrowserStudyStore(self.root / "failure", create=True) as store:
            store.initialize(self._failure(descendant=True))
            store.prepare()
            self.assertEqual(store.run()["claimed"], 12)
            report = store.report()
            self.assertEqual(report["graph"]["counts"]["blocked"], 2)
            self.assertEqual(report["totals"]["passed"], 11)
