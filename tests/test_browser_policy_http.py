import json
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch

from webagentbench import (
    BenchmarkDataset,
    BrowserPlan,
    BrowserPolicyEvidence,
    BrowserPolicyHTTPError,
    BrowserPolicyRequest,
    BrowserPolicySpec,
    HTTPBrowserPolicyProvider,
    replay_browser_policy,
    run_browser_policy,
)
from webagentbench.cli import main

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"
_SECRET = "fixture-secret-tag"


def _inputs():
    dataset = BenchmarkDataset.load(_EXAMPLE / "visual" / "dataset.json")
    plan = BrowserPlan.load(_EXAMPLE / "visual" / "plan.json")
    spec = BrowserPolicySpec.load(_EXAMPLE / "policy" / "spec.json", plan=plan)
    return dataset, plan, spec


def _request():
    dataset, plan, spec = _inputs()
    return BrowserPolicyRequest(
        dataset.id,
        plan.id,
        spec.id,
        "put-toggle",
        "fixture.html",
        0,
        0,
        (("confirmed", "checked", 0), ("parcel", "value", "")),
        spec.cases[0].actions,
    )


def _json(payload):
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _choice(request, action="put-parcel"):
    return {"schema_version": 1, "request_id": request["request_id"], "action_id": action}


def _answer(content, *, finish_reason="stop", **fields):
    return {
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content, **fields},
            }
        ],
    }


def _reply(handler, body, *, status=200, length=None, headers=()):
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    if length is not None:
        handler.send_header("Content-Length", str(length))
    for name, value in headers:
        handler.send_header(name, value)
    handler.end_headers()
    with suppress(OSError):
        handler.wfile.write(body)


@contextmanager
def _server(respond, *, tls_context=None):
    exchanges = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            exchanges.append((self.path, self.headers.get("Authorization"), body))
            self.user_content = body["messages"][1]["content"]
            typed_request = (
                self.user_content
                if isinstance(self.user_content, str)
                else self.user_content[0]["text"]
            )
            request = json.loads(typed_request)
            respond(self, request)

        do_GET = do_POST

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        scheme = "http"
        if tls_context is not None:
            server.socket = tls_context.wrap_socket(server.socket, server_side=True)
            scheme = "https"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"{scheme}://127.0.0.1:{server.server_port}", exchanges
        finally:
            server.shutdown()
            thread.join()


