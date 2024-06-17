"""Render paired viewport evidence and precise pixel masks into offline HTML."""

import struct
import zlib
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
from html import escape
from typing import TextIO

from .browser_html import _STYLE, _write_fields
from .browser_visual import (
    _PNG_SIGNATURE,
    BrowserVisualEvidence,
    _compare_verified_visual,
    _verify_evidence,
    decode_viewport_png,
)

DEFAULT_VISUAL_REPORT_BYTES = 24 << 20
_MAX_REPORT_BYTES = 128 << 20
_VISUAL_STYLE = """
main { width: min(94rem, 100%); }
.figures { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr)); gap: 1rem; }
.figures figure { margin: 0; min-width: 0; }
.figures img { display: block; height: auto; width: 100%; }
.figures figcaption { margin-top: .5rem; overflow-wrap: anywhere; }
.viewport { position: relative; background: #eaf2ef; border: 1px solid var(--line); }
.target { position: absolute; border: 2px solid #1548cf; box-shadow: 0 0 0 1px #fff inset; }
.target:focus-visible { outline: 2px solid #f8d949; }
.geometry { border-collapse: collapse; width: 100%; text-align: left; }
.geometry td, .geometry th { padding: .35rem .4rem; border-bottom: 1px solid var(--line); }
.geometry td { overflow-wrap: anywhere; }
.changed { border-inline-start: .35rem solid #795083; }
"""
_PIXEL_STATUS = {
    "same_pixels": "Identical pixels",
    "different_pixels": "Pixel change",
    "viewport_mismatch": "Different viewports",
    "runtime_mismatch": "Different browser runtimes",
    "page_mismatch": "Different pages",
    "baseline_only": "Baseline only",
    "candidate_only": "Candidate only",
}


def _png_chunk(kind, payload):
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


@dataclass(frozen=True)
class _Difference:
    count: int
    rectangle: tuple[int, int, int, int] | None
    png: bytes


def _pixel_difference(baseline, candidate):
    left, right = map(decode_viewport_png, (baseline, candidate))
    width, height = left.width, left.height
    stride = (width + 7) // 8 + 1
    rows = bytearray(stride * height)
    count, min_x, min_y, max_x, max_y = 0, width, height, -1, -1
    before, after = (memoryview(item.rgba).cast("I") for item in (left, right))
    for offset, (original, updated) in enumerate(zip(before, after, strict=True)):
        if original == updated:
            continue
        y, x = divmod(offset, width)
        rows[y * stride + 1 + x // 8] |= 0x80 >> (x % 8)
        count += 1
        min_x, min_y = min(min_x, x), min(min_y, y)
        max_x, max_y = max(max_x, x), max(max_y, y)
    if not count:
        return _Difference(0, None, b"")
    rectangle = min_x, min_y, max_x - min_x + 1, max_y - min_y + 1
    png = (
        _PNG_SIGNATURE
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 1, 3, 0, 0, 0))
        + _png_chunk(b"PLTE", bytes.fromhex("eaf2ef722c7b"))
        + _png_chunk(b"IDAT", zlib.compress(rows, level=3))
        + _png_chunk(b"IEND", b"")
    )
    return _Difference(count, rectangle, png)


class _ReportBuffer:
    def __init__(self, budget):
        self.budget = budget
        self.byte_count = 0
        self.parts = []

    def write(self, content):
        self.byte_count += len(content.encode("utf-8"))
        if self.byte_count > self.budget:
            raise ValueError("Visual review exceeds its byte budget; select fewer cases")
        self.parts.append(content)


def _checked_cases(baseline, candidate, case_ids):
    if case_ids is None:
        return None
    if (
        not isinstance(case_ids, (tuple, list))
        or not case_ids
        or not all(isinstance(item, str) for item in case_ids)
    ):
        raise ValueError("Visual review case selection must be a nonempty list of IDs")
    selected = frozenset(case_ids)
    if len(selected) != len(case_ids):
        raise ValueError("Visual review case selection contains duplicate IDs")
    available = {frame.case_id for evidence in (baseline, candidate) for frame in evidence.frames}
    if unknown := selected - available:
        raise ValueError(f"No visual frames for requested cases {', '.join(sorted(unknown))}")
    return selected


