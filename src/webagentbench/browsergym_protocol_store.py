"""Keep the local execution queues for a sealed BrowserGym protocol phase."""

from collections.abc import Iterable
from contextlib import ExitStack
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from .browser_worker import _validate_worker_timeout
from .browsergym import BrowserGymTrace, _validated_evidence
from .browsergym_coordinator import _run_deadline
from .browsergym_merge import _MAX_FRAGMENTS, _require_suite_subset
from .browsergym_protocol import BrowserGymProtocol
from .browsergym_protocol_checkpoint import (
    BrowserGymProtocolCheckpoint,
    write_browsergym_protocol_checkpoint,
)
from .browsergym_protocol_workload import (
    _MAX_WORKLOAD_BYTES,
    BrowserGymProtocolWorkload,
)
from .browsergym_runtime import _check_dependencies
from .browsergym_store import (
    DEFAULT_BROWSERGYM_ATTEMPTS,
    BrowserGymRunStore,
    _attempt_limit,
    _preview_job,
    _reuse_inline_browsergym,
)
from .model import _fields, json_text, load_json
from .store import _LeasedStore, _publish_store, _require_distinct_output, _sqlite_files

_APPLICATION_ID = 0x414C5031  # ALP1
_SCHEMA_VERSION = 1
_CATALOG_NAME = "protocol.sqlite"
_CATALOG = """CREATE TABLE protocol_queue (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    definition TEXT NOT NULL,
    workspace_id TEXT NOT NULL
)"""
_COUNTS = ("completed", "queued", "leased", "expired", "failed", "cancelled", "pending")
_WORK_COUNTS = ("claimed", "completed", "failed", "discarded")


def _shared_chromium(blocks):
    versions = {block["chromium"] for block in blocks if block["chromium"] is not None}
    if len(versions) > 1:
        raise ValueError("BrowserGym protocol blocks use different Chromium versions")
    return next(iter(versions), None)


def _selected_blocks(snapshot, status, block):
    if block is None:
        return status["blocks"]
    snapshot._validate_block(block)
    return [status["blocks"][block]]


