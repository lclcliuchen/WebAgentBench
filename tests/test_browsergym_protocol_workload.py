import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _cutoff_trace, _inputs
from test_browsergym_protocol import _blocked_definition

from webagentbench import (
    BrowserGymProtocol,
    BrowserGymProtocolStore,
    BrowserGymProtocolWorkload,
    BrowserGymWorkload,
)
from webagentbench.cli import main


class BrowserGymProtocolWorkloadTests(unittest.TestCase):
    def setUp(self):
        self.dataset, self.plan, _ = _inputs()
        self.protocol = BrowserGymProtocol.from_dict(_blocked_definition())
        self.packages = _cutoff_trace().to_dict()["runtime"]["packages"]
        self.workload = BrowserGymProtocolWorkload.from_inputs(
            self.protocol, "evaluation", self.dataset, self.plan, self.packages
        )

    def test_reopens_the_exact_workload_and_derives_each_original_block(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workload.json"
            self.workload.save(path)
            loaded = BrowserGymProtocolWorkload.load(path)
            self.assertEqual(loaded.to_dict(), self.workload.to_dict())
            self.assertEqual(loaded.id, self.workload.id)
            for block, study in enumerate(self.protocol.studies("evaluation")):
                expected = BrowserGymWorkload.from_inputs(
                    self.dataset, self.plan, study.schedule(), self.packages
                )
                self.assertEqual(loaded.workload(block).to_dict(), expected.to_dict())

    def test_rejects_a_valid_workload_for_the_wrong_block_or_workspace_identity(self):
        document = self.workload.to_dict()
        document["first"] = self.workload.workload(1).to_dict()
        with self.assertRaisesRegex(ValueError, "first planned block"):
            BrowserGymProtocolWorkload.from_dict(document)
        document = self.workload.to_dict()
        document["workspace_id"] = "other workspace"
        with self.assertRaisesRegex(ValueError, "identity differs"):
            BrowserGymProtocolWorkload.from_dict(document)
        document["format"] = "other format"
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            BrowserGymProtocolWorkload.from_dict(document)

    def test_block_index_uses_the_sealed_phase_bounds(self):
        for invalid in (-1, False, 4, "0"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "from 0 to 3"):
                self.workload.workload(invalid)

    def test_cli_packages_and_reopens_one_phase_without_touching_its_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            replacement = Path(directory) / "replacement"
            package = Path(directory) / "workload.json"
            with BrowserGymProtocolStore(source, create=True) as store:
                store.initialize_from_workload(self.workload)
            catalog = source / "protocol.sqlite"
            original = catalog.read_bytes()
            with (
                redirect_stderr(StringIO()) as stderr,
                self.assertRaises(SystemExit) as stopped,
            ):
                main(["benchmark", "browsergym-protocol-pack", str(source), str(catalog)])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("output must differ from its inputs", stderr.getvalue())
            with redirect_stdout(StringIO()) as output:
                main(["benchmark", "browsergym-protocol-pack", str(source), str(package)])
            self.assertEqual(json.loads(output.getvalue())["blocks"], 4)
            with (
                patch(
                    "webagentbench.browsergym_protocol_store._check_dependencies",
                    side_effect=AssertionError("portable workload setup is offline"),
                ),
                redirect_stdout(StringIO()) as output,
            ):
                main(
                    [
                        "benchmark",
                        "browsergym-protocol-init-workload",
                        str(package),
                        str(replacement),
                    ]
                )
            self.assertEqual(json.loads(output.getvalue())["workspace_id"], self.workload.id)
            self.assertEqual(catalog.read_bytes(), original)
            self.assertFalse((replacement / "blocks").exists())
