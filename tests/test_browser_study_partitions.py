import json
import unittest
from contextlib import contextmanager, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_browser_study_graph import _fake_browser

from webagentbench import (
    BrowserRunStore,
    BrowserStudy,
    BrowserStudyArchive,
    BrowserStudyStore,
    merge_browser_study_archives,
    write_browser_study_archive,
)
from webagentbench.cli import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"


@contextmanager
def _different_browser(plan):
    with _fake_browser(plan) as (_, execute):
        yield "another-chromium", execute


class PartitionedBrowserStudyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        graph = BrowserStudy.load(EXAMPLE / "study-dag.json")
        source = graph.execution_order()[0]
        self.standalone = replace(source, variant="separate", seed=7)
        self.study = BrowserStudy.from_runs(
            graph.name, (*graph.runs, self.standalone), baseline=graph.baseline
        )
        self.one_member = BrowserStudy.from_runs("single member", (self.standalone,))

    def _directory(self, name, study=None):
        directory = self.root / name
        with BrowserStudyStore(directory, create=True) as store:
            store.initialize(study or self.study)
        return directory

    def _archive(self, directory):
        destination = directory.with_suffix(".zip")
        write_browser_study_archive(directory, destination, allow_partial=True)
        return destination

    def _cli(self, *args):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["benchmark", "study", *map(str, args)]), 0)
        return json.loads(output.getvalue())

    def test_partitioned_dag_merges_to_the_same_bytes_as_serial_execution(self):
        serial = self._directory("serial")
        first, second = (self._directory(name) for name in ("first", "second"))
        layout = self._cli("partitions", first, "--count", 2)
        self.assertEqual([item["planned_cases"] for item in layout["partitions"]], [16, 4])
        planned = [{item["variant"] for item in shard["members"]} for shard in layout["partitions"]]
        self.assertEqual(planned, [{"setup", "left", "right", "join"}, {"separate"}])
        with patch("webagentbench.browser_store._open_chromium", _fake_browser):
            with BrowserStudyStore(serial) as store:
                self.assertEqual(store.prepare()["created"], 5)
                self.assertEqual(store.run()["completed"], 20)
            for index, directory in enumerate((first, second)):
                prepared = self._cli("prepare", directory, "--shard", f"{index}/2")
                self.assertEqual(prepared["prepared"], len(planned[index]))
                worked = self._cli("run", directory, "--shard", f"{index}/2", "--workers", 2)
                self.assertEqual(worked["completed"], layout["partitions"][index]["planned_cases"])
            with BrowserStudyStore(second) as store:
                self.assertEqual(store.run(shard=(2, 3))["claimed"], 0)
        first_archive, second_archive = self._archive(first), self._archive(second)
        merged_path = self.root / "merged.zip"
        cli = self._cli(
            "merge-archives", merged_path, second_archive, first_archive, second_archive
        )
        self.assertEqual(merged_path.read_bytes(), self._archive(serial).read_bytes())
        self.assertEqual(BrowserStudyArchive.load(merged_path).archive_id, cli["archive_id"])

    def test_complementary_cases_are_joined_inside_the_same_run(self):
        source_paths = []
        for index in range(2):
            directory = self._directory(f"case-part-{index}", self.one_member)
            with BrowserStudyStore(directory) as store:
                store.prepare()
            run_path = directory / "runs" / f"{self.standalone.id}.sqlite"
            with (
                patch("webagentbench.browser_store._open_chromium", _fake_browser),
                BrowserRunStore(run_path) as member,
            ):
                self.assertEqual(member.run(shard=(index, 2))["completed"], 2)
            source_paths.append(self._archive(directory))
        destination = self.root / "merged.zip"
        with self.assertRaisesRegex(ValueError, "missing outcomes"):
            merge_browser_study_archives([source_paths[0], source_paths[0]], destination)
        self.assertFalse(destination.exists())
        merge_browser_study_archives(
            [source_paths[0], source_paths[0]], destination, allow_partial=True
        )
        self.assertEqual(BrowserStudyArchive.load(destination).report()["totals"]["missing"], 2)
        merge_browser_study_archives(source_paths, destination)
        merged = BrowserStudyArchive.load(destination)
        self.assertEqual(merged.report()["totals"]["missing"], 0)
        self.assertEqual(
            len(merged.trace(self.standalone.variant, self.standalone.seed).outcomes), 4
        )

    def test_conflicts_and_destination_aliases_preserve_published_data(self):
        sources = []
        for name, study, execute in (
            ("base", self.one_member, _fake_browser),
            ("data-conflict", self.one_member, lambda plan: _fake_browser(plan, different=True)),
            ("browser-conflict", self.one_member, _different_browser),
            ("other-study", self.study, _fake_browser),
        ):
            directory = self._directory(name, study)
            with (
                patch("webagentbench.browser_store._open_chromium", execute),
                BrowserStudyStore(directory) as store,
            ):
                store.prepare()
                store.run()
            sources.append(self._archive(directory))
        destination = self.root / "existing.zip"
        destination.write_bytes(b"previously published")
        for archive, message in zip(
            sources[1:],
            ("Conflicting archived", "different Chromium", "different study identities"),
            strict=True,
        ):
            with self.subTest(archive=archive), self.assertRaisesRegex(ValueError, message):
                merge_browser_study_archives([sources[0], archive], destination)
            self.assertEqual(destination.read_bytes(), b"previously published")
        with self.assertRaisesRegex(ValueError, "separate destination"):
            merge_browser_study_archives(sources[:2], sources[0])
