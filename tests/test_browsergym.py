import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from threading import Thread

from test_browser_visual import _png

from webagentbench import (
    BenchmarkDataset,
    BrowserGymSuite,
    BrowserGymTrace,
    BrowserPlan,
    decode_viewport_png,
    replay_browsergym_trace,
    run_browsergym_suite,
)
from webagentbench.browsergym import _binding, _identity, _Images, _verify_trace
from webagentbench.browsergym_runtime import _VERSIONS
from webagentbench.cli import main
from webagentbench.model import fingerprint

_FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "browsergym"


def _inputs(root=_FIXTURE):
    return (
        BenchmarkDataset.load(root / "dataset.json"),
        BrowserPlan.load(root / "plan.json"),
        BrowserGymSuite.load(root / "suite.json"),
    )


def _cutoff_trace():
    dataset, plan, source = _inputs()
    case = source.cases[2]
    suite = BrowserGymSuite(plan.id, (case,))
    images = _Images()
    data = _png(320, 200, (b"\0" + b"\x10\x20\x30" * 320) * 200)
    digest = sha256(data).hexdigest()
    images.add(digest, data)

    def observation(count):
        return {
            "page": "stock.html",
            "values": {"count": count, "receipt": "pending", "requested": 3, "state": "working"},
            "status": "in_progress",
            "answer": None,
            "accessibility": [{"role": "button", "name": "Add one unit"}],
            "image_id": digest,
        }

    steps = [
        {
            "action": "add",
            "observation": observation(index),
            "reward": 0.0,
            "terminated": False,
            "truncated": index == 2,
        }
        for index in (1, 2)
    ]
    report = _identity(
        dataset,
        plan,
        suite,
        {
            "packages": {**_VERSIONS, "numpy": "test-numpy", "pillow": "test-pillow"},
            "chromium": "test-core",
        },
        [{**_binding(case), "reset": observation(0), "steps": steps, "end": "time_limit"}],
    )
    return _verify_trace(dataset, plan, suite, report, images)


