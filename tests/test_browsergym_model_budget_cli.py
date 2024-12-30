import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from agentlab import BrowserGymTokenBudget
from agentlab.cli import main


class BrowserGymTokenBudgetCLITests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "examples" / "browsergym"
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "model.json"
        self.command = [
            "benchmark",
            "browsergym-model-http",
            str(source / "dataset.json"),
            str(source / "plan.json"),
            str(source / "suite.json"),
            str(self.output),
            "--endpoint",
            "http://127.0.0.1:9/model",
            "--model",
            "budget-test",
        ]

    def test_run_and_case_thresholds_forward_as_one_verified_budget(self):
        with patch("agentlab.cli.run_browsergym_model") as run, redirect_stdout(StringIO()):
            run.return_value.summary.return_value = {"model_calls": 0}
            self.assertEqual(
                main(
                    [
                        *self.command,
                        "--max-reported-tokens",
                        "0",
                        "--max-case-reported-tokens",
                        "12",
                    ]
                ),
                0,
            )
        self.assertEqual(run.call_args.kwargs["token_budget"], BrowserGymTokenBudget(0, 12))
        run.return_value.save.assert_called_once_with(self.output)

    def test_invalid_threshold_does_not_run_the_browser(self):
        with (
            patch("agentlab.cli.run_browsergym_model") as run,
            redirect_stderr(StringIO()) as error,
            self.assertRaises(SystemExit),
        ):
            main([*self.command, "--max-reported-tokens", "999999999999"])
        self.assertIn("token thresholds must be integers", error.getvalue())
        self.assertFalse(self.output.exists())
        run.assert_not_called()
