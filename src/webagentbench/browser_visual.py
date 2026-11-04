"""Verified screenshot and geometry evidence for local browser episodes."""

import os
import platform
import struct
import sys
import zlib
from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256
from importlib.metadata import version
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from .benchmark import BenchmarkDataset
from .browser import (
    _MAX_FILE_BYTES,
    _MAX_FILES,
    _MAX_TOTAL_BYTES,
    _MAX_TRACE_BYTES,
    _ORIGIN,
    DEFAULT_TIMEOUT_MS,
    BrowserPlan,
    BrowserRun,
    _bounded_read,
    _digest,
    _fixture_path,
    _open_chromium,
    _validate_timeout,
)
from .browser_episode import EPISODE_SCHEMA_VERSION
from .browser_report import _read_run, _validated_plan
from .browser_study_archive import _record
from .browser_types import _target
from .model import _fields, _label, fingerprint, json_text, load_json

_FORMAT = "webagentbench.browser-visual.v1"
_SCHEMA_VERSION = 1
_MAX_DIMENSION = 1920
_MAX_PIXELS = 1920 * 1080
_MAX_PNG_BYTES = 9 << 20
_MAX_IMAGES_BYTES = 64 << 20
_MAX_INDEX_BYTES = 8 << 20
_MAX_SPEC_BYTES = 64 << 10
_MAX_TARGETS = 32
_MAX_FRAMES = 256
_MAX_COORDINATE = 1_000_000
_CAPTURE_TIMEOUT_SECONDS = 5
_INDEX = "visual.json"
_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "dialog",
        "heading",
        "link",
        "list",
        "listbox",
        "listitem",
        "option",
        "progressbar",
        "radio",
        "searchbox",
        "slider",
        "spinbutton",
        "status",
        "switch",
        "tab",
        "table",
        "textbox",
        "tree",
        "treeitem",
    }
)
_GEOMETRY_STATES = frozenset(
    {
        "missing",
        "ambiguous",
        "hidden",
        "role_mismatch",
        "outside_viewport",
        "visible",
    }
)
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _dimensions(width, height, *, minimum=1):
    if (
        type(width) is not int
        or type(height) is not int
        or not minimum <= width <= _MAX_DIMENSION
        or not minimum <= height <= _MAX_DIMENSION
        or width * height > _MAX_PIXELS
    ):
        raise ValueError("Unsupported visual viewport dimensions")
    return width, height


def _png_payload(image):
    if (
        not isinstance(image, bytes)
        or not 8 < len(image) <= _MAX_PNG_BYTES
        or not image.startswith(_PNG_SIGNATURE)
    ):
        raise ValueError("Screenshot must be a bounded PNG")

    offset, header, data, ended, chunks = 8, None, [], False, 0
    after_data = False
    view = memoryview(image)
    while offset + 12 <= len(image):
        length, kind = struct.unpack_from(">I4s", image, offset)
        chunks += 1
        if chunks > 4096 or not kind.isalpha() or kind[2] & 32:
            raise ValueError("PNG has too many chunks or an invalid chunk type")
        offset += 8
        if length > len(image) - offset - 4:
            raise ValueError("PNG chunk is truncated")
        value = view[offset : offset + length]
        if (
            zlib.crc32(value, zlib.crc32(kind))
            != struct.unpack_from(">I", image, offset + length)[0]
        ):
            raise ValueError("PNG chunk checksum differs from its content")
        offset += length + 4
        if header is None:
            if kind != b"IHDR" or length != 13:
                raise ValueError("PNG must begin with one image header")
            width, height, depth, color, compression, filter_method, interlace = struct.unpack(
                ">IIBBBBB",
                value,
            )
            _dimensions(width, height)
            if depth != 8 or color not in (2, 6) or any((compression, filter_method, interlace)):
                raise ValueError("PNG must contain noninterlaced 8-bit RGB or RGBA pixels")
            header = width, height, 3 if color == 2 else 4
        elif kind == b"IDAT":
            if after_data:
                raise ValueError("PNG image-data chunks must be consecutive")
            data.append(value)
        elif kind == b"IEND":
            if length != 0 or offset != len(image) or not data:
                raise ValueError("PNG image-data stream is incomplete")
            ended = True
            break
        elif kind in (b"tRNS", b"acTL", b"fcTL", b"fdAT") or not kind[0] & 32:
            raise ValueError("PNG contains an unsupported critical or animated chunk")
        elif data:
            after_data = True
    if not ended:
        raise ValueError("PNG has no terminal chunk")

    width, height, channels = header
    line_bytes = width * channels + 1
    expected = line_bytes * height
    decompressor = zlib.decompressobj()
    try:
        scanlines = decompressor.decompress(b"".join(data), expected + 1)
    except zlib.error as error:
        raise ValueError("PNG image data is not a valid zlib stream") from error
    if (
        len(scanlines) != expected
        or not decompressor.eof
        or decompressor.unused_data
        or decompressor.unconsumed_tail
        or any(value > 4 for value in scanlines[::line_bytes])
    ):
        raise ValueError("PNG decoded scanlines do not match the viewport")
    return width, height, channels, scanlines


