import json
import os
import shutil
import tempfile
import unittest
from base64 import b64decode
from contextlib import redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from test_browser_policy_http import (
    _answer,
    _choice,
    _json,
    _reply,
    _request,
    _server,
    _test_tls_context,
)
from test_browser_visual import _flat_png

from webagentbench import (
    BenchmarkDataset,
    BrowserPlan,
    BrowserPolicyEvidence,
    BrowserPolicyHTTPError,
    BrowserPolicyImage,
    BrowserPolicySpec,
    BrowserPolicyViewport,
    HTTPBrowserPolicyProvider,
    decode_viewport_png,
    evaluate_predictions,
    replay_browser_policy,
    run_browser_policy,
)
from webagentbench.browser_policy_visual import _policy_screenshot
from webagentbench.cli import main
from webagentbench.model import fingerprint

_FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "browser" / "policy-visual"
_TOKEN = "synthetic-vision-bearer"


def _inputs():
    dataset = BenchmarkDataset.load(_FIXTURE / "dataset.json")
    plan = BrowserPlan.load(_FIXTURE / "plan.json")
    return dataset, plan, BrowserPolicySpec.load(_FIXTURE / "spec.json", plan=plan)


def _swatch_model(handler, request):
    action = "choose-red"
    if isinstance(handler.user_content, list):
        url = handler.user_content[1]["image_url"]["url"]
        png = b64decode(url.removeprefix("data:image/png;base64,"), validate=True)
        pixels = decode_viewport_png(png)
        offset = 4 * (40 * pixels.width + 40)
        expected = {
            b"\xc8\x37\x37\xff": "choose-red",
            b"\x21\x5b\xc5\xff": "choose-blue",
        }
        action = expected[pixels.rgba[offset : offset + 4]]
    body = _json(
        {**_answer(_json(_choice(request, action)).decode("ascii")), "provider_debug": _TOKEN}
    )
    _reply(handler, body, length=len(body))


