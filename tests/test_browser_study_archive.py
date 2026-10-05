import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from test_browser_study_graph import _fake_browser

from webagentbench import (
    BrowserStudy,
    BrowserStudyArchive,
    BrowserStudyStore,
    write_browser_study_archive,
)
from webagentbench.model import fingerprint, json_text

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"


class BrowserStudyArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / "study"
        self.destination = self.root / "checked.zip"
        self.study = BrowserStudy.load(_EXAMPLE / "study-dag.json")
        with BrowserStudyStore(self.directory, create=True) as store:
            store.initialize(self.study)
            store.prepare()

    def _run(self, *, limit=None):
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(self.directory) as store:
                store.run(limit=limit)
                return store.report(details=True)

    def _rewrite(self, change):
        with ZipFile(self.destination) as current:
            records = {name: current.read(name) for name in current.namelist()}
        change(records)
        damaged = self.root / "damaged.zip"
        with ZipFile(damaged, "w") as archive:
            for name, data in records.items():
                archive.writestr(name, data)
        return damaged

    def test_complete_graph_is_portable_and_reproduces_exact_report(self):
        original = self._run()
        first_id = write_browser_study_archive(self.directory, self.destination)
        other = self.root / "other.zip"
        self.assertEqual(write_browser_study_archive(self.directory, other), first_id)
        self.assertEqual(other.read_bytes(), self.destination.read_bytes())
        self.directory.rename(self.root / "unavailable")
        loaded = BrowserStudyArchive.load(self.destination)
        self.assertEqual(loaded.archive_id, first_id)
        self.assertEqual(loaded.study.id, self.study.id)
        self.assertEqual(loaded.report(details=True), original)
        expected = next(row["run_id"] for row in original["runs"] if row["variant"] == "join")
        self.assertEqual(loaded.trace("join", 42).to_dict()["run_id"], expected)
        with self.assertRaisesRegex(ValueError, "No archived member"):
            loaded.trace("unrelated", 42)

    def test_partial_requires_explicit_selection_and_preserves_prior_output(self):
        source = self._run(limit=2)
        self.destination.write_bytes(b"existing archive")
        with self.assertRaisesRegex(ValueError, "missing outcomes"):
            write_browser_study_archive(self.directory, self.destination)
        self.assertEqual(self.destination.read_bytes(), b"existing archive")
        write_browser_study_archive(self.directory, self.destination, allow_partial=True)
        archive = BrowserStudyArchive.load(self.destination)
        self.assertEqual(archive.report(details=True), source)
        self.assertEqual(len(archive.trace("setup", 42).outcomes), 2)
        with self.assertRaisesRegex(ValueError, "no browser trace"):
            archive.trace("join", 42)
        catalog = self.directory / "study.sqlite"
        previous = catalog.read_bytes()
        with self.assertRaisesRegex(ValueError, "overlaps the source stores"):
            write_browser_study_archive(self.directory, catalog, allow_partial=True)
        self.assertEqual(catalog.read_bytes(), previous)

    def test_rejects_unlisted_records_fixture_changes_and_unproved_gates(self):
        self._run()
        write_browser_study_archive(self.directory, self.destination)

        with self.assertRaisesRegex(ValueError, "outside its inventory"):
            BrowserStudyArchive.load(
                self._rewrite(lambda records: records.update({"../else": b"x"}))
            )

        def change_fixture(records):
            name = next(name for name in records if name.startswith("fixtures/"))
            records[name] += b"changed"

        with self.assertRaisesRegex(ValueError, "checksum"):
            BrowserStudyArchive.load(self._rewrite(change_fixture))

        def remove_gates(records):
            index = json.loads(records["study.json"])
            del index["archive_id"]
            index["gates"] = {}
            index["archive_id"] = fingerprint(index)
            records["study.json"] = json_text(index).encode("ascii")

        with self.assertRaisesRegex(ValueError, "outcomes without a dependency gate"):
            BrowserStudyArchive.load(self._rewrite(remove_gates))

    def test_archives_reject_a_changed_trace_and_non_zip_inputs(self):
        self._run()
        write_browser_study_archive(self.directory, self.destination)

        def change_trace(records):
            name = next(name for name in records if name.startswith("runs/"))
            trace = json.loads(records[name])
            trace["run_id"] = "0" * 64
            records[name] = json_text(trace).encode("ascii")

        with self.assertRaisesRegex(ValueError, "checksums differ"):
            BrowserStudyArchive.load(self._rewrite(change_trace))
        damaged = self.root / "not-a-zip"
        damaged.write_text("not a study archive", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid browser study archive container"):
            BrowserStudyArchive.load(damaged)

    def test_cli_reports_study_without_its_source_directory(self):
        expected = self._run(limit=1)["report_id"]
        command = [sys.executable, "-m", "webagentbench", "benchmark", "study"]
        written = subprocess.run(
            [*command, "archive", str(self.directory), str(self.destination), "--allow-partial"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.directory.rename(self.root / "unavailable")
        report = subprocess.run(
            [*command, "archive-report", str(self.destination), "--details"],
            check=True,
            capture_output=True,
            text=True,
        )
        result = json.loads(report.stdout)
        self.assertEqual(result["archive_id"], json.loads(written.stdout)["archive_id"])
        self.assertEqual(result["study"]["report_id"], expected)
