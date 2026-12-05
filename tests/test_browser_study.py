import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from webagentbench import BrowserOutcome, BrowserRunStore
from webagentbench.browser_study import BrowserStudy, BrowserStudyStore

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"


@contextmanager
def _fixture_browser(_plan, *, version="test-chromium"):
    values = {
        "document-navigation": "Receipt preview",
        "reference-field-value": "REF-001",
        "retention-setting": 0,
    }

    def execute(task, _timeout):
        if task.case_id == "calculated-total":
            quantity = next(action.value for action in task.actions if action.target == "quantity")
            value = 38 if quantity == "3" else 42
        else:
            value = values[task.case_id]
        return BrowserOutcome(task.case_id, value, len(task.actions), task.page)

    yield version, execute


class BrowserStudyTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.inputs = self.root / "inputs"
        shutil.copytree(_EXAMPLE, self.inputs)
        self.manifest = self.inputs / "study.json"
        self.study = BrowserStudy.load(self.manifest)
        self.directory = self.root / "study"

    def initialize(self, *, prepare=False):
        with BrowserStudyStore(self.directory, create=True) as store:
            self.assertTrue(store.initialize(self.study))
            if prepare:
                self.assertEqual(store.prepare()["created"], 4)

    def test_manifest_is_canonical_and_rejects_duplicate_members_and_path_escapes(self):
        data = json.loads(self.manifest.read_text())
        data["runs"].reverse()
        self.manifest.write_text(json.dumps(data))
        reordered = BrowserStudy.load(self.manifest)
        self.assertEqual(self.study.id, reordered.id)
        self.assertEqual(self.study.runs, reordered.runs)

        data["runs"].append(data["runs"][0])
        self.manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Duplicate study run"):
            BrowserStudy.load(self.manifest)

        data["runs"].pop()
        data["runs"][0]["dataset"] = "../external.json"
        self.manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "relative to the manifest"):
            BrowserStudy.load(self.manifest)
        external = self.root / "external.json"
        shutil.copyfile(self.inputs / "dataset.json", external)
        (self.inputs / "outside.json").symlink_to(external)
        data["runs"][0]["dataset"] = "outside.json"
        self.manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "outside the manifest directory"):
            BrowserStudy.load(self.manifest)

    def test_bounded_prepare_and_run_resume_without_original_inputs(self):
        self.initialize()
        with BrowserStudyStore(self.directory) as store:
            self.assertEqual(store.prepare(limit=0)["prepared"], 0)
            self.assertEqual(store.run(limit=1)["claimed"], 0)
            self.assertEqual(store.prepare(limit=1)["created"], 1)
            unattempted = store.report()
            self.assertEqual(unattempted["totals"]["prepared_runs"], 1)
            self.assertEqual(unattempted["totals"]["missing"], 16)
            self.assertEqual(unattempted["paired"][0]["status"], "unavailable")
        shutil.rmtree(self.inputs)

        with patch("webagentbench.browser_store._open_chromium", _fixture_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertFalse(store.initialize(self.study))
                self.assertEqual(store.prepare(limit=2)["prepared"], 3)
                self.assertEqual(store.prepare()["created"], 1)
                self.assertEqual(store.prepare()["created"], 0)
                self.assertEqual(store.run(limit=3)["claimed"], 3)
                partial = store.report(details=True)
                self.assertEqual(partial["totals"]["attempted"], 3)
                self.assertEqual(partial["totals"]["missing"], 13)
                self.assertEqual(len(store.export("control", 42, allow_partial=True).outcomes), 3)
                with self.assertRaisesRegex(ValueError, "pending tasks"):
                    store.export("control", 42)
                self.assertEqual(store.run(limit=6)["claimed"], 6)
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run()["claimed"], 7)
                self.assertEqual(store.run()["claimed"], 0)
            with BrowserStudyStore(self.directory, readonly=True) as store:
                resumed = store.report(details=True)
            with BrowserStudyStore(self.root / "fresh", create=True) as store:
                store.initialize(self.study)
                store.prepare()
                self.assertEqual(store.run()["claimed"], 16)
                fresh = store.report(details=True)
        self.assertEqual(resumed, fresh)
        self.assertEqual(resumed["totals"]["complete_runs"], 4)
        self.assertEqual(resumed["totals"]["passed"], 14)
        self.assertEqual(resumed["variants"]["larger-order"]["passed"], 6)
        self.assertEqual([row["paired"]["regressed"] for row in resumed["paired"]], [1, 1])

    def test_changed_catalog_and_substituted_member_are_rejected(self):
        self.initialize(prepare=True)
        changed = replace(self.study, name="changed definition")
        with BrowserStudyStore(self.directory) as store:
            with self.assertRaisesRegex(ValueError, "different definition"):
                store.initialize(changed)
            self.assertEqual(store.report()["study_id"], self.study.id)
        member, replacement = self.study.runs[:2]
        run = self.directory / "runs" / f"{member.id}.sqlite"
        run.unlink()
        with BrowserRunStore(run, create=True) as store:
            store.initialize(replacement.dataset, replacement.plan)
        with BrowserStudyStore(self.directory, readonly=True) as store:
            with self.assertRaisesRegex(ValueError, "differs from the study"):
                store.report()

    def test_report_cache_returns_independent_documents(self):
        self.initialize()
        with BrowserStudyStore(self.directory, readonly=True) as store:
            first = store.report(details=True)
            first["totals"]["runs"] = -1
            second = store.report(details=True)
            self.assertEqual(second["totals"]["runs"], 4)
            second["totals"]["runs"] = 0
            third = store.report(details=True)
            self.assertEqual(third["totals"]["runs"], 4)

    def test_reuses_catalog_snapshot_and_invalidates_on_catalog_change(self):
        self.initialize()
        with BrowserStudyStore(self.directory) as store:
            with store._transaction():
                first = store._load()
                self.assertIs(store._load(), first)
            store.connection.execute(
                "UPDATE assets SET contents = ?", (b"different bytes",)
            )
            with self.assertRaisesRegex(ValueError, "Fixture checksum mismatch"):
                store.report()

    def test_capture_cache_reuses_verified_member_and_rechecks_revision(self):
        self.initialize(prepare=True)
        member = self.study.runs[0]
        path = self.directory / "runs" / f"{member.id}.sqlite"
        with BrowserStudyStore(self.directory, readonly=True) as store:
            _, first_snapshot, first_trace = store._capture_member(member)
            _, reused_snapshot, reused_trace = store._capture_member(member)
            self.assertIs(reused_snapshot, first_snapshot)
            self.assertIs(reused_trace, first_trace)
            metadata = path.stat()
            os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1))
            _, changed_snapshot, changed_trace = store._capture_member(member)
            self.assertIsNot(changed_snapshot, first_snapshot)
            self.assertEqual(changed_trace, first_trace)

    def test_interrupted_member_preparation_does_not_publish_a_partial_store(self):
        self.initialize()
        with BrowserStudyStore(self.directory) as store:
            with patch.object(BrowserRunStore, "initialize", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    store.prepare(limit=1)
            report = store.report()
            self.assertEqual(report["totals"]["prepared_runs"], 0)
            self.assertEqual(report["totals"]["missing"], 16)
            self.assertEqual(store.prepare(limit=1)["created"], 1)

    def test_readonly_store_rejects_all_mutating_operations(self):
        self.initialize()
        with BrowserStudyStore(self.directory, readonly=True) as store:
            for operation in (lambda: store.initialize(self.study), store.prepare, store.run):
                with self.assertRaisesRegex(ValueError, "read-only study store"):
                    operation()
            self.assertEqual(store.report()["totals"]["prepared_runs"], 0)

    def test_catalog_verifies_fixture_bytes_and_rejects_member_symlinks(self):
        self.initialize(prepare=True)
        member = self.study.runs[0]
        run = self.directory / "runs" / f"{member.id}.sqlite"
        moved = self.root / "moved.sqlite"
        run.rename(moved)
        run.symlink_to(moved)
        with BrowserStudyStore(self.directory, readonly=True) as store:
            with self.assertRaisesRegex(ValueError, "regular local file"):
                store.report()
        run.unlink()
        moved.rename(run)
        with sqlite3.connect(self.directory / "study.sqlite") as connection:
            connection.execute("UPDATE assets SET contents = ?", (b"different bytes",))
        with BrowserStudyStore(self.directory, readonly=True) as store:
            with self.assertRaisesRegex(ValueError, "Fixture checksum mismatch"):
                store.report()

    def test_saved_chromium_version_is_pinned_across_members(self):
        self.initialize(prepare=True)
        with patch("webagentbench.browser_store._open_chromium", _fixture_browser):
            with BrowserStudyStore(self.directory) as store:
                self.assertEqual(store.run(limit=4)["claimed"], 4)

        def alternate(plan):
            return _fixture_browser(plan, version="different-version")

        with patch("webagentbench.browser_store._open_chromium", alternate):
            with BrowserStudyStore(self.directory) as store:
                with self.assertRaisesRegex(ValueError, "Store requires Chromium test-chromium"):
                    store.run(limit=1)
                report = store.report()
                self.assertEqual(report["chromium_version"], "test-chromium")
                self.assertEqual(report["totals"]["attempted"], 4)
                self.assertEqual(report["totals"]["missing"], 12)

    def test_same_seed_with_different_datasets_is_reported_as_incomparable(self):
        baseline, variant = self.study.runs[:2]
        dataset = replace(variant.dataset, name="different dataset")
        candidate = replace(
            variant, dataset=dataset, plan=replace(variant.plan, dataset_id=dataset.id)
        )
        study = BrowserStudy.from_runs("two datasets", [baseline, candidate], baseline="control")
        with BrowserStudyStore(self.directory, create=True) as store:
            store.initialize(study)
            report = store.report()
        self.assertEqual(len(report["datasets"]), 2)
        self.assertEqual(report["paired"][0]["reason"], "different_datasets")
        self.assertEqual(report["totals"]["missing"], 8)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "requires local Chromium")
    def test_real_chromium_resumed_and_fresh_study_reports_match(self):
        def command(action, *args):
            result = subprocess.run(
                [sys.executable, "-m", "webagentbench", "benchmark", "study", action, *map(str, args)],
                capture_output=True,
                text=True,
                timeout=90,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        self.assertTrue(command("init", self.manifest, self.directory)["created"])
        self.assertEqual(command("prepare", self.directory, "--limit", 2)["created"], 2)
        self.assertEqual(command("run", self.directory, "--limit", 5)["claimed"], 5)
        self.assertEqual(command("prepare", self.directory)["created"], 2)
        self.assertEqual(command("run", self.directory)["claimed"], 11)
        resumed = command("report", self.directory, "--details")
        trace = command("export", self.directory, "control", 42)
        self.assertEqual(trace["run_id"], resumed["runs"][0]["run_id"])
        with BrowserStudyStore(self.root / "fresh", create=True) as store:
            store.initialize(self.study)
            store.prepare()
            self.assertEqual(store.run()["claimed"], 16)
            fresh = store.report(details=True)
        self.assertEqual(resumed, fresh)
        self.assertEqual(resumed["totals"]["passed"], 14)
        self.assertEqual([row["paired"]["regressed"] for row in resumed["paired"]], [1, 1])