class VisualPolicyTests(unittest.TestCase):
    def test_screenshot_identity_changes_the_request_and_validates_dimensions_and_size(self):
        viewport = BrowserPolicyViewport(64, 64)
        raw = _flat_png()
        image = BrowserPolicyImage(viewport, raw)
        request = _request()
        visual = replace(request, image=image)
        self.assertEqual(visual.to_dict()["image"]["sha256"], sha256(raw).hexdigest())
        self.assertNotEqual(visual.id, request.id)
        different = replace(visual, image=BrowserPolicyImage(viewport, _flat_png(b"\x33\x24\x13")))
        self.assertNotEqual(visual.id, different.id)
        with self.assertRaisesRegex(ValueError, "dimensions differ"):
            BrowserPolicyImage(BrowserPolicyViewport(65, 64), raw)
        with self.assertRaisesRegex(ValueError, "PNG byte budget"):
            BrowserPolicyImage(viewport, b"a" * ((256 << 10) + 1))
        for width, height in ((True, 64), (32, 32), (768, 768), (769, 64)):
            with (
                self.subTest(width=width, height=height),
                self.assertRaisesRegex(ValueError, "Policy viewport"),
            ):
                BrowserPolicyViewport(width, height)
        page = SimpleNamespace(url="https://other-fixture.invalid/fixture.html")
        with self.assertRaisesRegex(ValueError, "verified local fixture URL"):
            _policy_screenshot(page, "fixture.html", None, (), monotonic() + 1)

    def test_wire_budget_rejects_before_the_transport_opens(self):
        png = BrowserPolicyImage(BrowserPolicyViewport(64, 64), _flat_png())
        provider = HTTPBrowserPolicyProvider("http://127.0.0.1:1/chat", "bounded-fixture")
        with patch("webagentbench.browser_policy_http._MAX_HTTP_REQUEST_BYTES", 32):
            with patch.object(provider, "_request") as transport:
                with self.assertRaisesRegex(BrowserPolicyHTTPError, "wire byte budget"):
                    provider.predict(replace(_request(), image=png))
                transport.assert_not_called()


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "Chromium fixture test")
class VisualPolicyChromiumTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL for a synthetic TLS certificate")
    def test_screenshot_changes_the_model_choice_on_identical_dom_observations(self):
        dataset, _, _ = _inputs()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            context, certificate = _test_tls_context(root)
            text_out, visual_out = root / "text.json", root / "visual.json"
            with _server(_swatch_model, tls_context=context) as (host, exchanges):
                with patch.dict(
                    os.environ,
                    {"SSL_CERT_FILE": str(certificate), "WEBAGENTBENCH_VISUAL_TEST_KEY": _TOKEN},
                ):
                    for path, options in (
                        (text_out, []),
                        (visual_out, ["--visual-viewport", "320x200"]),
                    ):
                        command = [
                            "benchmark",
                            "browser-policy-http",
                            str(_FIXTURE / "dataset.json"),
                            str(_FIXTURE / "plan.json"),
                            str(_FIXTURE / "spec.json"),
                            str(path),
                            "--endpoint",
                            host,
                            "--model",
                            "synthetic-color",
                            "--api-key-env",
                            "WEBAGENTBENCH_VISUAL_TEST_KEY",
                            *options,
                        ]
                        with redirect_stdout(StringIO()) as log:
                            self.assertEqual(main(command), 0)
                        self.assertNotIn(_TOKEN, log.getvalue())
                        self.assertNotIn(_TOKEN.encode("ascii"), path.read_bytes())
                        self.assertNotIn(host.encode("ascii"), path.read_bytes())

            text, visual = BrowserPolicyEvidence.load(text_out), BrowserPolicyEvidence.load(
                visual_out
            )
            self.assertIsNone(text.viewport)
            self.assertEqual(visual.viewport, BrowserPolicyViewport(320, 200))
            self.assertEqual([c.action_id for c in text.calls], ["choose-red", "choose-red"])
            self.assertEqual([c.action_id for c in visual.calls], ["choose-red", "choose-blue"])
            self.assertEqual(
                evaluate_predictions(dataset, text.run.predictions)["metrics"]["passed"], 1
            )
            self.assertEqual(
                evaluate_predictions(dataset, visual.run.predictions)["metrics"]["passed"], 2
            )
            self.assertEqual(
                text.calls[1].request.observations, visual.calls[1].request.observations
            )
            self.assertEqual(text.calls[1].request.observations, text.calls[0].request.observations)
            self.assertEqual(len(exchanges), 4)
            self.assertTrue(all(auth == f"Bearer {_TOKEN}" for _, auth, _ in exchanges))

            images = []
            for exchange, call in zip(exchanges[2:], visual.calls, strict=True):
                content = exchange[2]["messages"][1]["content"]
                self.assertEqual([part["type"] for part in content], ["text", "image_url"])
                request = json.loads(content[0]["text"])
                self.assertEqual(request, call.request.to_dict())
                png = b64decode(
                    content[1]["image_url"]["url"].removeprefix("data:image/png;base64,")
                )
                self.assertEqual(sha256(png).hexdigest(), request["image"]["sha256"])
                self.assertEqual(visual.screenshot(request["case_id"], request["step"]), png)
                images.append(request["image"]["sha256"])
            self.assertEqual(len(set(images)), 2)
            receipt = replay_browser_policy(visual, rerun=True)
            self.assertEqual(receipt["verified_images"], 2)
            self.assertTrue(receipt["rerun"]["equal"])

            forged = root / "changed.json"
            archive = json.loads(visual_out.read_bytes())
            archive["images"][images[0]] = archive["images"][images[1]]
            forged.write_text(json.dumps(archive), encoding="ascii")
            with self.assertRaisesRegex(ValueError, "checksum differs from its PNG"):
                BrowserPolicyEvidence.load(forged)
            archive = json.loads(visual_out.read_bytes())
            report = archive["evidence"]
            report["calls"][0]["request"]["image"]["width"] = 321
            report.pop("evidence_id")
            report["evidence_id"] = fingerprint(report)
            forged.write_text(json.dumps(archive), encoding="ascii")
            with self.assertRaisesRegex(ValueError, "identity differs from its verified PNG"):
                BrowserPolicyEvidence.load(forged)

    def test_stale_screenshot_cannot_trigger_an_action(self):
        dataset, plan, spec = _inputs()
        changed = _flat_png(b"\x55\x66\x77")
        count = 0

        def unstable_capture(*args):
            nonlocal count
            count += 1
            return changed if count == 2 else _policy_screenshot(*args)

        with _server(_swatch_model) as (host, exchanges):
            provider = HTTPBrowserPolicyProvider(host, "synthetic-color")
            with patch("webagentbench.browser_policy._policy_screenshot", side_effect=unstable_capture):
                with self.assertRaisesRegex(ValueError, "screenshot changed while waiting"):
                    run_browser_policy(
                        dataset, plan, spec, provider, viewport=BrowserPolicyViewport(64, 64)
                    )
        self.assertEqual(count, 2)
        self.assertEqual(len(exchanges), 1)


if __name__ == "__main__":
    unittest.main()
