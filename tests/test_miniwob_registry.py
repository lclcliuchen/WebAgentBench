import json
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from webagentbench import audit_miniwob_registry
from webagentbench.cli import main
from webagentbench.model import fingerprint

_MODULE = "webagentbench.miniwob_registry"
_TASKS = {"one": SimpleNamespace(class_name="One"), "two": SimpleNamespace(class_name="Two")}
_NAMES = {"one": "One", "two": "Two", "three": "Three"}


class MiniWoBRegistryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch(f"{_MODULE}._registered_classes", return_value=_NAMES))
        self.enterContext(patch(f"{_MODULE}._runtime_versions", return_value={"numpy": "sample"}))
        self.enterContext(patch(f"{_MODULE}.TASKS", _TASKS))
        expected = sha256(b"fixture").hexdigest()
        self.required = {
            "one": {"common.js": expected, "page.html": expected},
            "two": {"common.js": expected, "two.html": expected},
        }
        self.enterContext(
            patch(f"{_MODULE}._required_files", side_effect=self.required.__getitem__)
        )

    def test_catalog_digest_and_asset_preflight(self):
        catalog = audit_miniwob_registry()
        self.assertEqual(catalog["registry_classes"], 3)
        self.assertEqual(catalog["supported_classes"], 2)
        self.assertIsNone(catalog["ready_classes"])
        self.assertEqual(
            catalog["registry_report_id"],
            fingerprint({k: v for k, v in catalog.items() if k != "registry_report_id"}),
        )

        (self.root / "common.js").write_bytes(b"fixture")
        (self.root / "two.html").write_bytes(b"changed fixture")
        first = audit_miniwob_registry(self.root)
        self.assertEqual(first["ready_classes"], 0)
        self.assertEqual(first["files"]["page.html"]["status"], "missing")
        self.assertEqual(first["files"]["two.html"]["status"], "digest_mismatch")
        self.assertEqual(first["tasks"]["one"]["fixture_issues"], ["page.html"])
        self.assertEqual(first["tasks"]["two"]["fixture_issues"], ["two.html"])
        self.assertFalse(first["tasks"]["three"]["supported"])

        (self.root / "page.html").write_bytes(b"fixture")
        (self.root / "two.html").write_bytes(b"fixture")
        with redirect_stdout(StringIO()) as result:
            self.assertEqual(main(["benchmark", "miniwob-audit", "--assets", str(self.root)]), 0)
        verified = json.loads(result.getvalue())
        self.assertEqual(verified, audit_miniwob_registry(self.root))
        self.assertEqual(verified["ready_classes"], 2)
        self.assertFalse(verified["tasks"]["three"]["ready"])

    def test_catalog_and_fixture_conflicts_fail(self):
        with self.assertRaisesRegex(ValueError, "asset root"):
            audit_miniwob_registry(self.root / "missing")
        with patch(f"{_MODULE}._registered_classes", return_value={"one": "Wrong"}):
            with self.assertRaisesRegex(ValueError, "adapter class differs"):
                audit_miniwob_registry()
        self.required["two"]["common.js"] = sha256(b"other").hexdigest()
        with self.assertRaisesRegex(ValueError, "disagree on the digest"):
            audit_miniwob_registry()

    def test_directory_in_place_of_fixture_is_classified(self):
        (self.root / "common.js").mkdir()
        audit = audit_miniwob_registry(self.root)
        self.assertEqual(audit["files"]["common.js"]["status"], "unreadable")