def _paeth(left, up, diagonal):
    estimate = left + up - diagonal
    a, b, c = abs(estimate - left), abs(estimate - up), abs(estimate - diagonal)
    if a <= b and a <= c:
        return left
    return up if b <= c else diagonal


@dataclass(frozen=True)
class ViewportPixels:
    """Raw RGBA samples in row-major order, one pixel per CSS pixel."""

    width: int
    height: int
    rgba: bytes = field(repr=False)


def decode_viewport_png(image: bytes) -> ViewportPixels:
    """Decode screenshot PNG bytes into bounded, lossless RGBA pixel samples."""
    width, height, channels, scanlines = _png_payload(image)
    stride = width * channels
    output = bytearray(b"\xff" * (width * height * 4))
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        filter_type = scanlines[start]
        row = bytearray(scanlines[start + 1 : start + 1 + stride])
        if filter_type == 2:
            row = bytearray((value + up) & 255 for value, up in zip(row, previous, strict=True))
        elif filter_type:
            for index, value in enumerate(row):
                left = row[index - channels] if index >= channels else 0
                up = previous[index]
                if filter_type == 1:
                    predictor = left
                elif filter_type == 3:
                    predictor = (left + up) // 2
                else:
                    diagonal = previous[index - channels] if index >= channels else 0
                    predictor = _paeth(left, up, diagonal)
                row[index] = (value + predictor) & 255
        begin = y * width * 4
        end = begin + width * 4
        if channels == 4:
            output[begin:end] = row
        else:
            for channel in range(3):
                output[begin + channel : end : 4] = row[channel::3]
        previous = row
    return ViewportPixels(width, height, bytes(output))


@dataclass(frozen=True)
class _VisualTarget:
    test_id: str
    role: str | None

    @classmethod
    def from_dict(cls, data):
        extras = {"role"} & data.keys() if isinstance(data, dict) else set()
        _fields(data, {"test_id"} | extras, "Visual target")
        role = data.get("role")
        if role is not None and (not isinstance(role, str) or role not in _ROLES):
            raise ValueError("Visual target role must be a supported ARIA role")
        return cls(_target(data["test_id"]), role)

    def to_dict(self):
        return {"test_id": self.test_id, "role": self.role}


@dataclass(frozen=True)
class BrowserVisualSpec:
    """A bounded viewport and optional named targets for each recorded frame."""

    width: int
    height: int
    targets: tuple[_VisualTarget, ...] = ()

    @classmethod
    def load(cls, path: Path):
        """Read a browser visual specification from local JSON."""
        return cls.from_dict(load_json(_bounded_read(Path(path), _MAX_SPEC_BYTES).decode("utf-8")))

    @classmethod
    def from_dict(cls, document):
        extras = {"targets"} & document.keys() if isinstance(document, dict) else set()
        _fields(document, {"schema_version", "viewport"} | extras, "Browser visual specification")
        if (
            type(document["schema_version"]) is not int
            or document["schema_version"] != _SCHEMA_VERSION
        ):
            raise ValueError("Unsupported browser visual specification version")
        viewport = document["viewport"]
        _fields(viewport, {"width", "height"}, "Visual viewport")
        width, height = _dimensions(viewport["width"], viewport["height"], minimum=64)
        entries = document.get("targets", [])
        if not isinstance(entries, list) or len(entries) > _MAX_TARGETS:
            raise ValueError(f"Visual evidence accepts up to {_MAX_TARGETS} named targets")
        targets = {}
        for entry in entries:
            target = _VisualTarget.from_dict(entry)
            if target.test_id in targets:
                raise ValueError(f"Duplicate visual target {target.test_id!r}")
            targets[target.test_id] = target
        return cls(width, height, tuple(targets[key] for key in sorted(targets)))

    @property
    def viewport(self):
        return {"width": self.width, "height": self.height}

    def to_dict(self):
        return {
            "schema_version": _SCHEMA_VERSION,
            "viewport": self.viewport,
            "targets": [target.to_dict() for target in self.targets],
        }


