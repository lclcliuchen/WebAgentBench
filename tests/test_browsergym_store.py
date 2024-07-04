import json
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _FIXTURE, _cutoff_trace

from agentlab import BrowserGymRunStore, BrowserGymTrace
from agentlab.browsergym import _case_evidence, _identity, _Images
from agentlab.browsergym_store import _evidence_id
from agentlab.cli import main
from agentlab.model import json_text


class BrowserGymStoreTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "browsergym.db"
        self.store = self.enterContext(BrowserGymRunStore(self.path, create=True))
        self.trace = _cutoff_trace()
        self.report = self.trace.to_dict()
        case = self.trace.suite.cases[0]
        self.suite = replace(
            self.trace.suite,
            cases=(case, replace(case, case_id="second-cutoff", seed=case.seed + 1)),
        )
        self.enterContext(
            patch(
                "agentlab.browsergym_store._check_dependencies",
                return_value=self.report["runtime"]["packages"],
            )
        )
        self.started, self.executed = [], []
        self.enterContext(patch("agentlab.browsergym_store._open_browsergym", self.browser_session))

    def initialize(self):
        return self.store.initialize(self.trace.dataset, self.trace.plan, self.suite)

    def execute(self, case, add_image):
        self.executed.append(case.case_id)
        row = self.report["cases"][0]
        image_id = row["reset"]["image_id"]
        add_image(image_id, self.trace.png(image_id))
        return {"reset": row["reset"], "steps": row["steps"]}

    @contextmanager
    def browser_session(self, plan):
        self.started.append(plan.id)
        yield self.report["runtime"]["chromium"], self.execute

    def test_seals_inputs_and_exports_native_trace_in_suite_order(self):
        self.assertTrue(self.initialize())
        self.assertFalse(self.initialize())
        with self.assertRaisesRegex(ValueError, "different workload"):
            self.store.initialize(self.trace.dataset, self.trace.plan, self.trace.suite)
        self.assertEqual(self.store.status()["queued"], 2)
        self.assertEqual(self.store.verify()["completed"], 0)
        with self.assertRaisesRegex(ValueError, "pending"):
            self.store.export()
        self.assertEqual(self.store.run(limit=0)["claimed"], 0)
        self.assertEqual(self.started, [])

        self.assertEqual(self.store.run(limit=1), {"claimed": 1, "completed": 1, "discarded": 0})
        self.assertEqual(self.store.verify()["completed"], 1)
        with BrowserGymRunStore(self.path) as resumed:
            self.assertEqual(resumed.run(), {"claimed": 1, "completed": 1, "discarded": 0})
            archive = resumed.export()
        self.assertEqual(self.started, [self.trace.plan.id] * 2)
        self.assertEqual(self.executed, [case.case_id for case in self.suite.cases])
        self.assertEqual(self.store.status()["images"], 1)
        self.assertEqual(self.store.run()["claimed"], 0)
        self.assertEqual(len(self.started), 2)

        images, cases = _Images(), []
        for case in self.suite.cases:
            cases.append(_case_evidence(case, self.execute(case, images.add)))
        expected = _identity(
            self.trace.dataset, self.trace.plan, self.suite, self.report["runtime"], cases
        )
        self.assertEqual(archive.to_dict(), expected)
        path = self.path.with_name("archive.json")
        archive.save(path)
        self.assertEqual(BrowserGymTrace.load(path).to_dict(), expected)

    def test_expired_worker_cannot_publish_a_reclaimed_case(self):
        self.initialize()
        runtime = self.store._bind_chromium(
            self.store.status()["workload_id"], self.report["runtime"]["chromium"]
        )
        with patch("agentlab.browsergym_store._now_ms", return_value=1_000):
            first = self.store._claim_next(self.suite, 1)
            self.assertEqual(self.store.status()["leased"], 1)
        with (
            patch("agentlab.browsergym_store._now_ms", return_value=2_000),
            BrowserGymRunStore(self.path) as resumed,
        ):
            self.assertEqual(resumed.status()["expired"], 1)
            current = resumed._claim_next(self.suite, 90)
            self.assertEqual(current.position, first.position)
            self.assertNotEqual(current.token, first.token)
            images = _Images()
            row = _case_evidence(self.suite.cases[0], self.execute(self.suite.cases[0], images.add))
            self.assertFalse(self.store._commit(first, runtime, row, images))
            self.assertEqual(resumed.status()["images"], 0)
            self.assertTrue(resumed._commit(current, runtime, row, images))
        self.assertEqual(self.store.verify()["completed"], 1)

    def test_interrupted_worker_releases_claim_and_incompatible_browser_is_rejected(self):
        self.initialize()
        with patch.object(self, "execute", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.store.run(limit=1)
        self.assertEqual(self.store.status()["leased"], 0)
        self.assertEqual(self.store.verify()["completed"], 0)
        with patch.dict(self.report["runtime"], {"chromium": "other-build"}):
            with self.assertRaisesRegex(ValueError, "requires Chromium test-core"):
                self.store.run(limit=1)
        self.assertEqual(self.store.run(limit=1)["completed"], 1)

    def test_rejects_tampered_screenshots_and_workload_fixtures(self):
        self.initialize()
        self.store.run()
        self.store.connection.execute("UPDATE images SET content = ?", (b"wrong-png",))
        with self.assertRaisesRegex(ValueError, "image checksum"):
            self.store.export()
        self.store.connection.execute(
            "UPDATE fixtures SET content = ? WHERE path = ?", (b"wrong-html", "stock.html")
        )
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.store.verify()

    def test_export_revalidates_native_episode_evidence_even_with_updated_checksum(self):
        self.initialize()
        self.store.run()
        evidence, runtime = self.store.connection.execute(
            "SELECT evidence, runtime_id FROM cases CROSS JOIN workload WHERE position = 0"
        ).fetchone()
        changed = json.loads(evidence)
        changed["steps"][-1]["reward"] = 1.0
        self.store.connection.execute(
            "UPDATE cases SET evidence = ?, evidence_id = ? WHERE position = 0",
            (json_text(changed), _evidence_id(runtime, 0, changed)),
        )
        with self.assertRaisesRegex(ValueError, "reward"):
            self.store.export()

    def test_cli_refuses_to_overwrite_database_journal_and_manifest(self):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            with self.assertRaises(SystemExit) as refused:
                main(
                    [
                        "benchmark",
                        "browsergym-init",
                        str(_FIXTURE / "dataset.json"),
                        str(_FIXTURE / "plan.json"),
                        str(_FIXTURE / "suite.json"),
                        str(_FIXTURE / "plan.json"),
                    ]
                )
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("output must differ", errors.getvalue())
        self.initialize()
        sidecar = str(self.path) + "-journal"
        with redirect_stdout(output), redirect_stderr(errors):
            with self.assertRaises(SystemExit) as refused:
                main(["benchmark", "browsergym-export", str(self.path), sidecar])
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("BrowserGym trace output must differ", errors.getvalue())
