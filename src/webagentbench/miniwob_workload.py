"""Portable official MiniWoB suites with their exact pinned fixture bytes."""

from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from .browser import _MAX_FILE_BYTES, _MAX_TOTAL_BYTES
from .browsergym import _asset_map, _encoded, _write_archive
from .browsergym_suite import _read_json
from .miniwob import (
    _ORIGIN,
    _RUN_BYTES,
    MINIWOB_REVISION,
    MiniWoBSuite,
    _fixture_routes,
    _load_fixtures,
    _validate_recorded_runtime,
)
from .miniwob_shards import partition_miniwob_suite
from .model import _fields, fingerprint

_FORMAT = "webagentbench.miniwob-workload.v1"


def _definition(suite, packages):
    return {
        "suite": suite.to_dict(),
        "miniwob_revision": MINIWOB_REVISION,
        "assets": suite.assets,
        "packages": packages,
    }


@dataclass(frozen=True)
class MiniWoBWorkload:
    """A sealed MiniWoB suite, its official assets, and its worker package versions."""

    suite: MiniWoBSuite
    _versions: tuple[tuple[str, str], ...] = field(repr=False)
    _fixtures: tuple[tuple[str, bytes], ...] = field(repr=False)

    @classmethod
    def from_inputs(cls, suite: MiniWoBSuite, assets: Path, packages: dict):
        """Seal local copies of the official fixtures required by the suite."""
        if not isinstance(suite, MiniWoBSuite):
            raise ValueError("MiniWoB workload requires a sealed suite")
        suite = MiniWoBSuite.from_dict(suite.to_dict())
        routes = _load_fixtures(suite, assets)
        fixtures = {name: routes[f"{_ORIGIN}/{name}"][0] for name in suite.assets}
        return cls._from_fixtures(suite, packages, fixtures)

    @classmethod
    def _from_fixtures(cls, suite, packages, fixtures):
        _validate_recorded_runtime(packages, require_chromium=False)
        if fixtures.keys() != suite.assets.keys():
            raise ValueError("MiniWoB workload fixture paths differ from the pinned suite")
        if any(
            not isinstance(body, bytes) or len(body) > _MAX_FILE_BYTES for body in fixtures.values()
        ) or (sum(len(body) for body in fixtures.values()) > _MAX_TOTAL_BYTES):
            raise ValueError("MiniWoB workload fixtures exceed the supported byte budget")
        _fixture_routes(suite, fixtures.__getitem__)
        return cls(suite, tuple(sorted(packages.items())), tuple(sorted(fixtures.items())))

    @property
    def packages(self) -> dict:
        """Read the worker versions recorded with the suite."""
        return dict(self._versions)

    @property
    def fixtures(self) -> dict:
        """Access a copy of the official fixture bodies indexed by their pinned paths."""
        return dict(self._fixtures)

    @cached_property
    def id(self) -> str:
        """Return the identity used by durable MiniWoB worker queues."""
        return fingerprint(_definition(self.suite, self.packages))

    @classmethod
    def load(cls, path: Path):
        """Read and verify a portable workload without importing a browser runtime."""
        return cls.from_dict(_read_json(Path(path), _RUN_BYTES))

    @classmethod
    def from_dict(cls, raw):
        """Restore only the exact official assets required by the recorded MiniWoB suite."""
        _fields(
            raw,
            {
                "format",
                "workload_id",
                "suite",
                "miniwob_revision",
                "assets",
                "packages",
                "fixtures",
            },
            "MiniWoB workload package",
        )
        if raw["format"] != _FORMAT:
            raise ValueError("Unsupported MiniWoB workload package format")
        suite = MiniWoBSuite.from_dict(raw["suite"])
        expected = suite.assets
        if raw["miniwob_revision"] != MINIWOB_REVISION or raw["assets"] != expected:
            raise ValueError("MiniWoB workload asset pins differ from its official suite")
        digests = set(expected.values())
        archive = _asset_map(
            raw["fixtures"],
            max_count=len(digests),
            max_bytes=_MAX_FILE_BYTES,
            max_total=_MAX_TOTAL_BYTES,
            label="MiniWoB workload assets",
        )
        if archive.keys() != digests:
            raise ValueError("MiniWoB workload fixture checksums differ from its official suite")
        workload = cls._from_fixtures(
            suite, raw["packages"], {name: archive[digest] for name, digest in expected.items()}
        )
        if raw["workload_id"] != workload.id:
            raise ValueError("MiniWoB workload identity differs from its contents")
        return workload

    def to_dict(self) -> dict:
        """Return a canonical package with content-addressed official fixture bytes."""
        suite = MiniWoBSuite.from_dict(self.suite.to_dict())
        workload = self._from_fixtures(suite, self.packages, self.fixtures)
        expected = suite.assets
        return {
            "format": _FORMAT,
            "workload_id": workload.id,
            **_definition(suite, workload.packages),
            "fixtures": _encoded((expected[name], body) for name, body in workload._fixtures),
        }

    def partition(self, shard: tuple[int, int]):
        """Dispatch a positional MiniWoB shard with its own required official fixtures."""
        suite = partition_miniwob_suite(self.suite, shard)
        original = self.fixtures
        return self._from_fixtures(
            suite, self.packages, {name: original[name] for name in suite.assets}
        )

    def save(self, path: Path):
        """Atomically write the verified workload to a portable JSON document."""
        _write_archive(Path(path), self.to_dict(), _RUN_BYTES, "MiniWoB workload")