def _rectangle(values):
    _fields(values, {"x", "y", "width", "height"}, "Target rectangle")
    rect = []
    for key in ("x", "y", "width", "height"):
        number = values[key]
        if (
            type(number) not in (int, float)
            or abs(number) > _MAX_COORDINATE
            or not isfinite(number)
        ):
            raise ValueError("Target coordinates must be bounded finite numbers")
        rect.append(float(number) if number else 0.0)
    if min(rect[2:]) <= 0:
        raise ValueError("Target rectangles require a positive area")
    return tuple(rect)


def _clip(rect, spec):
    x, y, width, height = rect
    left, top = max(x, 0.0), max(y, 0.0)
    right, bottom = min(x + width, float(spec.width)), min(y + height, float(spec.height))
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def _rect_dict(rect):
    return dict(zip(("x", "y", "width", "height"), rect, strict=True)) if rect else None


@dataclass(frozen=True)
class VisualTargetGeometry:
    """A named target's browser bounds and their intersection with the viewport."""

    test_id: str
    role: str | None
    status: str
    bounds: tuple | None = None
    visible_bounds: tuple | None = None

    def to_dict(self):
        return {
            "test_id": self.test_id,
            "role": self.role,
            "status": self.status,
            "bounds": _rect_dict(self.bounds),
            "visible_bounds": _rect_dict(self.visible_bounds),
        }

    @classmethod
    def _from_dict(cls, data, target, spec):
        _fields(data, {"test_id", "role", "status", "bounds", "visible_bounds"}, "Target geometry")
        status = data["status"]
        if (
            data["test_id"] != target.test_id
            or data["role"] != target.role
            or not isinstance(status, str)
            or status not in _GEOMETRY_STATES
            or (status == "role_mismatch" and target.role is None)
        ):
            raise ValueError("Target geometry does not match its request")
        bounds = visible = None
        if status in ("outside_viewport", "visible"):
            bounds = _rectangle(data["bounds"])
            visible = _clip(bounds, spec)
            if (status == "visible") != (visible is not None):
                raise ValueError("Target visibility conflicts with its viewport intersection")
        if json_text(_rect_dict(bounds)) != json_text(data["bounds"]) or json_text(
            _rect_dict(visible)
        ) != json_text(data["visible_bounds"]):
            raise ValueError("Target geometry does not match its viewport")
        return cls(target.test_id, target.role, status, bounds, visible)


def _capture_remaining(deadline):
    remaining = int(1000 * (deadline - monotonic()))
    if remaining <= 0:
        raise ValueError("Browser visual capture exceeded its per-frame deadline")
    return remaining


def _capture_geometry(page, spec, deadline):
    result = []
    for target in spec.targets:
        _capture_remaining(deadline)
        locator = page.get_by_test_id(target.test_id)
        count = locator.count()
        bounds = visible = None
        if count == 0:
            status = "missing"
        elif count > 1:
            status = "ambiguous"
        elif not locator.is_visible():
            status = "hidden"
        elif target.role is not None and locator.and_(page.get_by_role(target.role)).count() != 1:
            status = "role_mismatch"
        else:
            box = locator.bounding_box(timeout=_capture_remaining(deadline))
            if box is None:
                status = "hidden"
            else:
                bounds = _rectangle(box)
                visible = _clip(bounds, spec)
                status = "visible" if visible else "outside_viewport"
        result.append(VisualTargetGeometry(target.test_id, target.role, status, bounds, visible))
    return tuple(result)