class BrowserGymProtocolStore(_LeasedStore):
    """A durable phase catalog and independently resumable local BrowserGym blocks."""

    def __init__(self, directory: Path, *, readonly=False, create=False):
        if readonly and create:
            raise ValueError("Cannot create a read-only BrowserGym protocol workspace")
        self.directory = Path(directory).resolve()
        self._readonly = readonly
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._blocks = self.directory / "blocks"
        catalog = self.directory / _CATALOG_NAME
        if catalog.is_symlink() or (catalog.exists() and not catalog.is_file()):
            raise ValueError("BrowserGym protocol catalog must be a regular local file")
        super().__init__(catalog, readonly=readonly, create=create)

    def _require_writable(self):
        if self._readonly:
            raise ValueError("Cannot modify a read-only BrowserGym protocol workspace")

    def initialize(self, protocol: BrowserGymProtocol, phase: str, dataset, plan) -> bool:
        """Seal a phase, fixture snapshot, and worker package versions in the catalog."""
        self._require_writable()
        workload = BrowserGymProtocolWorkload.from_inputs(
            protocol, phase, dataset, plan, _check_dependencies()
        )
        return self._initialize(workload)

    def initialize_from_workload(self, workload: BrowserGymProtocolWorkload) -> bool:
        """Initialize the same protocol phase from an independently verified workload."""
        self._require_writable()
        if not isinstance(workload, BrowserGymProtocolWorkload):
            raise ValueError("BrowserGym protocol setup requires a portable phase workload")
        return self._initialize(BrowserGymProtocolWorkload.from_dict(workload.to_dict()))

    def workload(self) -> BrowserGymProtocolWorkload:
        """Read the verified whole-phase definition for offline dispatch."""
        with self._transaction():
            return self._load()

    def _initialize(self, workload):
        packed = json_text(workload._definition())
        if len(packed.encode("ascii")) > _MAX_WORKLOAD_BYTES:
            raise ValueError("BrowserGym protocol workspace exceeds its byte budget")
        with self._transaction(write=True):
            identity = self._format()
            if identity == (_APPLICATION_ID, _SCHEMA_VERSION):
                if self._load().id != workload.id:
                    raise ValueError(
                        "BrowserGym protocol workspace already seals a different phase or runtime"
                    )
                return False
            if (
                identity != (0, 0)
                or self.connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                is not None
            ):
                raise ValueError("File is not an empty or supported BrowserGym protocol catalog")
            self.connection.execute(_CATALOG)
            self.connection.execute(
                "INSERT INTO protocol_queue VALUES (1, ?, ?)", (packed, workload.id)
            )
            self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        return True

    def _load(self):
        if self._format() != (_APPLICATION_ID, _SCHEMA_VERSION):
            raise ValueError("File is not an WebAgentBench BrowserGym protocol catalog")
        row = self.connection.execute(
            "SELECT workspace_id, CASE WHEN LENGTH(CAST(definition AS BLOB)) <= ? "
            "THEN definition END AS definition FROM protocol_queue WHERE id = 1",
            (_MAX_WORKLOAD_BYTES,),
        ).fetchone()
        if row is None or row["definition"] is None:
            raise ValueError("BrowserGym protocol catalog has no bounded definition")
        data = load_json(row["definition"])
        _fields(data, {"protocol", "phase", "first"}, "BrowserGym protocol catalog")
        workload = BrowserGymProtocolWorkload._from_definition(data)
        if workload.id != row["workspace_id"]:
            raise ValueError("BrowserGym protocol catalog checksum differs from its planned phase")
        return workload

    def _block_path(self, index):
        if self._blocks.is_symlink() or (self._blocks.exists() and not self._blocks.is_dir()):
            raise ValueError("BrowserGym protocol blocks must be stored in a local directory")
        path = self._blocks / f"{index:02d}.sqlite"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("BrowserGym protocol block must be a regular local file")
        return path

    def _database_paths(self):
        with self._transaction():
            snapshot = self._load()
        return (
            self.directory / _CATALOG_NAME,
            *(self._block_path(index) for index in range(len(snapshot.studies))),
        )

    @staticmethod
    def _checked_status(store, workload, index):
        progress = store.status()
        if progress["workload_id"] != workload.id:
            raise ValueError(f"BrowserGym block {index} differs from the sealed workload")
        return progress

    def _prepare(self, path, workload):
        def initialize(staged):
            with BrowserGymRunStore(staged, create=True) as store:
                store.initialize_from_workload(workload)

        return _publish_store(path, initialize)

    def prepare(self, *, limit=None):
        """Create a bounded number of missing local blocks from their sealed inputs."""
        self._require_writable()
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("BrowserGym protocol prepare limit must be a nonnegative integer")
        with self._transaction():
            snapshot = self._load()
        prepared = created = 0
        for index, _ in enumerate(snapshot.studies):
            path = self._block_path(index)
            workload = snapshot.workload(index)
            if not path.exists() and (limit is None or created < limit):
                created += self._prepare(path, workload)
            if path.exists():
                with BrowserGymRunStore(path, readonly=True) as store:
                    self._checked_status(store, workload, index)
                prepared += 1
        return {
            "workspace_id": snapshot.id,
            "blocks": len(snapshot.studies),
            "prepared": prepared,
            "created": created,
        }

    def status(self):
        """Inspect all committed blocks without preparing queues or opening Chromium."""
        with self._transaction():
            snapshot = self._load()
        return self._status(snapshot)

    def _status(self, snapshot):
        blocks = []
        for index, study in enumerate(snapshot.studies):
            path = self._block_path(index)
            workload = snapshot.workload(index)
            cases = len(workload.suite.cases)
            progress = dict.fromkeys(_COUNTS, 0)
            progress["pending"] = cases
            prepared = path.exists()
            chromium = None
            if prepared:
                with BrowserGymRunStore(path, readonly=True) as store:
                    current = self._checked_status(store, workload, index)
                progress = {name: current[name] for name in _COUNTS}
                chromium = current["runtime"]["chromium"]
            blocks.append(
                {
                    "block": index,
                    "study_id": study.id,
                    "workload_id": workload.id,
                    "cases": cases,
                    "prepared": prepared,
                    "chromium": chromium,
                    **progress,
                }
            )
        return {
            "workspace_id": snapshot.id,
            "protocol_id": snapshot.protocol.id,
            "phase": snapshot.phase,
            "chromium": _shared_chromium(blocks),
            "scheduled_cases": sum(block["cases"] for block in blocks),
            "blocks": blocks,
        }

    def run(
        self,
        *,
        limit=None,
        worker_timeout=None,
        run_timeout=None,
        retry_failed=False,
        max_attempts=DEFAULT_BROWSERGYM_ATTEMPTS,
        retry_order="suite",
        block=None,
    ):
        """Run the selected phase blocks sequentially under one total claim limit."""
        self._require_writable()
        _attempt_limit(limit, retry_failed, max_attempts, retry_order)
        deadline = _run_deadline(run_timeout)
        if worker_timeout is None:
            worker_timeout = run_timeout
        _validate_worker_timeout(worker_timeout)
        totals = dict.fromkeys(_WORK_COUNTS, 0)
        receipts = []
        with self._transaction(write=True), ExitStack() as browser:
            snapshot = self._load()
            current = self._status(snapshot)
            chromium = current["chromium"]
            inline_session = (
                browser.enter_context(_reuse_inline_browsergym(snapshot.first.plan))
                if worker_timeout is None
                else None
            )
            for progress in _selected_blocks(snapshot, current, block):
                if limit is not None and totals["claimed"] >= limit:
                    break
                if deadline is not None and deadline.is_set():
                    break
                if progress["pending"] == 0:
                    continue
                index = progress["block"]
                workload = snapshot.workload(index)
                path = self._block_path(index)
                if not path.exists():
                    self._prepare(path, workload)
                with BrowserGymRunStore(path) as store:
                    self._checked_status(store, workload, index)
                    receipt = store.run(
                        limit=None if limit is None else limit - totals["claimed"],
                        worker_timeout=worker_timeout,
                        retry_failed=retry_failed,
                        max_attempts=max_attempts,
                        retry_order=retry_order,
                        _expected_chromium=chromium,
                        _deadline=deadline,
                        _inline_session=inline_session,
                    )
                    chromium = store.status()["runtime"]["chromium"] or chromium
                receipts.append({"block": index, **receipt})
                for key in _WORK_COUNTS:
                    totals[key] += receipt.get(key, 0)
        report = {
            "workspace_id": snapshot.id,
            "chromium": chromium,
            "blocks": receipts,
            **totals,
        }
        if deadline is not None:
            report["run_deadline_reached"] = deadline.reached
        return report

    def preview(
        self,
        *,
        limit=None,
        retry_failed=False,
        max_attempts=DEFAULT_BROWSERGYM_ATTEMPTS,
        retry_order="suite",
        block=None,
    ):
        """Read each block's eligible jobs under the phase claim budget without preparing it."""
        attempt_limit = _attempt_limit(limit, retry_failed, max_attempts, retry_order)
        with self._transaction():
            snapshot = self._load()
        options = {
            "retry_failed": retry_failed,
            "max_attempts": max_attempts,
            "retry_order": retry_order,
        }
        selected_jobs = eligible_jobs = 0
        blocks = []
        current = self._status(snapshot)
        for progress in _selected_blocks(snapshot, current, block):
            index = progress["block"]
            remaining = None if limit is None else limit - selected_jobs
            if progress["prepared"]:
                with BrowserGymRunStore(self._block_path(index), readonly=True) as store:
                    previewed = store.preview(limit=remaining, **options)
                eligible, jobs = previewed["eligible"], previewed["selected"]
            else:
                workload = snapshot.workload(index)
                eligible = len(workload.suite.cases)
                jobs = [
                    _preview_job(progress["workload_id"], position, case)
                    for position, case in enumerate(workload.suite.cases[:remaining])
                ]
            selected_jobs += len(jobs)
            eligible_jobs += eligible
            blocks.append(
                {
                    "block": index,
                    "prepared": progress["prepared"],
                    "eligible": eligible,
                    "selected": jobs,
                }
            )
        return {
            "workspace_id": snapshot.id,
            "phase": snapshot.phase,
            "eligible": eligible_jobs,
            "selected_jobs": selected_jobs,
            "effective_attempt_limit": attempt_limit,
            "retry_order": retry_order,
            "blocks": blocks,
        }

    def export(self, block: int, *, allow_partial=False) -> BrowserGymTrace:
        """Export a prepared block as an ordinary independently replayable archive."""
        with self._transaction():
            snapshot = self._load()
        workload = snapshot.workload(block)
        current = self._status(snapshot)["blocks"][block]
        if not current["prepared"]:
            raise ValueError(f"BrowserGym protocol block {block} has not been prepared")
        path = self._block_path(block)
        with BrowserGymRunStore(path, readonly=True) as store:
            self._checked_status(store, workload, block)
            return store.export(allow_partial=allow_partial)

    def checkpoint(self, path: Path) -> dict:
        """Write the sealed phase and its verified committed cases to one local checkpoint."""
        path = Path(path)
        sources = (
            source for database in self._database_paths() for source in _sqlite_files(database)
        )
        _require_distinct_output(path, sources, label="BrowserGym checkpoint")
        workload = self.workload()
        return write_browsergym_protocol_checkpoint(workload, self._captured_blocks(workload), path)

    def _captured_blocks(self, workload):
        for index in range(len(workload.studies)):
            path = self._block_path(index)
            if not path.exists():
                continue
            with BrowserGymRunStore(path, readonly=True) as store:
                status = self._checked_status(store, workload.workload(index), index)
                if status["completed"] == 0:
                    continue
                trace = store.export(allow_partial=True)
            yield index, trace

    def restore_checkpoint(self, path: Path) -> dict:
        """Adopt a verified phase checkpoint and make unfinished cases available for workers."""
        self._require_writable()
        return self._restore_checkpoint(path, BrowserGymProtocolCheckpoint.load(path))

    def _restore_checkpoint(self, path, checkpoint):
        report = checkpoint.report()
        created = self.initialize_from_workload(checkpoint.workload)
        totals = dict.fromkeys(("imported", "already_recorded", "revoked_leases"), 0)
        blocks = []

        def adopt(block, trace):
            receipt = self.import_trace(block, trace)
            for name in totals:
                totals[name] += receipt[name]
            blocks.append(receipt)

        checkpoint._consume(path, adopt)
        return {
            "workspace_id": report["workspace_id"],
            "checkpoint_id": report["checkpoint_id"],
            "created": created,
            **totals,
            "blocks": blocks,
        }

    def import_trace(self, block: int, trace: BrowserGymTrace) -> dict:
        """Adopt portable case evidence into its original planned block."""
        self._require_writable()
        if not isinstance(trace, BrowserGymTrace):
            raise ValueError("BrowserGym protocol import requires a portable BrowserGym trace")
        incoming = _validated_evidence(trace)
        runtime = incoming.to_dict()["runtime"]
        with self._transaction(write=True):
            snapshot = self._load()
            workload = snapshot.workload(block)
            _require_suite_subset(workload.suite, incoming)
            if (
                incoming.dataset.id != workload.dataset.id
                or runtime["packages"] != workload.packages
            ):
                raise ValueError(
                    "BrowserGym protocol import requires the sealed workload and packages"
                )
            chromium = self._status(snapshot)["chromium"]
            if chromium is not None and runtime["chromium"] != chromium:
                raise ValueError(f"BrowserGym protocol import requires Chromium {chromium}")
            path = self._block_path(block)
            if not path.exists():
                self._prepare(path, workload)
            with BrowserGymRunStore(path) as store:
                self._checked_status(store, workload, block)
                receipt = store.import_trace(incoming)
        return {"workspace_id": snapshot.id, "block": block, **receipt}


def merge_browsergym_protocol_checkpoints(sources: Iterable[Path], output: Path) -> dict:
    """Converge verified phase results in a staging workspace and publish their canonical union."""
    if isinstance(sources, (str, Path)):
        raise ValueError("Supply an iterable of BrowserGym checkpoint paths")
    paths = tuple(Path(path) for path in islice(sources, _MAX_FRAGMENTS + 1))
    if not 2 <= len(paths) <= _MAX_FRAGMENTS:
        raise ValueError(f"BrowserGym checkpoint merge requires 2 to {_MAX_FRAGMENTS} inputs")
    output = Path(output)
    _require_distinct_output(output, paths, label="Merged BrowserGym checkpoint")
    with TemporaryDirectory(prefix="webagentbench-protocol-merge-") as temporary:
        with BrowserGymProtocolStore(Path(temporary), create=True) as store:
            for path in paths:
                store.restore_checkpoint(path)
            return store.checkpoint(output)
