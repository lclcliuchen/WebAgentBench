"""Supervise one offline BrowserGym process bound to a sealed queue."""

import sys
from contextlib import suppress
from pathlib import Path

from .browser_worker import _FramedBrowserWorker, _reply, _requests, _WorkerUnavailable
from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    _MAX_IMAGE_BYTES,
    _MAX_IMAGE_TOTAL,
    _asset_map,
    _encoded,
    _Images,
)
from .browsergym_runtime import (
    BROWSERGYM_CASE_FAILURES,
    _BrowserGymCaseError,
    _check_dependencies,
    _open_browsergym,
)
from .browsergym_suite import _MAX_STEPS
from .model import _fields, fingerprint

_MAX_RESPONSE_BYTES = _MAX_ARCHIVE_BYTES
_ENTRY = (
    "import sys\n"
    "sys.path.insert(0, sys.argv.pop(1))\n"
    "from agentlab.browsergym_worker import _main\n"
    "raise SystemExit(_main())\n"
)
_UNAVAILABLE = {"deadline": "worker_deadline", "exited": "worker_exited"}
BROWSERGYM_WORKER_FAILURES = frozenset(_UNAVAILABLE.values())
BROWSERGYM_STOP_ERRORS = BROWSERGYM_WORKER_FAILURES | {"disconnected"}


def _job_id(workload_id, position, case_id):
    return fingerprint({"workload_id": workload_id, "position": position, "case_id": case_id})


class _BrowserGymWorker(_FramedBrowserWorker):
    entry = _ENTRY
    response_bytes = _MAX_RESPONSE_BYTES

    def execute(self, position, case_id, add_image):
        try:
            outcome = self._request(position, _job_id(self.configuration_id, position, case_id))
        except _WorkerUnavailable as error:
            raise _BrowserGymCaseError(_UNAVAILABLE[error.kind], str(error)) from error
        if isinstance(outcome, dict) and set(outcome) == {"failure"}:
            kind = outcome["failure"]
            if kind not in BROWSERGYM_CASE_FAILURES:
                raise ValueError("BrowserGym worker reported an unknown failure category")
            raise _BrowserGymCaseError(kind, f"BrowserGym case stopped in the browser: {kind}")
        _fields(outcome, {"observation", "images"}, "BrowserGym worker case output")
        observation = outcome["observation"]
        _fields(observation, {"id", "reset", "steps"}, "BrowserGym worker observed case")
        if observation["id"] != case_id:
            raise ValueError("BrowserGym worker recorded a different case")
        images = _asset_map(
            outcome["images"],
            max_count=_MAX_STEPS + 1,
            max_bytes=_MAX_IMAGE_BYTES,
            max_total=_MAX_IMAGE_TOTAL,
            label="BrowserGym worker screenshots",
        )
        for digest, data in images.items():
            add_image(digest, data)
        return observation


def _serve(path, workload_id):
    from .browsergym_store import BrowserGymRunStore

    with BrowserGymRunStore(path, readonly=True) as store, store._transaction():
        snapshot = store._load_snapshot()
    if snapshot.workload_id != workload_id or snapshot.packages != _check_dependencies():
        raise ValueError("BrowserGym worker workload or installed package versions changed")
    with _open_browsergym(snapshot.plan) as (version, execute):
        _reply({"kind": "ready", "configuration_id": workload_id, "version": version})
        for position, job in _requests():
            if type(position) is not int or not 0 <= position < len(snapshot.suite.cases):
                raise ValueError("BrowserGym worker request refers to an unknown case position")
            case = snapshot.suite.cases[position]
            if job != _job_id(workload_id, position, case.case_id):
                raise ValueError("BrowserGym worker request does not match its sealed case")
            images = _Images()
            try:
                observation = execute(case, images.add)
            except _BrowserGymCaseError as error:
                outcome = {"failure": error.kind}
            else:
                outcome = {"observation": observation, "images": _encoded(images.pngs.items())}
            _reply(
                {"kind": "outcome", "position": position, "job_id": job, "outcome": outcome},
                _MAX_RESPONSE_BYTES,
            )
            if outcome.get("failure") == "disconnected":
                break


def _main():
    store, workload_id = sys.argv[1:]
    try:
        _serve(Path(store), workload_id)
    except (OSError, ValueError) as error:
        with suppress(BrokenPipeError):
            _reply({"kind": "error", "message": str(error)[:1024]})
        return 1
    return 0