def _visual_rows(comparison, only_changes):
    rows = []
    for row in comparison["frames"]:
        same = (
            row["pixel_status"] == "same_pixels"
            and row["same_episode_step"]
            and row["same_outcome"]
            and row["same_geometry"]
        )
        if not only_changes or not same:
            rows.append({**row, "changed": not same})
    for side in ("baseline", "candidate"):
        status = f"{side}_only"
        rows.extend({**row, "pixel_status": status, "changed": True} for row in comparison[status])
    return sorted(rows, key=lambda row: (row["case_id"], row["step"], row["pixel_status"]))


def _image(output, data, width, height, label):
    encoded = b64encode(data).decode("ascii")
    output.write(
        f'<img loading="lazy" width="{width}" height="{height}" '
        f'alt="{escape(label)}" src="data:image/png;base64,{encoded}">\n'
    )


def _bounds_text(target):
    if target is None:
        return "Not requested"
    if target.visible_bounds is None:
        return target.status.replace("_", " ").capitalize()
    return ", ".join(f"{value:g}" for value in target.visible_bounds)


def _frame_figure(output, title, viewport, frame):
    width, height = viewport
    output.write('<figure><div class="viewport">')
    _image(
        output, frame.png, width, height, f"{title} viewport for {frame.case_id}, step {frame.step}"
    )
    for target in frame.targets:
        if target.visible_bounds is None:
            continue
        x, y, span_x, span_y = target.visible_bounds
        output.write(
            '<span class="target" tabindex="0" '
            f'title="{escape(target.test_id)}" aria-label="{escape(target.test_id)}" '
            f'style="left:{x / width:.6%};top:{y / height:.6%};'
            f'width:{span_x / width:.6%};height:{span_y / height:.6%}"></span>'
        )
    output.write(f"</div><figcaption>{title} · {escape(frame.page)}</figcaption></figure>\n")


def _target_table(output, left, right):
    sides = [
        {(item.test_id, item.role or ""): item for item in frame.targets} if frame else {}
        for frame in (left, right)
    ]
    keys = sorted(sides[0].keys() | sides[1].keys())
    if not keys:
        return
    output.write(
        '<table class="geometry"><caption>Visible bounds in CSS pixels (x, y, width, height)</caption>'
        '<thead><tr><th scope="col">Target</th><th scope="col">Role</th>'
        '<th scope="col">Baseline</th><th scope="col">Candidate</th></tr></thead><tbody>'
    )
    for key in keys:
        label, role = key
        before, after = (escape(_bounds_text(items.get(key))) for items in sides)
        output.write(
            f'<tr><th scope="row">{escape(label)}</th><td>{escape(role or "Any")}</td>'
            f"<td>{before}</td><td>{after}</td></tr>"
        )
    output.write("</tbody></table>\n")


def _frame_section(output, row, left, right, viewports, difference):
    caption = _PIXEL_STATUS[row["pixel_status"]]
    if row.get("different_pixels"):
        caption += f" ({row['different_pixels']:,} pixels)"
    style = ' class="changed"' if row["changed"] else ""
    output.write(
        f"<details{style}><summary><strong>{escape(row['case_id'])}</strong> "
        f"Step {row['step']} · {caption}</summary>\n"
    )
    fields = []
    for key, label in (
        ("same_episode_step", "Episode step"),
        ("same_outcome", "Outcome"),
        ("same_geometry", "Geometry"),
    ):
        if key in row:
            state = row[key]
            fields.append(
                (label, "Unavailable" if state is None else "Identical" if state else "Changed")
            )
    if difference is not None and difference.rectangle:
        fields.append(
            ("Changed bounds (x, y, width, height)", ", ".join(map(str, difference.rectangle)))
        )
    if fields:
        _write_fields(output, fields)
    output.write('<div class="figures">\n')
    for title, frame, viewport in zip(
        ("Baseline", "Candidate"), (left, right), viewports, strict=True
    ):
        if frame is not None:
            _frame_figure(output, title, viewport, frame)
    if difference is not None and difference.png:
        output.write('<figure><div class="viewport">')
        _image(
            output, difference.png, *viewports[0], "Purple pixels changed between the two viewports"
        )
        output.write("</div><figcaption>Changed pixels in purple</figcaption></figure>\n")
    output.write("</div>\n")
    _target_table(output, left, right)
    output.write("</details>\n")


