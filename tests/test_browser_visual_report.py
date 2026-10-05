import json
import struct
import tempfile
import unittest
import zlib
from base64 import b64decode
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path

from test_browser_visual import _fixture, _png, _synthetic

from webagentbench import (
    BrowserVisualSpec,
    VisualTargetGeometry,
    write_browser_visual_report,
)
from webagentbench.cli import main


class _Images(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.images = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            values = dict(attrs)
            self.images.append((values["alt"], b64decode(values["src"].split(",", 1)[1])))


def _edited_frame(points):
    pixels = [bytearray(b"\x00" + b"\x01\x02\x03" * 64) for _ in range(64)]
    for x, y in points:
        pixels[y][1 + 3 * x] = 127
    return _png(64, 64, b"".join(pixels))


def _mask_pixels(png):
    width, height, depth, color, *_ = struct.unpack(">IIBBBBB", png[16:29])
    if (depth, color) != (1, 3):
        raise AssertionError("Expected an indexed, single-bit PNG mask")
    idat = png.index(b"IDAT")
    size = struct.unpack(">I", png[idat - 4 : idat])[0]
    raw = zlib.decompress(png[idat + 4 : idat + 4 + size])
    row_bytes = 1 + (width + 7) // 8
    return {
        (x, y)
        for y in range(height)
        for x in range(width)
        if raw[row_bytes * y + 1 + x // 8] & (128 >> (x % 8))
    }


class BrowserVisualReviewTests(unittest.TestCase):
    def test_review_preserves_original_images_and_marks_exact_changed_pixels(self):
        points = {(7, 3), (8, 3), (31, 7)}
        baseline, candidate = _synthetic(), _synthetic(_edited_frame(points))
        output = StringIO()
        receipt = write_browser_visual_report(
            baseline, candidate, output, only_changes=True, case_ids=["put-toggle"]
        )
        html = output.getvalue()
        self.assertEqual(receipt["bytes"], len(html.encode("utf-8")))
        self.assertEqual((receipt["frames_shown"], receipt["changed_frames"]), (1, 1))
        self.assertIn("7, 3, 25, 5", html)
        self.assertIn("3 pixels", html)
        self.assertIn("Content-Security-Policy", html)
        self.assertNotIn("<script", html)
        images = _Images(html).images
        self.assertEqual(len(images), 3)
        self.assertEqual(images[0][1], baseline.png("put-toggle", 1))
        self.assertEqual(images[1][1], candidate.png("put-toggle", 1))
        self.assertEqual(_mask_pixels(images[2][1]), points)

    def test_review_distinguishes_geometry_and_disjoint_dataset_records(self):
        spec = BrowserVisualSpec.from_dict(
            {
                "schema_version": 1,
                "viewport": {"width": 64, "height": 64},
                "targets": [{"test_id": "parcel", "role": None}],
            }
        )
        bounds = (3.0, 4.0, 25.0, 10.0)
        first = VisualTargetGeometry("parcel", None, "visible", bounds, bounds)
        second = VisualTargetGeometry("parcel", None, "hidden")
        baseline = _synthetic(spec=spec, targets=(first,))
        output = StringIO()
        receipt = write_browser_visual_report(
            baseline, _synthetic(spec=spec, targets=(second,)), output, only_changes=True
        )
        self.assertEqual(receipt["changed_frames"], 3)
        self.assertIn("3, 4, 25, 10", output.getvalue())
        self.assertIn('title="parcel"', output.getvalue())
        self.assertIn("<td>Hidden</td>", output.getvalue())
        self.assertNotIn("Changed pixels in purple", output.getvalue())

        dataset, plan = _fixture()
        other = replace(dataset, name="Separate visual dataset")
        candidate = _synthetic(inputs=(other, replace(plan, dataset_id=other.id)))
        output = StringIO()
        result = write_browser_visual_report(_synthetic(), candidate, output)
        self.assertEqual(result["frames_shown"], 6)
        self.assertEqual(output.getvalue().count("Baseline only"), 3)
        self.assertEqual(output.getvalue().count("Candidate only"), 3)

    def test_report_validates_settings_and_enforces_budget_before_publication(self):
        baseline = _synthetic()
        output = StringIO()
        result = write_browser_visual_report(baseline, baseline, output, only_changes=True)
        self.assertEqual(result["frames_shown"], 0)
        self.assertFalse(_Images(output.getvalue()).images)
        for options, message in (
            ({"case_ids": []}, "nonempty list"),
            ({"case_ids": ["put-toggle"] * 2}, "duplicate IDs"),
            ({"case_ids": ["missing"]}, "No visual frames"),
            ({"max_bytes": True}, "must be between"),
            ({"only_changes": 1}, "must be boolean"),
            ({"max_bytes": 16}, "exceeds its byte budget"),
        ):
            with self.subTest(options=options):
                output = StringIO()
                with self.assertRaisesRegex(ValueError, message):
                    write_browser_visual_report(baseline, baseline, output, **options)
                self.assertEqual(output.getvalue(), "")

    def test_visual_review_cli_preserves_prior_html_and_archives_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline, candidate, destination = (
                root / name for name in ("a.zip", "b.zip", "view.html")
            )
            _synthetic().save(baseline)
            _synthetic(_edited_frame({(2, 2)})).save(candidate)
            command = ["benchmark", "browser-visual-html", str(baseline), str(candidate)]
            with redirect_stdout(StringIO()) as printed:
                self.assertEqual(main([*command, str(destination), "--only-changes"]), 0)
            original = destination.read_bytes()
            self.assertEqual(json.loads(printed.getvalue())["bytes"], len(original))
            alias = root / "existing.html"
            alias.hardlink_to(baseline)
            for args, message in (
                ([str(destination), "--max-bytes", "32"], "exceeds its byte budget"),
                ([str(alias)], "must differ from its inputs"),
            ):
                with (
                    redirect_stderr(StringIO()) as errors,
                    self.assertRaises(SystemExit) as failure,
                ):
                    main([*command, *args])
                self.assertEqual(failure.exception.code, 2)
                self.assertIn(message, errors.getvalue())
            self.assertEqual(destination.read_bytes(), original)
            self.assertEqual(alias.read_bytes(), baseline.read_bytes())
            self.assertEqual(len(list(root.iterdir())), 4)
