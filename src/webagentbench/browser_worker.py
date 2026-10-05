"""Run one sealed Chromium worker in a separately supervised process group."""

import os
import signal
import subprocess
import sys
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, Connection, OperationalError, connect
from time import monotonic
from typing import Protocol

from .browser import BrowserOutcome, _open_chromium
from .browser_episode import _MAX_CASE_TRACE_BYTES
from .model import _fields, json_text, load_json
from .store import _now_ms

_COMMAND_BYTES = 256
_RESPONSE_BYTES = _MAX_CASE_TRACE_BYTES + (16 << 10)
_READ_BYTES = 64 << 10
_EXIT_GRACE_SECONDS = 1
_WORKER_ENTRY = (
    "from importlib import import_module\n"
    "import sys\n"
    "sys.path.insert(0, sys.argv.pop(1))\n"
    "from webagentbench.browser_worker import _watch_coordinator\n"
    "with _watch_coordinator(int(sys.argv.pop(1))):\n"
    "    raise SystemExit(import_module(sys.argv.pop(1))._main())\n"
)
_COORDINATOR_WATCH = """
import os
import signal
import sys

if not os.read(int(sys.argv[1]), 1):
    os.killpg(os.getpgrp(), signal.SIGKILL)
"""


@contextmanager
def _watch_coordinator(lifeline):
    try:
        if os.getpgrp() != os.getpid():
            raise ValueError("Browser worker must lead an isolated process group")
        # A separate watcher still receives EOF if the browser worker itself stops.
        watcher = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", "-c", _COORDINATOR_WATCH, str(lifeline)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(lifeline,),
        )
    finally:
        os.close(lifeline)
    try:
        yield
    finally:
        watcher.kill()
        watcher.wait(timeout=_EXIT_GRACE_SECONDS)


class _WorkerStopped(Exception):
    """A coordinator requested that an uncommitted case be left pending."""


class _StopSignal(Protocol):
    def is_set(self) -> bool: ...


