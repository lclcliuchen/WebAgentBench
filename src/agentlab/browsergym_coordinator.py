"""Coordinate bounded BrowserGym workers sharing one local lease queue."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Event, Lock

MAX_BROWSERGYM_WORKERS = 2
DEFAULT_BROWSERGYM_PARALLEL_DEADLINE_SECONDS = 60


class _LocalWorkers:
    def __init__(self, workers, limit):
        self.workers = workers
        self.limit = limit
        self.stop = Event()
        self._positions = []
        self._lock = Lock()

    def claim(self, claim_next, suite, lease_seconds, *, after, attempt_limit, shard):
        with self._lock:
            if self.stop.is_set() or (
                self.limit is not None and len(self._positions) >= self.limit
            ):
                return None
            claim = claim_next(
                suite,
                lease_seconds,
                after=after,
                attempt_limit=attempt_limit,
                skipped=tuple(self._positions),
                shard=shard,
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
