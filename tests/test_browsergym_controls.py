import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_browsergym import _cutoff_trace

from webagentbench import BrowserGymRunStore
from webagentbench.cli import main


class BrowserGymControlsTests(unittest.TestCase):
    def test_operator_commands_carry_the_sealed_job_id_across_process_reopens(self):
        trace = _cutoff_trace()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "queue.db"
            with (
                BrowserGymRunStore(path, create=True) as store,
                patch(
                    "webagentbench.browsergym_store._check_dependencies",
                    return_value=trace.to_dict()["runtime"]["packages"],
                ),
            ):
                store.initialize(trace.dataset, trace.plan, trace.suite)

            def command(name, *values):
                with redirect_stdout(StringIO()) as stdout:
                    main(["benchmark", name, str(path), *values])
                return json.loads(stdout.getvalue())

            first = command("browsergym-jobs")["jobs"][0]
            job_id = first["job_id"]
            self.assertEqual(first["state"], "queued")
            self.assertEqual(
                command("browsergym-cancel", job_id), {"job_id": job_id, "changed": True}
            )
            self.assertEqual(command("browsergym-status")["cancelled"], 1)
            self.assertEqual(command("browsergym-cancel", job_id)["changed"], False)
            self.assertEqual(command("browsergym-requeue", job_id)["changed"], True)
            self.assertEqual(command("browsergym-jobs")["jobs"][0]["state"], "queued")
            self.assertEqual(command("browsergym-verify")["control_events"], 2)
