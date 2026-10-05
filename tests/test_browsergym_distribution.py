import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from test_browsergym_merge import _fragments

from webagentbench import BrowserGymTrace
from webagentbench.cli import main


class BrowserGymDistributionTests(unittest.TestCase):
    def test_cli_joins_fragments_and_imports_the_missing_shard_into_a_restored_queue(self):
        reference, fragments = _fragments()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            suite = root / "suite.json"
            suite.write_text(json.dumps(reference.suite.to_dict()), encoding="utf-8")
            first, second = root / "first.json", root / "second.json"
            fragments[0].save(first)
            fragments[1].save(second)
            store, merged = root / "restored.db", root / "merged.json"

            def cli(name, *values):
                with redirect_stdout(StringIO()) as output:
                    main(["benchmark", name, *map(str, values)])
                return json.loads(output.getvalue())

            with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit):
                cli("browsergym-merge", suite, first, first, second)
            self.assertIn("must differ from its inputs", errors.getvalue())
            self.assertEqual(
                cli("browsergym-merge", suite, merged, second, first)["trace_id"], reference.id
            )
            self.assertEqual(BrowserGymTrace.load(merged), reference)
            self.assertTrue(cli("browsergym-restore", suite, first, store)["created"])
            groups = cli("browsergym-partitions", store, "--count", "2")["partitions"]
            self.assertEqual([entry["index"] for entry in groups], [0, 1])
            self.assertEqual(cli("browsergym-import", store, second)["imported"], 1)
            exported = root / "selected.json"
            cli("browsergym-export", store, exported, "--shard", "1/2")
            self.assertEqual(BrowserGymTrace.load(exported), fragments[1])

    def test_cli_dispatch_package_creates_a_second_queue_without_copying_results(self):
        reference, fragments = _fragments()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            suite = root / "suite.json"
            suite.write_text(json.dumps(reference.suite.to_dict()), encoding="utf-8")
            archive = root / "checkpoint.json"
            fragments[0].save(archive)
            source, package, worker = root / "source.db", root / "package.json", root / "worker.db"

            def cli(name, *values):
                with redirect_stdout(StringIO()) as output:
                    main(["benchmark", name, *map(str, values)])
                return json.loads(output.getvalue())

            cli("browsergym-restore", suite, archive, source)
            packed = cli("browsergym-pack", source, package)
            dispatched = cli("browsergym-unpack", package, worker)
            self.assertEqual(packed["workload_id"], dispatched["workload_id"])
            self.assertEqual(cli("browsergym-status", source)["completed"], 1)
            self.assertEqual(dispatched["completed"], 0)
            self.assertEqual(dispatched["queued"], 2)
