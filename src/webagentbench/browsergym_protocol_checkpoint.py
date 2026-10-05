"""Portable BrowserGym phase checkpoints with independently verified block traces."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .browsergym import (
    _MAX_ARCHIVE_BYTES,
    BrowserGymTrace,
    _archive_document,
    _restore_bundle,
    _validated_evidence,
)
from .browsergym_merge import _require_suite_subset
from .browsergym_protocol_workload import (
    _MAX_WORKLOAD_BYTES,
    BrowserGymProtocolWorkload,
)
from .jsonl_table import _write_jsonl
from .model import _fields, fingerprint, json_text, load_json

_FORMAT = "webagentbench.browsergym-protocol-checkpoint.v1"
_HEADER_BYTES = _MAX_WORKLOAD_BYTES + 128
_BLOCK_BYTES = _MAX_ARCHIVE_BYTES + 128


class _Inventory:
    def __init__(self, workload):
        self.workload = workload
        self.members = tuple(workload.workload(index) for index in range(len(workload.studies)))
        self.blocks = [
            {
                "block": block,
                "workload_id": member.id,
                "planned_cases": len(member.suite.cases),
                "recorded_cases": 0,
                "trace_id": None,
            }
            for block, member in enumerate(self.members)
        ]
        self.chromium = None
        self._previous = -1

    def add(self, block, trace):
        self.workload._validate_block(block)
        planned = self.members[block]
        if block <= self._previous:
            raise ValueError("BrowserGym checkpoint blocks must be distinct and in schedule order")
        _require_suite_subset(planned.suite, trace)
        runtime = trace.to_dict()["runtime"]
        if trace.dataset.id != planned.dataset.id or runtime["packages"] != planned.packages:
            raise ValueError("BrowserGym checkpoint trace differs from its sealed workload")
        if self.chromium is not None and self.chromium != runtime["chromium"]:
            raise ValueError("BrowserGym checkpoint requires one Chromium runtime across blocks")
        self.chromium = runtime["chromium"]
        self._previous = block
        self.blocks[block].update(recorded_cases=len(trace.suite.cases), trace_id=trace.id)
        return self.blocks[block]

    def report(self):
        planned = sum(row["planned_cases"] for row in self.blocks)
        recorded = sum(row["recorded_cases"] for row in self.blocks)
        report = {
            "format": _FORMAT,
            "workspace_id": self.workload.id,
            "protocol_id": self.workload.protocol.id,
            "phase": self.workload.phase,
            "chromium": self.chromium,
            "planned_cases": planned,
            "recorded_cases": recorded,
            "complete": planned == recorded,
            "blocks": self.blocks,
        }
        return {"checkpoint_id": fingerprint(report), **report}


def _write_line(write, line, maximum):
    encoded = json_text(line).encode("ascii") + b"\n"
    if len(encoded) > maximum:
        raise ValueError("BrowserGym checkpoint record exceeds its byte budget")
    write(encoded)


def _read_line(stream, maximum):
    line = stream.readline(maximum + 1)
    if not line or len(line) > maximum or not line.endswith(b"\n"):
        raise ValueError("BrowserGym checkpoint has a missing, oversized, or incomplete record")
    try:
        return load_json(line.decode("ascii"))
    except (UnicodeError, RecursionError) as error:
        raise ValueError("BrowserGym checkpoint record is not valid JSON") from error


def write_browsergym_protocol_checkpoint(
    workload: BrowserGymProtocolWorkload,
    blocks: Iterable[tuple[int, BrowserGymTrace]],
    path: Path,
) -> dict:
    """Write a verified phase and its completed block results as a bounded local stream."""
    if not isinstance(workload, BrowserGymProtocolWorkload):
        raise ValueError("BrowserGym checkpoint requires a sealed phase workload")
    document = workload.to_dict()
    inventory = _Inventory(BrowserGymProtocolWorkload.from_dict(document))

    def emit(write):
        _write_line(write, {"format": _FORMAT, "workload": document}, _HEADER_BYTES)
        for block, trace in blocks:
            if not isinstance(trace, BrowserGymTrace):
                raise ValueError("BrowserGym checkpoints require portable block traces")
            trace = _validated_evidence(trace)
            inventory.add(block, trace)
            _write_line(write, {"block": block, "archive": _archive_document(trace)}, _BLOCK_BYTES)
        report = inventory.report()
        _write_line(write, {"checkpoint": report}, _BLOCK_BYTES)
        return report

    return _write_jsonl(path, ".browsergym-checkpoint-", emit)


def _scan(path, *, workspace_id=None, consume=None):
    with Path(path).open("rb") as stream:
        header = _read_line(stream, _HEADER_BYTES)
        _fields(header, {"format", "workload"}, "BrowserGym checkpoint header")
        if header["format"] != _FORMAT:
            raise ValueError("Unsupported BrowserGym checkpoint format")
        workload = BrowserGymProtocolWorkload.from_dict(header["workload"])
        if workspace_id is not None and workspace_id != workload.id:
            raise ValueError("BrowserGym checkpoint workspace identity changed")
        inventory = _Inventory(workload)
        while True:
            row = _read_line(stream, _BLOCK_BYTES)
            if isinstance(row, dict) and "checkpoint" in row:
                _fields(row, {"checkpoint"}, "BrowserGym checkpoint footer")
                report = inventory.report()
                if json_text(row["checkpoint"]) != json_text(report) or stream.read(1):
                    raise ValueError("BrowserGym checkpoint inventory differs from its evidence")
                return workload, report
            _fields(row, {"block", "archive"}, "BrowserGym checkpoint block record")
            trace = _restore_bundle(row["archive"])
            recorded = inventory.add(row["block"], trace)
            if consume is not None:
                consume(row["block"], trace, recorded)


@dataclass(frozen=True)
class BrowserGymProtocolCheckpoint:
    """A reconstructed protocol and the receipt of its verified portable outcomes."""

    workload: BrowserGymProtocolWorkload
    _report: str

    @classmethod
    def load(cls, path: Path):
        """Verify every block and the complete inventory without opening a browser."""
        workload, report = _scan(path)
        return cls(workload, json_text(report))

    def report(self):
        """Return the measured block coverage and checkpoint identity."""
        return load_json(self._report)

    def _consume(self, path, consume):
        expected = self.report()

        def checked(block, trace, record):
            if record != expected["blocks"][block]:
                raise ValueError("BrowserGym checkpoint block changed after verification")
            consume(block, trace)

        _, actual = _scan(path, workspace_id=self.workload.id, consume=checked)
        if actual != expected:
            raise ValueError("BrowserGym checkpoint changed after verification")
