"""Bound local browser work and coordinate workers sharing a BrowserGym lease queue."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Event, Lock
from time import monotonic

MAX_BROWSERGYM_WORKERS = 2
DEFAULT_BROWSERGYM_PARALLEL_DEADLINE_SECONDS = 60


class _RunDeadline:
    def __init__(self, seconds):
        self._deadline = monotonic() + seconds
        self._cancelled = Event()
        self._reached = Event()

    @property
    def reached(self):
        return self._reached.is_set()

    def is_set(self):
        if self._cancelled.is_set():
            return True
        if monotonic() >= self._deadline:
            self._reached.set()
        return self.reached

    def set(self):
        self._cancelled.set()


def _run_deadline(seconds, *, label="BrowserGym"):
    if seconds is None:
        return None
    if type(seconds) is not int or not 1 <= seconds <= 86_400:
        raise ValueError(f"{label} run timeout must be an integer from 1 to 86400 seconds")
    return _RunDeadline(seconds)


class _LocalWorkers:
    def __init__(self, workers, limit, *, stop=None):
        self.workers = workers
        self.limit = limit
        self.stop = Event() if stop is None else stop
        self._positions = []
        self._lock = Lock()

    def claim(self, claim_next, suite, lease_seconds, **selection):
        with self._lock:
            if self.stop.is_set() or (
                self.limit is not None and len(self._positions) >= self.limit
            ):
                return None
            claim = claim_next(
                suite,
                lease_seconds,
                skipped=tuple(self._positions),
                **selection,
            )
            if claim is not None:
                self._positions.append(claim.position)
            return claim

    def run(self, worker):
        totals = Counter()
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="browsergym") as pool:
            try:
                futures = [pool.submit(worker) for _ in range(self.workers)]
                for future in as_completed(futures):
                    totals.update(future.result())
            except BaseException:
                self.stop.set()
                raise
        return dict(totals)