class _WorkerUnavailable(ValueError):
    """A local worker missed its deadline or lost its protocol connection."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


@dataclass
class _LeaseWatch:
    connection: Connection
    stop: _StopSignal | None = None
    _lease: tuple[int, str] | None = field(default=None, init=False)
    _duration_ms: int | None = field(default=None, init=False)
    _renew_after: float = field(default=0, init=False)

    def is_set(self):
        if self.stop is not None and self.stop.is_set():
            return True
        if self._lease is None:
            return False
        try:
            if self._duration_ms is not None and monotonic() >= self._renew_after:
                now = _now_ms()
                renewed = self.connection.execute(
                    "UPDATE worker_leases SET expires_at_ms = MAX(expires_at_ms, ?) "
                    "WHERE position = ? AND token = ? AND expires_at_ms > ?",
                    (now + self._duration_ms, *self._lease, now),
                ).rowcount
                self._renew_after = monotonic() + self._duration_ms / 3_000
                return renewed != 1
            row = self.connection.execute(
                "SELECT expires_at_ms FROM worker_leases WHERE position = ? AND token = ?",
                self._lease,
            ).fetchone()
        except OperationalError as error:
            if (getattr(error, "sqlite_errorcode", 0) & 0xFF) not in (SQLITE_BUSY, SQLITE_LOCKED):
                raise
            # The supervisor still checks its deadline while another writer holds SQLite.
            return False
        return row is None or (self._duration_ms is not None and row[0] <= _now_ms())

    @contextmanager
    def claim(self, position, token, *, lease_seconds=None):
        self._lease = (position, token)
        self._duration_ms = None if lease_seconds is None else lease_seconds * 1_000
        self._renew_after = (
            monotonic() if lease_seconds is None else monotonic() + lease_seconds / 3
        )
        try:
            if self.is_set():
                raise _WorkerStopped
            yield
        finally:
            self._lease = None
            self._duration_ms = None


@contextmanager
def _monitor_leases(path, stop=None):
    uri = Path(path).resolve().as_uri() + "?mode=rw"
    with closing(connect(uri, uri=True, isolation_level=None, timeout=0)) as database:
        yield _LeaseWatch(database, stop=stop)


def _validate_worker_timeout(seconds):
    if seconds is None:
        return
    if type(seconds) is not int or not 1 <= seconds <= 86_400:
        raise ValueError("Browser worker timeout must be an integer from 1 to 86400 seconds")
    if os.name != "posix":
        raise ValueError("Browser worker deadlines require POSIX process groups")


def _frame(data):
    return json_text(data).encode("ascii") + b"\n"


def _parse_response(data, kind, fields):
    try:
        record = load_json(data.decode("ascii"))
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("Browser worker returned invalid JSON") from error
    if isinstance(record, dict) and record.get("kind") == "error":
        _fields(record, {"kind", "message"}, "Browser worker failure")
        message = record["message"]
        if not isinstance(message, str) or not message or len(message) > 1024:
            raise ValueError("Browser worker returned an invalid failure message")
        raise ValueError(f"Browser worker failed: {message}")
    _fields(record, {"kind", *fields}, "Browser worker response")
    if record["kind"] != kind:
        raise ValueError(f"Browser worker did not return the expected {kind} response")
    return record


class _FramedBrowserWorker:
    entry = _WORKER_ENTRY
    response_bytes = _RESPONSE_BYTES

    def __init__(self, store, configuration_id, seconds, stop=None):
        self.store = store
        self.configuration_id = configuration_id
        self.seconds = seconds
        self.stop = stop
        self._unavailable = False

    def __enter__(self):
        if self.stop is not None and self.stop.is_set():
            raise _WorkerStopped
        self._selector = DefaultSelector()
        self._process = None
        self._lifeline = None
        self._termination_sent = False
        try:
            reader, self._lifeline = os.pipe()
            try:
                self._process = subprocess.Popen(
                    [
                        sys.executable,
                        "-P",
                        "-c",
                        self.entry,
                        os.fspath(Path(__file__).resolve().parents[1]),
                        str(reader),
                        self.module,
                        os.fspath(self.store),
                        self.configuration_id,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    pass_fds=(reader,),
                    bufsize=0,
                )
            finally:
                os.close(reader)
            self._selector.register(self._process.stdout, EVENT_READ)
            ready = self._receive("ready", {"configuration_id", "version"}, "starting")
            version = ready["version"]
            if (
                ready["configuration_id"] != self.configuration_id
                or not isinstance(version, str)
                or not 1 <= len(version) <= 128
                or not version.isprintable()
            ):
                raise ValueError("Browser worker opened a different configuration or runtime")
            self.version = version
        except BaseException as error:
            if self._process is None:
                self._close_transport()
            else:
                self.__exit__(type(error), error, error.__traceback__)
            raise
        return self

    def _receive(self, kind, fields, stage):
        deadline = monotonic() + self.seconds
        data = bytearray()
        while True:
            if self.stop is not None and self.stop.is_set():
                raise self._interrupt(_WorkerStopped())
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise self._interrupt(
                    _WorkerUnavailable(
                        "deadline",
                        f"Browser worker exceeded its {self.seconds}s deadline while {stage}",
                    )
                )
            wait = remaining if self.stop is None else min(0.1, remaining)
            if not self._selector.select(wait):
                continue
            chunk = os.read(self._process.stdout.fileno(), _READ_BYTES)
            if not chunk:
                raise self._interrupt(
                    _WorkerUnavailable(
                        "exited", f"Browser worker exited without a response while {stage}"
                    )
                )
            data.extend(chunk)
            if len(data) > self.response_bytes:
                raise ValueError("Browser worker response exceeds the byte limit")
            end = data.find(b"\n", len(data) - len(chunk))
            if end >= 0:
                if end != len(data) - 1:
                    raise ValueError("Browser worker returned unsolicited response data")
                return _parse_response(data, kind, fields)

    def _request(self, position, job_id):
        request = _frame({"position": position, "job_id": job_id})
        if len(request) > _COMMAND_BYTES:
            raise ValueError("Browser worker request exceeds the frame limit")
        try:
            if self._process.stdin.write(request) != len(request):
                raise OSError("Incomplete browser worker request")
        except OSError as error:
            raise self._interrupt(
                _WorkerUnavailable(
                    "exited", "Browser worker disconnected before accepting its case"
                )
            ) from error
        response = self._receive("outcome", {"position", "job_id", "outcome"}, "running a case")
        if type(response["position"]) is not int or (response["position"], response["job_id"]) != (
            position,
            job_id,
        ):
            raise ValueError("Browser worker returned an outcome for a different case")
        return response["outcome"]

    def _kill_group(self):
        if not self._termination_sent:
            with suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGKILL)
            self._termination_sent = True

    def _interrupt(self, cause):
        self._unavailable = True
        try:
            self._kill_group()
        except OSError:
            cause.add_note("Browser worker process-group termination could not be signaled")
        return cause

    def _close(self, *, force):
        process = self._process
        try:
            with suppress(OSError):
                process.stdin.close()
            if not force:
                try:
                    if process.wait(timeout=_EXIT_GRACE_SECONDS) == 0:
                        return
                except subprocess.TimeoutExpired:
                    pass
            # A child that never entered Playwright's cleanup can still own Chromium.
            self._kill_group()
            process.wait(timeout=_EXIT_GRACE_SECONDS)
        finally:
            process.stdout.close()

    def __exit__(self, exc_type, exc, traceback):
        try:
            self._close(force=exc_type is not None or self._unavailable)
        except (OSError, subprocess.TimeoutExpired) as error:
            if exc is None:
                raise ValueError("Browser worker could not exit cleanly") from error
            exc.add_note("Browser worker process-group cleanup could not be confirmed")
        finally:
            self._close_transport()

    def _close_transport(self):
        try:
            if self._lifeline is not None:
                os.close(self._lifeline)
                self._lifeline = None
        finally:
            self._selector.close()


class _BrowserWorker(_FramedBrowserWorker):
    module = "webagentbench.browser_worker"

    def execute(self, position, job_id):
        return BrowserOutcome._from_dict(self._request(position, job_id))


def _reply(record, maximum=_RESPONSE_BYTES):
    data = _frame(record)
    if len(data) > maximum:
        raise ValueError("Browser worker result exceeds the byte limit")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _requests():
    for data in iter(lambda: sys.stdin.buffer.readline(_COMMAND_BYTES + 1), b""):
        if len(data) > _COMMAND_BYTES or not data.endswith(b"\n"):
            raise ValueError("Browser worker request exceeds the frame limit")
        record = load_json(data.decode("ascii"))
        _fields(record, {"position", "job_id"}, "Browser worker request")
        yield record["position"], record["job_id"]


def _serve(path, configuration_id):
    from .browser_store import BrowserRunStore, _job_id

    with BrowserRunStore(path, readonly=True) as store, store._transaction():
        snapshot = store._load_snapshot()
    if snapshot.configuration_id != configuration_id:
        raise ValueError("Browser store configuration changed before the worker opened it")
    with _open_chromium(snapshot.plan, single_renderer=True) as (version, execute):
        _reply({"kind": "ready", "configuration_id": configuration_id, "version": version})
        for position, job_id in _requests():
            if type(position) is not int or not 0 <= position < len(snapshot.plan.tasks):
                raise ValueError("Browser worker request refers to an unknown case position")
            task = snapshot.plan.tasks[position]
            if _job_id(configuration_id, position, task.case_id) != job_id:
                raise ValueError("Browser worker request does not match the saved case identity")
            outcome = execute(task, snapshot.timeout_ms)
            _reply(
                {
                    "kind": "outcome",
                    "position": position,
                    "job_id": job_id,
                    "outcome": outcome.to_dict(),
                }
            )


def _main():
    path, configuration_id = sys.argv[1:]
    try:
        _serve(Path(path), configuration_id)
    except (OSError, ValueError) as error:
        with suppress(BrokenPipeError):
            _reply({"kind": "error", "message": str(error)[:1024]})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
