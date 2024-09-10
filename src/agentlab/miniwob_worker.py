"""Execute sealed MiniWoB cases in a supervised local Chromium process."""

import sys
from contextlib import suppress
from pathlib import Path
from sqlite3 import Error as SQLiteError

from .browser_store import _job_id
from .browser_worker import _FramedBrowserWorker, _reply, _requests, _WorkerUnavailable
from .miniwob import _RUN_BYTES, _open_miniwob, _runtime_versions

_ENTRY = (
    "import sys\n"
    "sys.path.insert(0, sys.argv.pop(1))\n"
    "from agentlab.miniwob_worker import _main\n"
    "raise SystemExit(_main())\n"
)


class _MiniWoBWorker(_FramedBrowserWorker):
    entry = _ENTRY
    response_bytes = _RUN_BYTES

    def execute(self, position, case_id):
        try:
            episode = self._request(position, _job_id(self.configuration_id, position, case_id))
        except _WorkerUnavailable as error:
            raise _WorkerUnavailable(error.kind, f"MiniWoB case {case_id!r}: {error}") from error
        if not isinstance(episode, dict) or episode.get("id") != case_id:
            raise ValueError("MiniWoB worker returned an episode for a different case")
        return episode


def _serve(path, workload_id):
    from .miniwob_store import MiniWoBRunStore

    with MiniWoBRunStore(path, readonly=True) as store, store._transaction():
        snapshot = store._load_snapshot()
        if snapshot.workload_id != workload_id:
            raise ValueError("MiniWoB worker workload has changed")
        fixtures = store._fixtures(snapshot.suite)
    packages = _runtime_versions()
    if packages != snapshot.packages:
        raise ValueError("MiniWoB worker packages differ from the sealed workload")
    with _open_miniwob(fixtures, packages) as (runtime, execute):
        _reply({"kind": "ready", "configuration_id": workload_id, "version": runtime["chromium"]})
        for position, job_id in _requests():
            if type(position) is not int or not 0 <= position < len(snapshot.suite.cases):
                raise ValueError("MiniWoB worker request refers to an unknown case position")
            case = snapshot.suite.cases[position]
            if job_id != _job_id(workload_id, position, case.identifier):
                raise ValueError("MiniWoB worker request does not match its sealed case")
            _reply(
                {
                    "kind": "outcome",
                    "position": position,
                    "job_id": job_id,
                    "outcome": execute(case),
                },
                _RUN_BYTES,
            )


def _main():
    path, workload_id = sys.argv[1:]
    try:
        _serve(Path(path), workload_id)
    except (OSError, SQLiteError, ValueError) as error:
        with suppress(BrokenPipeError):
            _reply({"kind": "error", "message": str(error)[:1024]})
        return 1
    return 0