def write_browser_visual_report(
    baseline: BrowserVisualEvidence,
    candidate: BrowserVisualEvidence,
    destination: TextIO,
    *,
    case_ids: list[str] | tuple[str, ...] | None = None,
    only_changes: bool = False,
    max_bytes: int = DEFAULT_VISUAL_REPORT_BYTES,
):
    """Write a self-contained paired visual review after verifying both archives.

    Args:
        baseline: Reference screenshots and trace evidence.
        candidate: Screenshots and trace evidence to compare with the baseline.
        destination: Text stream that receives the verified HTML.
        case_ids: Optional exact set of case IDs to include.
        only_changes: Omit pairs whose pixels, step, outcome, and geometry match.
        max_bytes: Upper bound on the UTF-8 document size.

    Returns:
        Evidence identities, frame counts, and the exact UTF-8 byte count.

    Raises:
        ValueError: Invalid evidence, selection, or document byte budget.
    """
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_REPORT_BYTES:
        raise ValueError(f"Visual review byte budget must be between 1 and {_MAX_REPORT_BYTES}")
    if type(only_changes) is not bool:
        raise ValueError("Visual review changes-only flag must be boolean")
    baseline, candidate = _verify_evidence(baseline), _verify_evidence(candidate)
    cases = _checked_cases(baseline, candidate, case_ids)
    deltas, mask_bytes = {}, 0

    def inspect(before, after):
        nonlocal mask_bytes
        difference = _pixel_difference(before, after)
        mask_bytes += len(difference.png)
        if mask_bytes > max_bytes:
            raise ValueError("Visual review exceeds its byte budget; select fewer cases")
        deltas[sha256(before).hexdigest(), sha256(after).hexdigest()] = difference
        return difference.count

    comparison = _compare_verified_visual(baseline, candidate, inspect_pixels=inspect, cases=cases)
    rows = _visual_rows(comparison, only_changes)
    viewports = (
        (baseline.spec.width, baseline.spec.height),
        (candidate.spec.width, candidate.spec.height),
    )
    before, after = (
        {(frame.case_id, frame.step): frame for frame in evidence.frames}
        for evidence in (baseline, candidate)
    )
    output = _ReportBuffer(max_bytes)
    output.write(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
        f"<title>Browser visual review</title><style>{_STYLE}{_VISUAL_STYLE}</style>"
        "</head><body><main><h1>Browser visual review</h1>\n"
    )
    _write_fields(
        output,
        (
            ("Baseline evidence", comparison["baseline_evidence_id"]),
            ("Candidate evidence", comparison["candidate_evidence_id"]),
            ("Dataset", "Shared" if comparison["same_dataset"] else "Different"),
            ("Frames shown", len(rows)),
        ),
    )
    if not rows:
        output.write("<p>No frames match the selected view.</p>\n")
    for row in rows:
        key = row["case_id"], row["step"]
        left = None if row["pixel_status"] == "candidate_only" else before[key]
        right = None if row["pixel_status"] == "baseline_only" else after[key]
        difference = deltas.get((left.image_id, right.image_id)) if left and right else None
        _frame_section(output, row, left, right, viewports, difference)
    output.write("</main></body></html>\n")
    destination.writelines(output.parts)
    return {
        "baseline_evidence_id": comparison["baseline_evidence_id"],
        "candidate_evidence_id": comparison["candidate_evidence_id"],
        "frames_shown": len(rows),
        "changed_frames": sum(row["changed"] for row in rows),
        "bytes": output.byte_count,
    }