@dataclass(frozen=True)
class _VisualRuntime:
    chromium: str
    playwright: str
    system: str
    system_release: str
    machine: str

    @classmethod
    def local(cls, chromium):
        return cls(
            chromium, version("playwright"), sys.platform, platform.release(), platform.machine()
        )

    @classmethod
    def from_dict(cls, data, run):
        _fields(
            data,
            {"engine", "chromium", "playwright", "system", "system_release", "machine"},
            "Visual runtime",
        )
        if data["engine"] != "chromium" or data["chromium"] != run.browser_version:
            raise ValueError("Visual runtime does not match the verified browser trace")
        values = tuple(
            _label(data[key], f"Visual runtime {key}")
            for key in ("chromium", "playwright", "system", "system_release", "machine")
        )
        if any(len(value) > 128 for value in values):
            raise ValueError("Visual runtime labels exceed their length limit")
        return cls(*values)

    def to_dict(self):
        return {
            "engine": "chromium",
            "chromium": self.chromium,
            "playwright": self.playwright,
            "system": self.system,
            "system_release": self.system_release,
            "machine": self.machine,
        }


@dataclass(frozen=True)
class BrowserVisualFrame:
    """The PNG and target geometry bound to one verified episode step."""

    case_id: str
    step: int
    page: str
    outcome_id: str
    step_id: str
    image_id: str
    targets: tuple[VisualTargetGeometry, ...]
    png: bytes = field(repr=False)

    def _record(self):
        return {
            "case_id": self.case_id,
            "step": self.step,
            "page": self.page,
            "outcome_id": self.outcome_id,
            "step_id": self.step_id,
            "image_id": self.image_id,
            "targets": [target.to_dict() for target in self.targets],
        }

    @cached_property
    def id(self):
        return fingerprint(self._record())

    def to_dict(self):
        return {**self._record(), "frame_id": self.id}


def _step_records(run):
    for outcome in run.outcomes:
        outcome_id = fingerprint(outcome.to_dict())
        for index, step in enumerate(outcome.episode.steps):
            yield outcome.case_id, index, step.page, outcome_id, fingerprint(step.to_dict())


@dataclass(frozen=True)
class BrowserVisualEvidence:
    """Portable screenshots bound to an episode plan, runtime, dataset, and trace."""

    dataset: BenchmarkDataset
    plan: BrowserPlan
    run: BrowserRun
    spec: BrowserVisualSpec
    runtime: _VisualRuntime
    frames: tuple[BrowserVisualFrame, ...]

    def _manifest(self):
        return {
            "format": _FORMAT,
            "dataset_id": self.dataset.id,
            "plan_id": self.plan.id,
            "run_id": self.run.to_dict()["run_id"],
            "spec": self.spec.to_dict(),
            "runtime": self.runtime.to_dict(),
            "frames": [frame.to_dict() for frame in self.frames],
        }

    @cached_property
    def id(self):
        return fingerprint(self._manifest())

    def to_dict(self):
        """Return archive metadata and frame identities without the binary payloads."""
        manifest = self._manifest()
        return {**manifest, "evidence_id": fingerprint(manifest)}

    def png(self, case_id: str, step: int) -> bytes:
        """Return the original PNG bytes for one zero-based episode step."""
        if type(step) is int:
            for frame in self.frames:
                if frame.case_id == case_id and frame.step == step:
                    return frame.png
        raise ValueError(f"No visual frame for case {case_id!r} at step {step!r}")

    def save(self, path: Path):
        """Write a deterministic, verified archive atomically."""
        _save_archive(self, Path(path))

    @classmethod
    def load(cls, path: Path):
        """Read and verify a portable browser visual archive."""
        return _load_archive(Path(path))


def _check_plan(dataset, plan):
    plan = _validated_plan(dataset, plan)
    if plan.schema_version != EPISODE_SCHEMA_VERSION:
        raise ValueError("Browser visual evidence requires an episode plan")
    if sum(task.max_steps + 1 for task in plan.tasks) > _MAX_FRAMES:
        raise ValueError(f"Browser visual evidence supports at most {_MAX_FRAMES} planned frames")
    return plan


