import tempfile
import unittest
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from json import loads
from pathlib import Path
from unittest.mock import PropertyMock, patch

from test_miniwob_store import BODY, FIXTURE, PACKAGES, _case, _suite

from webagentbench import (
    MiniWoBRunStore,
    MiniWoBSuite,
    MiniWoBWorkload,
    partition_miniwob_suite,
)
from webagentbench.cli import main


class MiniWoBWorkloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assets = self.root / "assets"
        target = self.assets / FIXTURE
        target.parent.mkdir(parents=True)
        target.write_bytes(BODY)
        self.digest = sha256(BODY).hexdigest()
        self.enterContext(
            patch.object(
                MiniWoBSuite,
                "assets",
                new_callable=PropertyMock,
                side_effect=lambda: {FIXTURE: self.digest},
            )
        )
        self.suite = _suite([_case("first", 42), _case("second", 73)])
        self.workload = MiniWoBWorkload.from_inputs(self.suite, self.assets, PACKAGES)

    def test_round_trip_preserves_pinned_fixtures_without_accessing_the_asset_directory(self):
        path = self.root / "workload.json"
        copy = self.root / "copy.json"
        self.workload.save(path)
        self.assets.rename(self.root / "relocated")
        loaded = MiniWoBWorkload.load(path)
        self.assertEqual(loaded.id, self.workload.id)
        self.assertEqual(loaded.suite, self.suite)
        self.assertEqual(loaded.packages, PACKAGES)
        self.assertEqual(loaded.fixtures, {FIXTURE: BODY})
        loaded.save(copy)
        self.assertEqual(path.read_bytes(), copy.read_bytes())

    def test_package_rejects_missing_changed_or_unpinned_fixture_bodies(self):
        document = self.workload.to_dict()
        document["fixtures"] = {}
        with self.assertRaisesRegex(ValueError, "fixture checksums differ"):
            MiniWoBWorkload.from_dict(document)
        document = self.workload.to_dict()
        document["fixtures"][self.digest] = b64encode(b"changed fixture").decode("ascii")
        with self.assertRaisesRegex(ValueError, "checksum or encoding"):
            MiniWoBWorkload.from_dict(document)
        document = self.workload.to_dict()
        document["assets"][FIXTURE] = "0" * 64
        with self.assertRaisesRegex(ValueError, "asset pins differ"):
            MiniWoBWorkload.from_dict(document)
        document = self.workload.to_dict()
        document["workload_id"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "identity differs"):
            MiniWoBWorkload.from_dict(document)

    def test_portable_workload_initializes_the_same_queue_without_optional_dependencies(self):
        first, second = self.root / "first.sqlite", self.root / "second.sqlite"
        path = self.root / "dispatch.json"
        with (
            patch("webagentbench.miniwob_store._runtime_versions", return_value=PACKAGES),
            MiniWoBRunStore(first, create=True) as store,
        ):
            self.assertTrue(store.initialize(self.suite, self.assets))
            expected = store.preview(limit=1)
            original = store.workload()
        self.assertEqual(original.id, expected["workload_id"])
        original.save(path)
        self.assets.rename(self.root / "moved")
        with (
            patch(
                "webagentbench.miniwob_store._runtime_versions",
                side_effect=AssertionError("restoring a portable workload is offline"),
            ),
            MiniWoBRunStore(second, create=True) as store,
        ):
            workload = MiniWoBWorkload.load(path)
            self.assertTrue(store.initialize_from_workload(workload))
            self.assertFalse(store.initialize_from_workload(workload))
            self.assertEqual(store.preview(limit=1), expected)
            self.assertEqual(store.workload().to_dict(), original.to_dict())
            self.assertEqual(store.verify()["fixtures"], 1)

    def test_cli_packages_and_unpacks_the_official_workload_without_overwriting_its_input(self):
        source = self.root / "source.sqlite"
        target = self.root / "worker.sqlite"
        path = self.root / "official.json"
        with MiniWoBRunStore(source, create=True) as store:
            store.initialize_from_workload(self.workload)
        before = source.read_bytes()
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as rejected:
            main(["benchmark", "miniwob-pack", str(source), str(source)])
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("output must differ from its inputs", stderr.getvalue())
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-pack", str(source), str(path)])
        self.assertEqual(loads(stdout.getvalue())["workload_id"], self.workload.id)
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-unpack", str(path), str(target)])
        restored = loads(stdout.getvalue())
        self.assertTrue(restored["created"])
        self.assertEqual(restored["queued"], 2)
        self.assertEqual(restored["workload_id"], self.workload.id)
        self.assertEqual(source.read_bytes(), before)

    def test_shards_preserve_the_case_order_and_include_their_own_pinned_fixtures(self):
        text_path = "miniwob/enter-text.html"
        text_body = b"separate local text fixture bytes"
        (self.assets / text_path).write_bytes(text_body)
        blobs = {"click-button": (FIXTURE, BODY), "enter-text": (text_path, text_body)}

        def assets_for(suite):
            return {
                path: sha256(body).hexdigest()
                for path, body in (blobs[case.task] for case in suite.cases)
            }

        suite = _suite([_case("first", 42), _case("second", 73, task="enter-text")])
        with patch.object(MiniWoBSuite, "assets", property(assets_for)):
            whole = MiniWoBWorkload.from_inputs(suite, self.assets, PACKAGES)
            for index, (fixture, body) in enumerate(blobs.values()):
                shard = whole.partition((index, 2))
                self.assertEqual(shard.suite, partition_miniwob_suite(suite, (index, 2)))
                self.assertEqual(shard.fixtures, {fixture: body})
                self.assertEqual(shard.packages, whole.packages)
                self.assertEqual(MiniWoBWorkload.from_dict(shard.to_dict()).id, shard.id)
            with self.assertRaisesRegex(ValueError, "shard count exceeds"):
                whole.partition((0, 3))

    def test_cli_packs_a_standalone_shard_and_reports_its_origin(self):
        source = self.root / "source.sqlite"
        output = self.root / "part.json"
        with MiniWoBRunStore(source, create=True) as store:
            store.initialize_from_workload(self.workload)
        with redirect_stdout(StringIO()) as stdout:
            main(["benchmark", "miniwob-pack", str(source), str(output), "--shard", "1/2"])
        package = MiniWoBWorkload.load(output)
        self.assertEqual(package.suite, partition_miniwob_suite(self.suite, (1, 2)))
        self.assertEqual(
            loads(stdout.getvalue()),
            {
                "cases": 1,
                "fixtures": 1,
                "shard": [1, 2],
                "source_workload_id": self.workload.id,
                "suite_id": package.suite.id,
                "workload_id": package.id,
            },
        )