class BrowserGymTraceTests(unittest.TestCase):
    def test_suite_requires_local_registrations_bounded_seeds_and_typed_actions(self):
        _, plan, suite = _inputs()
        for field, value, message in (
            ("registration", "browsergym/workarena-local-v0", "declared WebAgentBench local"),
            ("seed", True, "BrowserGym seed"),
            ("seed", 2**32, "BrowserGym seed"),
            ("max_steps", 0, "step budget"),
            ("timeout_ms", 20_001, "timeout"),
            ("task_id", "unlisted", "planned task and budget"),
            ("script", ["unavailable"], "undeclared action ID"),
            (
                "actions",
                [{"id": "add", "action": {"type": "unsupported", "target": "count"}}],
                "Browser action must be",
            ),
        ):
            data = suite.to_dict()
            data["cases"][0][field] = value
            with (
                self.subTest(field=field, value=value),
                self.assertRaisesRegex(ValueError, message),
            ):
                BrowserGymSuite.from_dict(data).require_plan(plan)
        suite.require_plan(plan)

    def test_archive_rechecks_step_contract_and_uses_sealed_png_assets(self):
        trace = _cutoff_trace()
        screenshot = trace.to_dict()["cases"][0]["reset"]["image_id"]
        self.assertEqual(
            decode_viewport_png(trace.png(screenshot)).rgba[:4], bytes((16, 32, 48, 255))
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, repack, forged = (
                root / name for name in ("trace.json", "repack.json", "forged.json")
            )
            trace.save(source)
            verified = BrowserGymTrace.load(source)
            verified.save(repack)
            self.assertEqual(source.read_bytes(), repack.read_bytes())

            self.assertEqual(replay_browsergym_trace(verified)["verified_images"], 1)
            for mutation, message in (
                (
                    lambda data: data["trace"]["cases"][0]["steps"][0].update(reward=1.0),
                    "reward or termination",
                ),
                (
                    lambda data: data["trace"]["cases"][0]["steps"][1].update(truncated=False),
                    "reward or termination",
                ),
                (lambda data: data["trace"]["cases"][0].update(seed=44), "budget, or seed differs"),
                (
                    lambda data: data["trace"]["cases"][0]["reset"].update(image_id="0" * 64),
                    "unavailable PNG",
                ),
                (lambda data: data["images"].update({screenshot: "AA=="}), "checksum or encoding"),
            ):
                with self.subTest(message=message):
                    data = json.loads(source.read_bytes())
                    mutation(data)
                    report = data["trace"]
                    report.pop("trace_id")
                    report["trace_id"] = fingerprint(report)
                    forged.write_text(json.dumps(data), encoding="ascii")
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserGymTrace.load(forged)
            self.assertEqual(source.read_bytes(), repack.read_bytes())

    def test_cli_checks_the_archive_and_refuses_output_aliases_without_chromium(self):
        trace = _cutoff_trace()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "archive.json"
            trace.save(output)
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main(["benchmark", "browsergym-replay", str(output)]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["trace_id"], trace.id)
            asset = _FIXTURE / "stock.js"
            original = asset.read_bytes()
            with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as stopped:
                main(
                    [
                        "benchmark",
                        "browsergym",
                        *(
                            str(_FIXTURE / name)
                            for name in ("dataset.json", "plan.json", "suite.json")
                        ),
                        str(asset),
                    ]
                )
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("BrowserGym output must differ", stderr.getvalue())
            self.assertEqual(asset.read_bytes(), original)


@unittest.skipUnless(
    os.environ.get("WEBAGENTBENCH_TEST_BROWSERGYM") == "1", "BrowserGym Core fixture test"
)
class BrowserGymChromiumTests(unittest.TestCase):
    def test_native_screenshots_accessibility_and_gym_termination_rerun(self):
        dataset, plan, suite = _inputs()
        trace = run_browsergym_suite(dataset, plan, suite)
        report = trace.to_dict()
        self.assertEqual(
            {name: report["runtime"]["packages"][name] for name in _VERSIONS}, _VERSIONS
        )
        cases = {case["id"]: case for case in report["cases"]}
        for key, expected in (
            ("stock-success", (1.0, True, False, "success")),
            ("stock-limit-success", (1.0, True, True, "success")),
            ("stock-cutoff", (0.0, False, True, "in_progress")),
            ("routing-success", (1.0, True, False, "success")),
            ("routing-wrong", (0.0, True, False, "wrong_action")),
        ):
            last = cases[key]["steps"][-1]
            self.assertEqual(
                (
                    last["reward"],
                    last["terminated"],
                    last["truncated"],
                    last["observation"]["status"],
                ),
                expected,
            )
        self.assertEqual(cases["stock-success"]["reset"]["values"]["requested"], 2)
        self.assertEqual(cases["stock-cutoff"]["reset"]["values"]["requested"], 3)
        self.assertIn(
            {"role": "combobox", "name": "Choose a depot"},
            cases["routing-success"]["reset"]["accessibility"],
        )
        image = trace.png(cases["routing-success"]["reset"]["image_id"])
        pixels = decode_viewport_png(image)
        self.assertEqual((pixels.width, pixels.height), (320, 200))
        self.assertEqual(sha256(image).hexdigest(), cases["routing-success"]["reset"]["image_id"])

        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "suite.json"
            trace.save(archive)
            replay = replay_browsergym_trace(BrowserGymTrace.load(archive), rerun=True)
            self.assertTrue(replay["rerun"]["equal"])

    def test_local_browsergym_context_blocks_a_loopback_network_probe(self):
        visits = []

        class Probe(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                visits.append(self.path)
                self.send_response(200)
                self.end_headers()

        with (
            tempfile.TemporaryDirectory() as directory,
            ThreadingHTTPServer(("127.0.0.1", 0), Probe) as trap,
        ):
            worker = Thread(target=trap.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            try:
                root = Path(directory) / "fixtures"
                shutil.copytree(_FIXTURE, root)
                endpoint = f"http://127.0.0.1:{trap.server_port}/fixture-probe"
                script = root / "stock.js"
                script.write_text(
                    script.read_text(encoding="utf-8")
                    + f"""
const probe = document.createElement("span");
probe.setAttribute("data-testid", "probe");
probe.textContent = "pending";
document.body.append(probe);
fetch({json.dumps(endpoint)}).then(
  () => {{ probe.textContent = "reached"; }},
  () => {{ probe.textContent = "blocked"; }}
);
""",
                    encoding="utf-8",
                )
                manifest = json.loads((root / "plan.json").read_bytes())
                for item in manifest["fixtures"]:
                    if item["path"] == "stock.js":
                        item["sha256"] = sha256(script.read_bytes()).hexdigest()
                task = next(task for task in manifest["tasks"] if task["id"] == "stock")
                task["observations"].append({"name": "probe", "type": "text", "target": "probe"})
                (root / "plan.json").write_text(json.dumps(manifest), encoding="ascii")
                plan = BrowserPlan.load(root / "plan.json")
                source = BrowserGymSuite.load(root / "suite.json").to_dict()
                case = source["cases"][0]
                case.pop("script")
                blocked = {"source": "dom", "observation": "probe", "op": "eq", "value": "blocked"}
                case["policy"] = {
                    "schema_version": 1,
                    "rules": [
                        {
                            "when": [
                                blocked,
                                {
                                    "source": "dom",
                                    "observation": "count",
                                    "op": "lt",
                                    "value_from": "requested",
                                },
                            ],
                            "action": "add",
                        },
                        {
                            "when": [
                                blocked,
                                {
                                    "source": "dom",
                                    "observation": "count",
                                    "op": "eq",
                                    "value_from": "requested",
                                },
                            ],
                            "action": "record",
                        },
                    ],
                }
                suite = BrowserGymSuite.from_dict({**source, "plan_id": plan.id, "cases": [case]})
                run = run_browsergym_suite(
                    BenchmarkDataset.load(root / "dataset.json"), plan, suite
                )
                case = run.to_dict()["cases"][0]
                self.assertEqual(case["reset"]["values"]["probe"], "blocked")
                self.assertEqual([step["decision"]["rule"] for step in case["steps"]], [0, 0, 1])
                self.assertEqual(case["steps"][-1]["reward"], 1.0)
                self.assertEqual(visits, [])
            finally:
                trap.shutdown()
                worker.join()


if __name__ == "__main__":
    unittest.main()