def _image_validator(spec):
    checked = set()
    total = 0

    def validate(image, image_id):
        nonlocal total
        if not isinstance(image, bytes) or sha256(image).hexdigest() != image_id:
            raise ValueError("Visual image checksum differs from its PNG bytes")
        if image_id not in checked:
            total += len(image)
            if total > _MAX_IMAGES_BYTES:
                raise ValueError("Browser visual PNGs exceed the image byte budget")
            width, height, _, _ = _png_payload(image)
            if (width, height) != (spec.width, spec.height):
                raise ValueError("Visual image dimensions differ from the declared viewport")
            checked.add(image_id)

    return validate


def _verified_frames(run, spec, records, read_image):
    expected = tuple(_step_records(run))
    if (
        not isinstance(records, list)
        or len(records) != len(expected)
        or len(expected) > _MAX_FRAMES
    ):
        raise ValueError("Visual evidence must contain exactly one frame per verified episode step")
    validate_image = _image_validator(spec)
    result = []
    for record, binding in zip(records, expected, strict=True):
        _fields(
            record,
            {"case_id", "step", "page", "outcome_id", "step_id", "image_id", "targets", "frame_id"},
            "Visual frame",
        )
        actual = tuple(record[key] for key in ("case_id", "step", "page", "outcome_id", "step_id"))
        if type(record["step"]) is not int or actual != binding:
            raise ValueError("Visual frame does not match its verified episode step and outcome")
        raw_targets = record["targets"]
        if not isinstance(raw_targets, list) or len(raw_targets) != len(spec.targets):
            raise ValueError("Visual frame target inventory differs from its specification")
        targets = tuple(
            VisualTargetGeometry._from_dict(raw, target, spec)
            for raw, target in zip(raw_targets, spec.targets, strict=True)
        )
        image_id = _digest(record["image_id"], "Visual image digest")
        image = read_image(image_id)
        validate_image(image, image_id)
        frame = BrowserVisualFrame(*binding, image_id, targets, image)
        if frame.id != record["frame_id"]:
            raise ValueError("Visual frame identity differs from its contents")
        result.append(frame)
    return tuple(result)


def capture_browser_visual(
    dataset: BenchmarkDataset,
    plan: BrowserPlan,
    spec: BrowserVisualSpec,
    *,
    timeout_ms=DEFAULT_TIMEOUT_MS,
) -> BrowserVisualEvidence:
    """Run a local episode plan and capture one screenshot and geometry record per step."""
    _validate_timeout(timeout_ms)
    dataset = BenchmarkDataset.from_dict(dataset.to_dict())
    plan = _check_plan(dataset, plan)
    spec = BrowserVisualSpec.from_dict(spec.to_dict())
    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError as error:
        raise ValueError("Install the WebAgentBench browser extra to capture visual evidence") from error

    pending, images = {}, {}
    validate_image = _image_validator(spec)

    def observe(page, task, index, step):
        deadline = monotonic() + _CAPTURE_TIMEOUT_SECONDS
        url = page.url
        if url.partition("#")[0] != f"{_ORIGIN}/{step.page}":
            raise ValueError(f"Page changed before visual frame {task.case_id!r}/{index}")
        try:
            geometry = _capture_geometry(page, spec, deadline)
            png = page.screenshot(
                type="png",
                full_page=False,
                scale="css",
                caret="initial",
                animations="allow",
                timeout=_capture_remaining(deadline),
            )
            after = _capture_geometry(page, spec, deadline)
        except PlaywrightError as error:
            raise ValueError(f"Unable to capture visual frame {task.case_id!r}/{index}") from error
        _capture_remaining(deadline)
        if url != page.url or geometry != after:
            raise ValueError(
                f"Page or target geometry changed during frame {task.case_id!r}/{index}"
            )
        image_id = sha256(png).hexdigest()
        validate_image(png, image_id)
        images.setdefault(image_id, png)
        pending[task.case_id, index] = (image_id, geometry)

    with _open_chromium(plan, viewport=spec.viewport, episode_observer=observe) as (
        chromium,
        execute,
    ):
        outcomes = tuple(execute(task, timeout_ms) for task in plan.tasks)
    run = BrowserRun(plan.dataset_id, plan.id, chromium, timeout_ms, outcomes, plan.schema_version)
    run, _, _ = _read_run(plan, run, role="Visual", allow_partial=False)
    frames = []
    for binding in _step_records(run):
        image_id, geometry = pending.pop(binding[:2])
        frames.append(BrowserVisualFrame(*binding, image_id, geometry, images[image_id]))
    if pending:
        raise ValueError("Visual capture produced frames outside the verified episode trace")
    return BrowserVisualEvidence(
        dataset, plan, run, spec, _VisualRuntime.local(chromium), tuple(frames)
    )


