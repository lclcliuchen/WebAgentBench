"""Bounded viewport inputs for visual policies on verified browser fixtures."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic

from .browser import _ORIGIN, _digest, _episode_frame, _TaskError
from .browser_visual import _CAPTURE_TIMEOUT_SECONDS, _capture_remaining, _png_payload
from .model import _fields

_MAX_POLICY_PIXELS = 640 * 480
_MAX_POLICY_DIMENSION = 768
_MAX_POLICY_IMAGE_BYTES = 256 << 10
_MAX_POLICY_IMAGES_BYTES = 2 << 20
_MAX_POLICY_IMAGES = 128
_CAPTURE_PROFILE = "viewport-png-v1"


@dataclass(frozen=True)
class BrowserPolicyViewport:
    """Opt in to an exact, bounded viewport screenshot for every model decision."""

    width: int
    height: int

    def __post_init__(self):
        if (
            type(self.width) is not int
            or type(self.height) is not int
            or not 64 <= self.width <= _MAX_POLICY_DIMENSION
            or not 64 <= self.height <= _MAX_POLICY_DIMENSION
            or self.width * self.height > _MAX_POLICY_PIXELS
        ):
            raise ValueError(
                "Policy viewport must use dimensions from 64 to 768 and at most 307200 pixels"
            )

    @property
    def size(self):
        return {"width": self.width, "height": self.height}

    @classmethod
    def from_dict(cls, data):
        """Read a versioned visual observation configuration."""
        _fields(data, {"capture", "width", "height"}, "Browser policy viewport")
        if data["capture"] != _CAPTURE_PROFILE:
            raise ValueError("Unsupported browser policy screenshot capture profile")
        return cls(data["width"], data["height"])

    def to_dict(self):
        return {"capture": _CAPTURE_PROFILE, **self.size}


@dataclass(frozen=True)
class BrowserPolicyImage:
    """An immutable PNG and its identity, validated against the policy viewport."""

    viewport: BrowserPolicyViewport
    png: bytes = field(repr=False)
    id: str = field(init=False)

    def __post_init__(self):
        if not isinstance(self.viewport, BrowserPolicyViewport):
            raise ValueError("Policy screenshot requires a validated viewport")
        if not isinstance(self.png, bytes) or len(self.png) > _MAX_POLICY_IMAGE_BYTES:
            raise ValueError("Policy screenshot exceeds its PNG byte budget")
        width, height, _, _ = _png_payload(self.png)
        if self.viewport.size != {"width": width, "height": height}:
            raise ValueError("Policy screenshot dimensions differ from its viewport")
        object.__setattr__(self, "id", sha256(self.png).hexdigest())

    def to_dict(self):
        return {
            "capture": _CAPTURE_PROFILE,
            "media_type": "image/png",
            "sha256": self.id,
            "size_bytes": len(self.png),
            **self.viewport.size,
        }


class _PolicyImages:
    def __init__(self, viewport):
        self.viewport = viewport
        self.images = {}
        self.total = 0

    def add(self, image):
        if image.viewport != self.viewport:
            raise ValueError("Policy screenshot does not use the declared capture viewport")
        if image.id not in self.images:
            total = self.total + len(image.png)
            if total > _MAX_POLICY_IMAGES_BYTES or len(self.images) == _MAX_POLICY_IMAGES:
                raise ValueError("Policy screenshots exceed the aggregate image budget")
            self.total = total
            self.images[image.id] = image
        return self.images[image.id]

    def resolve(self, identity):
        _fields(
            identity,
            {"capture", "media_type", "sha256", "size_bytes", "width", "height"},
            "Recorded policy screenshot identity",
        )
        digest = _digest(identity["sha256"], "Policy screenshot checksum")
        image = self.images.get(digest)
        if (
            image is None
            or any(type(identity[key]) is not int for key in ("width", "height", "size_bytes"))
            or image.to_dict() != identity
        ):
            raise ValueError("Recorded policy screenshot identity differs from its verified PNG")
        return image

    @classmethod
    def decode(cls, viewport, raw):
        if not isinstance(raw, dict) or len(raw) > _MAX_POLICY_IMAGES:
            raise ValueError("Portable policy screenshot inventory exceeds its record budget")
        result = cls(viewport)
        limit = 4 * ((_MAX_POLICY_IMAGE_BYTES + 2) // 3)
        for digest, encoded in raw.items():
            _digest(digest, "Policy screenshot checksum")
            if not isinstance(encoded, str) or len(encoded) > limit:
                raise ValueError("Portable policy screenshot exceeds its encoded byte budget")
            try:
                data = b64decode(encoded, validate=True)
            except (Base64Error, ValueError):
                raise ValueError("Portable policy screenshot is not valid base64") from None
            if b64encode(data).decode("ascii") != encoded:
                raise ValueError("Portable policy screenshot is not canonical base64")
            if sha256(data).hexdigest() != digest:
                raise ValueError("Portable policy screenshot checksum differs from its PNG bytes")
            result.add(BrowserPolicyImage(viewport, data))
        return result

    def encode(self):
        return {
            digest: b64encode(image.png).decode("ascii")
            for digest, image in sorted(self.images.items())
        }


def _policy_screenshot(page, path, task, frame, deadline):
    """Capture the current fixture and verify its typed observations at the same step."""
    deadline = min(deadline, monotonic() + _CAPTURE_TIMEOUT_SECONDS)
    url = page.url
    if url.partition("#")[0] != f"{_ORIGIN}/{path}":
        raise ValueError("Browser policy screenshot requires the verified local fixture URL")
    from playwright.sync_api import Error as PlaywrightError

    try:
        png = page.screenshot(
            type="png",
            full_page=False,
            scale="css",
            caret="initial",
            animations="allow",
            timeout=_capture_remaining(deadline),
        )
        observed = _episode_frame(page, task, deadline)
    except (PlaywrightError, _TaskError):
        raise ValueError("Unable to capture and verify the policy screenshot") from None
    _capture_remaining(deadline)
    if page.url != url or observed != frame:
        raise ValueError(
            "Browser fixture page or typed observations changed during screenshot capture"
        )
    return png
