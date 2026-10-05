import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from test_browser_visual import _EXAMPLE, _synthetic

from webagentbench import BrowserVisualEvidence
from webagentbench.cli import main


class BrowserVisualCLITests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def command(self, *arguments, error=None):
        argv = ["benchmark", *map(str, arguments)]
        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            if error is not None:
                with self.assertRaises(SystemExit) as raised:
                    main(argv)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(error, errors.getvalue())
                return None
            status = main(argv)
        self.assertEqual(status, 0, errors.getvalue())
        return json.loads(output.getvalue())

    def test_exported_frame_is_exact_and_failed_exports_preserve_inputs(self):
        evidence = _synthetic()
        archive = self.root / "evidence.zip"
        evidence.save(archive)
        saved = archive.read_bytes()
        output = self.root / "frame.png"
        receipt = self.command("browser-visual-frame", archive, "put-toggle", 2, output)
        self.assertEqual(receipt["evidence_id"], evidence.id)
        self.assertEqual(output.read_bytes(), evidence.png("put-toggle", 2))
        self.assertEqual(receipt["bytes"], output.stat().st_size)

        self.command(
            "browser-visual-frame", archive, "put-toggle", 9, output, error="No visual frame"
        )
        self.assertEqual(output.read_bytes(), evidence.png("put-toggle", 2))
        alias = self.root / "archive-link.png"
        alias.hardlink_to(archive)
        self.command(
            "browser-visual-frame", archive, "put-toggle", 2, alias, error="differ from its inputs"
        )
        self.assertEqual(alias.read_bytes(), saved)
        self.assertEqual(archive.read_bytes(), saved)

        blocked = self.root / "directory.png"
        blocked.mkdir()
        files = set(self.root.iterdir())
        self.command(
            "browser-visual-frame", archive, "put-toggle", 2, blocked, error="directory.png"
        )
        self.assertEqual(set(self.root.iterdir()), files)
        self.assertTrue(blocked.is_dir())

    def test_capture_protects_the_exact_fixtures_it_loads(self):
        fixtures = self.root / "fixtures"
        shutil.copytree(_EXAMPLE, fixtures)
        original = fixtures / "fixture.css"
        saved = original.read_bytes()
        alias = self.root / "fixture-link.zip"
        alias.hardlink_to(original)
        self.command(
            "browser-capture",
            _EXAMPLE / "dataset.json",
            _EXAMPLE / "plan.json",
            _EXAMPLE / "spec.json",
            alias,
            "--fixture-root",
            fixtures,
            error="differ from its inputs",
        )
        self.assertEqual(original.read_bytes(), saved)
        self.assertEqual(alias.read_bytes(), saved)

    @unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "Chromium fixture test")
    def test_cli_captures_and_replays_verified_pixels(self):
        archive = self.root / "evidence.zip"
        capture = self.command(
            "browser-capture",
            _EXAMPLE / "dataset.json",
            _EXAMPLE / "plan.json",
            _EXAMPLE / "spec.json",
            archive,
        )
        evidence = BrowserVisualEvidence.load(archive)
        self.assertEqual(capture, evidence.to_dict())
        compared = self.command("browser-compare-visual", archive, archive)
        replayed = self.command("browser-replay-visual", archive)
        self.assertEqual(len(replayed["frames"]), 3)
        for result in (compared, replayed):
            self.assertEqual([frame["different_pixels"] for frame in result["frames"]], [0, 0, 0])