def _test_tls_context(directory):
    certificate, private_key, config = (
        directory / name for name in ("cert.pem", "key.pem", "req.cnf")
    )
    config.write_text(
        "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=local\n"
        "[dn]\nCN=Local fixture\n"
        "[local]\nsubjectAltName=IP:127.0.0.1\n"
        "basicConstraints=critical,CA:TRUE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign\n",
        encoding="ascii",
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-config",
            str(config),
            "-keyout",
            str(private_key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, private_key)
    return context, certificate


class HTTPBrowserPolicyTests(unittest.TestCase):
    def test_exact_typed_request_uses_only_the_configured_direct_endpoint(self):
        request = _request()

        def respond(handler, doc):
            body = _json(_answer(_json(_choice(doc)).decode("utf-8")))
            _reply(handler, body, length=len(body))

        with _server(respond) as (host, exchanges):
            provider = HTTPBrowserPolicyProvider(
                f"{host}/v1/chat/completions", "local-model", api_key=_SECRET
            )
            with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
                selected = provider.predict(request)
        self.assertEqual(selected, _choice(request.to_dict()))
        path, auth, sent = exchanges[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(auth, f"Bearer {_SECRET}")
        self.assertEqual(sent["model"], "local-model")
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(sent["max_completion_tokens"], 256)
        self.assertIs(sent["stream"], False)
        self.assertEqual(json.loads(sent["messages"][1]["content"]), request.to_dict())
        self.assertNotIn(_SECRET, repr(provider))
        self.assertNotIn(_SECRET, str(sent))

    def test_smaller_completion_limits_reach_the_endpoint_and_bind_the_checkpoint(self):
        def respond(handler, doc):
            body = _json(_answer(_json(_choice(doc)).decode("utf-8")))
            _reply(handler, body, length=len(body))

        with _server(respond) as (host, exchanges):
            default = HTTPBrowserPolicyProvider(host, "local-model")
            limited = HTTPBrowserPolicyProvider(host, "local-model", max_completion_tokens=64)
            self.assertEqual(limited._checkpoint_scope, (*default._checkpoint_scope, 64))
            self.assertEqual(limited.predict(_request()), _choice(_request().to_dict()))
            self.assertEqual(exchanges[0][2]["max_completion_tokens"], 64)
            for invalid in (0, 257, True):
                with (
                    self.subTest(limit=invalid),
                    self.assertRaisesRegex(ValueError, "completion tokens"),
                ):
                    HTTPBrowserPolicyProvider(host, "local-model", max_completion_tokens=invalid)
            self.assertEqual(len(exchanges), 1)

    def test_both_browser_http_commands_forward_the_completion_limit(self):
        gym = _EXAMPLE.parent / "browsergym"
        recipes = (
            (
                "browser-policy-http",
                "run_browser_policy",
                _EXAMPLE / "visual" / "dataset.json",
                _EXAMPLE / "visual" / "plan.json",
                _EXAMPLE / "policy" / "spec.json",
            ),
            (
                "browsergym-model-http",
                "run_browsergym_model",
                gym / "dataset.json",
                gym / "plan.json",
                gym / "suite.json",
            ),
        )
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for command, runner, dataset, plan, manifest in recipes:
            with (
                self.subTest(command=command),
                patch("webagentbench.cli.HTTPBrowserPolicyProvider") as transport,
                patch(f"webagentbench.cli.{runner}") as run,
                redirect_stdout(StringIO()),
            ):
                run.return_value.to_dict.return_value = {}
                run.return_value.summary.return_value = {}
                self.assertEqual(
                    main(
                        [
                            "benchmark",
                            command,
                            str(dataset),
                            str(plan),
                            str(manifest),
                            str(directory / command),
                            "--endpoint",
                            "http://127.0.0.1:1/local",
                            "--model",
                            "fixture",
                            "--max-completion-tokens",
                            "64",
                        ]
                    ),
                    0,
                )
                self.assertEqual(transport.call_args.kwargs["max_completion_tokens"], 64)
                self.assertIs(run.call_args.args[3], transport.return_value)

    def test_redirect_and_unavailable_endpoint_do_not_reveal_provider_data(self):
        request = _request()

        def redirect(handler, _doc):
            _reply(handler, b"", status=307, headers=(("Location", f"/redirect/{_SECRET}"),))

        with _server(redirect) as (host, exchanges):
            provider = HTTPBrowserPolicyProvider(
                f"{host}/v1/chat/completions", "test", api_key=_SECRET
            )
            with self.assertRaisesRegex(
                BrowserPolicyHTTPError, "redirects are disabled"
            ) as failure:
                provider.predict(request)
            self.assertNotIn(_SECRET, str(failure.exception))
        self.assertEqual([path for path, _, _ in exchanges], ["/v1/chat/completions"])
        with self.assertRaisesRegex(BrowserPolicyHTTPError, "connection failed"):
            provider.predict(request)

        def unavailable(handler, _doc):
            _reply(handler, _SECRET.encode("ascii"), status=503)

        with _server(unavailable) as (host, exchanges):
            provider = HTTPBrowserPolicyProvider(host, "test")
            with self.assertRaisesRegex(BrowserPolicyHTTPError, "HTTP 503") as failure:
                provider.predict(request)
            self.assertNotIn(_SECRET, str(failure.exception))
        self.assertEqual(len(exchanges), 1)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL for a synthetic TLS certificate")
    def test_https_verifies_certificate_before_sending_bearer(self):
        request = _request()

        def respond(handler, doc):
            body = _json(_answer(_json(_choice(doc)).decode("utf-8")))
            _reply(handler, body, length=len(body))

        with tempfile.TemporaryDirectory() as temp:
            context, certificate = _test_tls_context(Path(temp))
            with _server(respond, tls_context=context) as (host, exchanges):
                provider = HTTPBrowserPolicyProvider(host, "test", api_key=_SECRET)
                with self.assertRaisesRegex(BrowserPolicyHTTPError, "connection failed"):
                    provider.predict(request)
                self.assertEqual(exchanges, [])
                with patch.dict(os.environ, {"SSL_CERT_FILE": str(certificate)}):
                    self.assertEqual(provider.predict(request), _choice(request.to_dict()))
                self.assertEqual(exchanges[0][1], f"Bearer {_SECRET}")

    def test_invalid_json_and_disallowed_decisions_fail_closed(self):
        request = _request()
        selected = _choice(request.to_dict())
        content = _json(selected).decode("utf-8")
        cases = (
            b"\xff",
            _json(_answer("{invalid JSON")),
            _json(_answer(content[:-1] + ',"action_id":null}')),
            _json(_answer(_json({**selected, "request_id": "0" * 64}).decode("utf-8"))),
            _json(_answer(_json({**selected, "action_id": "undeclared"}).decode("utf-8"))),
            _json(_answer(_json({**selected, "additional": _SECRET}).decode("utf-8"))),
            _json(_answer(content, finish_reason="length")),
            _json(_answer(content, tool_calls=[{}])),
            _json(_answer(content, refusal="refused")),
            _json(_answer(content, audio={})),
            _json({**_answer(content), "error": {"message": _SECRET}}),
            _json({"choices": [{}, {}]}),
        )
        for body in cases:
            with (
                self.subTest(body=body),
                _server(lambda handler, _: _reply(handler, body)) as (host, requests),
            ):
                with self.assertRaisesRegex(
                    BrowserPolicyHTTPError, "invalid typed decision"
                ) as failure:
                    HTTPBrowserPolicyProvider(host, "test").predict(request)
                self.assertNotIn(_SECRET, str(failure.exception))
            self.assertEqual(len(requests), 1)

    def test_response_byte_caps_and_ambiguous_framing(self):
        request = _request()
        for body, length, headers, message in (
            (b"", 129, (), "exceeds its byte budget"),
            (b"x" * 129, None, (), "exceeds its byte budget"),
            (b"{}", 3, (), "incomplete response"),
            (b"{}", 2, (("Content-Length", "2"),), "ambiguous response"),
            (b"{}", 2, (("Transfer-Encoding", "chunked"),), "invalid response framing"),
            (b"{}", None, (("Content-Encoding", "gzip"),), "uncompressed application/json"),
        ):
            with self.subTest(message=message):
                with _server(
                    lambda handler, _: _reply(handler, body, length=length, headers=headers)
                ) as (host, _requests):
                    provider = HTTPBrowserPolicyProvider(host, "test", max_response_bytes=128)
                    with self.assertRaisesRegex(BrowserPolicyHTTPError, message):
                        provider.predict(request)

    def test_caller_deadline_cancels_wait_for_headers_or_partial_body(self):
        request = _request()
        for stage in ("headers", "body"):
            arrived, release = Event(), Event()

            def wait(handler, _doc):
                if stage == "body":
                    _reply(handler, b"{", length=64)
                arrived.set()
                release.wait(timeout=3)

            with self.subTest(stage=stage), _server(wait) as (host, exchanges):
                provider = HTTPBrowserPolicyProvider(host, "test", timeout_ms=2_000)
                start = monotonic()
                try:
                    with self.assertRaisesRegex(BrowserPolicyHTTPError, "exceeded its deadline"):
                        provider.predict_before(request, start + 0.12)
                    self.assertTrue(arrived.is_set())
                    self.assertLess(monotonic() - start, 1.0)
                finally:
                    release.set()
                self.assertEqual(len(exchanges), 1)

    def test_trickling_response_cannot_extend_the_total_deadline(self):
        writes, release = [], Event()

        def respond(handler, _doc):
            _reply(handler, b"{", length=64)
            try:
                while not release.wait(timeout=0.02):
                    handler.wfile.write(b" ")
                    writes.append(1)
            except OSError:
                pass

        with _server(respond) as (host, _exchanges):
            start = monotonic()
            try:
                with self.assertRaisesRegex(BrowserPolicyHTTPError, "exceeded its deadline"):
                    HTTPBrowserPolicyProvider(host, "test", timeout_ms=200).predict(_request())
                self.assertLess(monotonic() - start, 1.0)
                self.assertGreaterEqual(len(writes), 2)
            finally:
                release.set()

    def test_invalid_endpoint_and_missing_bearer_never_open_a_connection(self):
        for endpoint in (
            "http://localhost:9000",
            "http://192.0.2.1/chat",
            "https://user:pass@localhost/chat",
            "http://127.0.0.1:0/chat",
            "https://localhost/chat?parameter=value",
            "https://localhost:bad",
            "https://localhost\n/chat",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(BrowserPolicyHTTPError):
                HTTPBrowserPolicyProvider(endpoint, "test")
        with self.assertRaisesRegex(BrowserPolicyHTTPError, "printable ASCII"):
            HTTPBrowserPolicyProvider("http://127.0.0.1:9000/chat", "test", api_key="line\nbreak")
        with _server(lambda *_args: self.fail("The endpoint must not be reached")) as (
            host,
            exchanges,
        ):
            with tempfile.TemporaryDirectory() as temp:
                output = Path(temp) / "evidence.json"
                base = [
                    "benchmark",
                    "browser-policy-http",
                    str(_EXAMPLE / "visual" / "dataset.json"),
                    str(_EXAMPLE / "visual" / "plan.json"),
                    str(_EXAMPLE / "policy" / "spec.json"),
                ]
                for destination, message in (
                    (_EXAMPLE / "visual" / "fixture.html", "output must differ"),
                    (output, "environment variable is unset"),
                ):
                    args = [
                        *base,
                        str(destination),
                        "--endpoint",
                        host,
                        "--model",
                        "test",
                        "--api-key-env",
                        "WEBAGENTBENCH_HTTP_TEST_MISSING",
                    ]
                    with patch.dict(os.environ, {"WEBAGENTBENCH_HTTP_TEST_MISSING": ""}):
                        with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit):
                            main(args)
                    self.assertIn(message, errors.getvalue())
                self.assertFalse(output.exists())
                self.assertEqual(exchanges, [])


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "Chromium fixture test")
class HTTPBrowserPolicyChromiumTests(unittest.TestCase):
    def test_cli_and_chromium_preserve_exact_offline_replay_without_credentials(self):
        dataset, plan, spec = _inputs()

        def model(handler, request):
            observations = {item["name"]: item["value"] for item in request["observations"]}
            action = "check-parcel" if observations["parcel"] else "put-parcel"
            body = _json(
                {**_answer(_json(_choice(request, action)).decode("utf-8")), "debug": _SECRET}
            )
            _reply(handler, body, length=len(body))

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "portable.json"
            with _server(model) as (host, exchanges):
                command = [
                    "benchmark",
                    "browser-policy-http",
                    str(_EXAMPLE / "visual" / "dataset.json"),
                    str(_EXAMPLE / "visual" / "plan.json"),
                    str(_EXAMPLE / "policy" / "spec.json"),
                    str(out),
                    "--endpoint",
                    f"{host}/v1/chat/completions",
                    "--model",
                    "synthetic-chat",
                    "--api-key-env",
                    "WEBAGENTBENCH_HTTP_TEST_KEY",
                ]
                with patch.dict(os.environ, {"WEBAGENTBENCH_HTTP_TEST_KEY": _SECRET}):
                    with redirect_stdout(StringIO()) as output:
                        self.assertEqual(main(command), 0)
            self.assertEqual(len(exchanges), 2)
            self.assertNotIn(_SECRET, output.getvalue())
            self.assertNotIn(_SECRET.encode("ascii"), out.read_bytes())
            self.assertNotIn(host.encode("ascii"), out.read_bytes())
            evidence = BrowserPolicyEvidence.load(out)
            self.assertEqual(json.loads(output.getvalue()), evidence.to_dict())
            offline = run_browser_policy(dataset, plan, spec, evidence.response_provider())
            self.assertEqual(evidence.run.to_dict(), offline.run.to_dict())
            self.assertEqual(evidence.to_dict(), offline.to_dict())
            self.assertTrue(replay_browser_policy(evidence, rerun=True)["rerun"]["equal"])
            self.assertEqual(evidence.run.outcomes[0].value, 1)
            self.assertEqual(
                [json.loads(body["messages"][1]["content"]) for _, _, body in exchanges],
                [call.request.to_dict() for call in evidence.calls],
            )

    def test_browser_case_deadline_beats_longer_http_timeout_and_preserves_output(self):
        arrived, release = Event(), Event()

        def wait(_handler, _doc):
            arrived.set()
            release.wait(timeout=3)

        with tempfile.TemporaryDirectory() as temp, _server(wait) as (host, exchanges):
            out = Path(temp) / "policy.json"
            out.write_bytes(b"existing output")
            command = [
                "benchmark",
                "browser-policy-http",
                str(_EXAMPLE / "visual" / "dataset.json"),
                str(_EXAMPLE / "visual" / "plan.json"),
                str(_EXAMPLE / "policy" / "spec.json"),
                str(out),
                "--endpoint",
                host,
                "--model",
                "synthetic-chat",
                "--timeout-ms",
                "700",
                "--request-timeout-ms",
                "5000",
            ]
            start = monotonic()
            try:
                with (
                    redirect_stderr(StringIO()) as errors,
                    self.assertRaises(SystemExit) as stopped,
                ):
                    main(command)
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn("exceeded its deadline", errors.getvalue())
                self.assertLess(monotonic() - start, 3.0)
                self.assertTrue(arrived.is_set())
                self.assertEqual(out.read_bytes(), b"existing output")
                self.assertEqual(len(exchanges), 1)
            finally:
                release.set()


if __name__ == "__main__":
    unittest.main()