def _image_path(digest):
    return f"images/{digest}.png"


def _asset_path(digest):
    return f"fixtures/{digest}"


def _archive_record(archive, entries, name, maximum):
    item = entries.get(name)
    if item is None or not 0 <= item.file_size <= maximum:
        raise ValueError(f"Visual archive record {name!r} is missing or exceeds its byte limit")
    return archive.read(item)


def _archive_json(archive, entries, name, maximum):
    try:
        return load_json(_archive_record(archive, entries, name, maximum).decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError(f"Visual archive record {name!r} is not valid JSON") from error


def _read_archive(archive):
    listing = archive.infolist()
    if not 4 <= len(listing) <= 4 + _MAX_FILES + _MAX_FRAMES:
        raise ValueError("Visual archive has an invalid number of records")
    entries = {}
    for item in listing:
        if (
            item.filename in entries
            or item.is_dir()
            or item.flag_bits & 1
            or item.compress_type != ZIP_STORED
            or item.compress_size != item.file_size
        ):
            raise ValueError("Visual archive requires distinct non-encrypted, uncompressed records")
        entries[item.filename] = item
    if (
        sum(item.file_size for name, item in entries.items() if name.startswith("images/"))
        > _MAX_IMAGES_BYTES
    ):
        raise ValueError("Visual archive PNGs exceed the image byte budget")

    manifest = _archive_json(archive, entries, _INDEX, _MAX_INDEX_BYTES)
    _fields(
        manifest,
        {"format", "dataset_id", "plan_id", "run_id", "spec", "runtime", "frames", "evidence_id"},
        "Visual archive index",
    )
    if manifest["format"] != _FORMAT:
        raise ValueError("Unsupported browser visual archive format")
    dataset = BenchmarkDataset.from_dict(
        _archive_json(archive, entries, "dataset.json", _MAX_TOTAL_BYTES)
    )
    plan_document = _archive_json(archive, entries, "plan.json", _MAX_FILE_BYTES)
    _fields(plan_document, {"schema_version", "dataset_id", "fixtures", "tasks"}, "Archived plan")
    assets = plan_document["fixtures"]
    if not isinstance(assets, list) or not 1 <= len(assets) <= _MAX_FILES:
        raise ValueError("Visual archive has an invalid fixture inventory")
    fixture_lookup = {}
    for asset in assets:
        _fields(asset, {"path", "sha256"}, "Archived fixture")
        fixture_lookup[_fixture_path(asset["path"])] = _asset_path(
            _digest(asset["sha256"], "Fixture digest")
        )
    if (
        sum(item.file_size for name, item in entries.items() if name.startswith("fixtures/"))
        > _MAX_TOTAL_BYTES
    ):
        raise ValueError("Visual archive fixtures exceed their byte budget")
    plan = BrowserPlan._from_manifest(
        plan_document,
        lambda path: _archive_record(archive, entries, fixture_lookup[path], _MAX_FILE_BYTES),
    )
    _check_plan(dataset, plan)
    raw_run = _archive_json(archive, entries, "run.json", _MAX_TRACE_BYTES)
    run, _, _ = _read_run(plan, raw_run, role="Archived visual", allow_partial=False)
    runtime = _VisualRuntime.from_dict(manifest["runtime"], run)
    spec = BrowserVisualSpec.from_dict(manifest["spec"])
    images = {}

    def read_image(image_id):
        if image_id not in images:
            images[image_id] = _archive_record(
                archive, entries, _image_path(image_id), _MAX_PNG_BYTES
            )
        return images[image_id]

    frames = _verified_frames(run, spec, manifest["frames"], read_image)
    expected = {_INDEX, "dataset.json", "plan.json", "run.json", *fixture_lookup.values()}
    expected.update(_image_path(image_id) for image_id in images)
    if entries.keys() != expected:
        raise ValueError("Visual archive record inventory differs from its verified manifest")
    evidence = BrowserVisualEvidence(dataset, plan, run, spec, runtime, frames)
    if json_text(evidence.to_dict()) != json_text(manifest):
        raise ValueError("Visual archive identity differs from its verified contents")
    return evidence


def _load_archive(path):
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            maximum = (
                _MAX_TRACE_BYTES
                + _MAX_INDEX_BYTES
                + 2 * _MAX_TOTAL_BYTES
                + _MAX_IMAGES_BYTES
                + _MAX_FILE_BYTES
            )
            if not 22 <= size <= maximum + (1 << 20):
                raise ValueError("Visual archive exceeds its total byte budget")
            handle.seek(-22, os.SEEK_END)
            footer = struct.unpack("<4s4H2IH", handle.read(22))
            signature, disk, index_disk, local_count, count, directory_size, offset, comment = (
                footer
            )
            if (
                signature != b"PK\x05\x06"
                or disk
                or index_disk
                or comment
                or local_count != count
                or not 4 <= count <= 4 + _MAX_FILES + _MAX_FRAMES
                or directory_size > (256 * count)
                or offset + directory_size + 22 != size
            ):
                raise ValueError("Visual archive has an invalid central directory")
            with ZipFile(handle) as archive:
                if len(archive.infolist()) != count:
                    raise ValueError("Visual archive directory entry count differs from its footer")
                return _read_archive(archive)
    except (BadZipFile, NotImplementedError, RecursionError, struct.error) as error:
        raise ValueError("Invalid browser visual archive") from error


def _verify_evidence(evidence):
    dataset = BenchmarkDataset.from_dict(evidence.dataset.to_dict())
    plan = _check_plan(dataset, evidence.plan)
    run, _, _ = _read_run(plan, evidence.run, role="Visual", allow_partial=False)
    runtime = _VisualRuntime.from_dict(evidence.runtime.to_dict(), run)
    spec = BrowserVisualSpec.from_dict(evidence.spec.to_dict())
    if len(evidence.frames) > _MAX_FRAMES:
        raise ValueError("Browser visual evidence exceeds its frame budget")
    images = {}
    for frame in evidence.frames:
        if not isinstance(frame.png, bytes) or sha256(frame.png).hexdigest() != frame.image_id:
            raise ValueError("Visual image checksum differs from its PNG bytes")
        images[frame.image_id] = frame.png
    frames = _verified_frames(
        run, spec, [frame.to_dict() for frame in evidence.frames], images.__getitem__
    )
    verified = BrowserVisualEvidence(dataset, plan, run, spec, runtime, frames)
    if verified.to_dict() != evidence.to_dict():
        raise ValueError("Visual evidence differs from its verified contents")
    return verified


def _save_archive(evidence, path):
    evidence = _verify_evidence(evidence)
    records = {}
    for name, document, limit in (
        (_INDEX, evidence.to_dict(), _MAX_INDEX_BYTES),
        ("dataset.json", evidence.dataset.to_dict(), _MAX_TOTAL_BYTES),
        ("plan.json", evidence.plan.to_dict(), _MAX_FILE_BYTES),
        ("run.json", evidence.run.to_dict(), _MAX_TRACE_BYTES),
    ):
        data = json_text(document).encode("ascii")
        if len(data) > limit:
            raise ValueError(f"Visual archive record {name!r} exceeds its byte limit")
        records[name] = data
    records.update(
        (_asset_path(fixture.digest), fixture.body) for fixture in evidence.plan.fixtures
    )
    records.update((_image_path(frame.image_id), frame.png) for frame in evidence.frames)
    temporary_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".browser-visual-", delete=False) as handle:
            temporary_path = Path(handle.name)
            with ZipFile(handle, "w", compression=ZIP_STORED) as archive:
                for name, data in sorted(records.items()):
                    _record(archive, name, data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _different_pixels(before, after):
    left = memoryview(decode_viewport_png(before).rgba).cast("I")
    right = memoryview(decode_viewport_png(after).rgba).cast("I")
    return sum(a != b for a, b in zip(left, right, strict=True))


def compare_browser_visual(baseline: BrowserVisualEvidence, candidate: BrowserVisualEvidence):
    """Compare verified local evidence, aligning steps only within the same dataset."""
    return _compare_verified_visual(_verify_evidence(baseline), _verify_evidence(candidate))


def _compare_verified_visual(baseline, candidate, *, inspect_pixels=_different_pixels, cases=None):
    before = {
        (frame.case_id, frame.step): frame
        for frame in baseline.frames
        if cases is None or frame.case_id in cases
    }
    after = {
        (frame.case_id, frame.step): frame
        for frame in candidate.frames
        if cases is None or frame.case_id in cases
    }
    same_dataset = baseline.dataset.id == candidate.dataset.id
    same_viewport = baseline.spec.viewport == candidate.spec.viewport
    same_runtime = baseline.runtime == candidate.runtime
    same_targets = baseline.spec.targets == candidate.spec.targets
    baseline_only = sorted(before.keys() - after.keys() if same_dataset else before)
    candidate_only = sorted(after.keys() - before.keys() if same_dataset else after)
    frames, pixel_counts = [], {}
    for key in sorted(before.keys() & after.keys() if same_dataset else ()):
        left, right = before[key], after[key]
        images = left.image_id, right.image_id
        same_png = images[0] == images[1]
        differences = None
        if not same_viewport:
            status = "viewport_mismatch"
        elif not same_runtime:
            status = "runtime_mismatch"
        elif left.page != right.page:
            status = "page_mismatch"
        else:
            if images not in pixel_counts:
                pixel_counts[images] = 0 if same_png else inspect_pixels(left.png, right.png)
            differences = pixel_counts[images]
            status = "same_pixels" if differences == 0 else "different_pixels"
        frames.append(
            {
                "case_id": left.case_id,
                "step": left.step,
                "baseline_frame_id": left.id,
                "candidate_frame_id": right.id,
                "same_episode_step": left.step_id == right.step_id,
                "same_outcome": left.outcome_id == right.outcome_id,
                "same_geometry": (
                    left.targets == right.targets if same_viewport and same_targets else None
                ),
                "same_png": same_png,
                "pixel_status": status,
                "different_pixels": differences,
            }
        )
    before_manifest, after_manifest = baseline.to_dict(), candidate.to_dict()
    return {
        "schema_version": _SCHEMA_VERSION,
        "baseline_evidence_id": before_manifest["evidence_id"],
        "candidate_evidence_id": after_manifest["evidence_id"],
        "equal": before_manifest["evidence_id"] == after_manifest["evidence_id"],
        "same_dataset": same_dataset,
        "same_plan": baseline.plan.id == candidate.plan.id,
        "same_run": before_manifest["run_id"] == after_manifest["run_id"],
        "same_target_requests": same_targets,
        "viewport": {
            "same": same_viewport,
            "baseline": baseline.spec.viewport,
            "candidate": candidate.spec.viewport,
        },
        "runtime": {
            "same": same_runtime,
            "baseline": baseline.runtime.to_dict(),
            "candidate": candidate.runtime.to_dict(),
        },
        "baseline_only": [{"case_id": case_id, "step": step} for case_id, step in baseline_only],
        "candidate_only": [{"case_id": case_id, "step": step} for case_id, step in candidate_only],
        "frames": frames,
    }


def replay_browser_visual(evidence: BrowserVisualEvidence):
    """Rerun archived fixtures offline and compare the newly captured visual evidence."""
    evidence = _verify_evidence(evidence)
    return compare_browser_visual(
        evidence,
        capture_browser_visual(
            evidence.dataset, evidence.plan, evidence.spec, timeout_ms=evidence.run.timeout_ms
        ),
    )
