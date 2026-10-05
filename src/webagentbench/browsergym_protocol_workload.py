"""Package a sealed BrowserGym protocol phase for another local workspace."""

from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from .browsergym import _MAX_ARCHIVE_BYTES, _write_archive
from .browsergym_protocol import BrowserGymProtocol
from .browsergym_suite import _read_json
from .browsergym_workload import BrowserGymWorkload
from .model import _fields, fingerprint

_FORMAT = "webagentbench.browsergym-protocol-workload.v1"
_MAX_WORKLOAD_BYTES = 2 * _MAX_ARCHIVE_BYTES


@dataclass(frozen=True)
class BrowserGymProtocolWorkload:
    """A protocol phase and the common inputs sealed across its planned blocks."""

    protocol: BrowserGymProtocol
    phase: str
    first: BrowserGymWorkload

    @classmethod
    def from_inputs(cls, protocol, phase, dataset, plan, packages):
        """Seal the phase schedule, fixture bytes, dataset, and package versions."""
        if not isinstance(protocol, BrowserGymProtocol):
            raise ValueError("BrowserGym phase work requires a protocol")
        protocol = BrowserGymProtocol.from_dict(protocol.to_dict())
        suite = protocol.study(phase, block=0).schedule()
        first = BrowserGymWorkload.from_inputs(dataset, plan, suite, packages)
        return cls(protocol, phase, first)

    @classmethod
    def load(cls, path: Path):
        """Open and validate an offline phase workload without browser packages."""
        return cls.from_dict(_read_json(Path(path), _MAX_WORKLOAD_BYTES))

    @classmethod
    def from_dict(cls, document):
        """Validate a portable phase definition and restore all original fixture bytes."""
        _fields(
            document,
            {"format", "workspace_id", "protocol", "phase", "first"},
            "BrowserGym protocol workload",
        )
        if document["format"] != _FORMAT:
            raise ValueError("Unsupported BrowserGym protocol workload format")
        workload = cls._from_definition(document)
        if document["workspace_id"] != workload.id:
            raise ValueError("BrowserGym protocol workload identity differs from its contents")
        return workload

    @classmethod
    def _from_definition(cls, document):
        workload = cls(
            BrowserGymProtocol.from_dict(document["protocol"]),
            document["phase"],
            BrowserGymWorkload.from_dict(document["first"]),
        )
        workload._require_first_block()
        return workload

    @cached_property
    def studies(self):
        """Compile the original ordered study blocks for the sealed phase."""
        return self.protocol.studies(self.phase)

    @cached_property
    def id(self):
        return fingerprint(
            {
                "protocol_id": self.protocol.id,
                "phase": self.phase,
                "first_workload_id": self.first.id,
            }
        )

    def _require_first_block(self):
        if self.first.suite != self.studies[0].schedule():
            raise ValueError("BrowserGym protocol workload does not seal its first planned block")

    def _validate_block(self, block):
        if type(block) is not int or not 0 <= block < len(self.studies):
            raise ValueError(f"BrowserGym protocol block must be from 0 to {len(self.studies) - 1}")

    def workload(self, block: int) -> BrowserGymWorkload:
        """Derive the portable workload for a zero-based block of this phase."""
        self._validate_block(block)
        return replace(self.first, suite=self.studies[block].schedule())

    def _definition(self):
        self._require_first_block()
        return {
            "protocol": self.protocol.to_dict(),
            "phase": self.phase,
            "first": self.first.to_dict(),
        }

    def to_dict(self):
        """Return the validated phase document in its portable format."""
        return {"format": _FORMAT, "workspace_id": self.id, **self._definition()}

    def save(self, path: Path):
        """Atomically write the portable phase workload to a local file."""
        _write_archive(
            Path(path), self.to_dict(), _MAX_WORKLOAD_BYTES, "BrowserGym protocol workload"
        )
