import json
import os
import shutil
import struct
import tempfile
import unittest
import zlib
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from webagentbench.benchmark import BenchmarkDataset
from webagentbench.browser import (
    BrowserOutcome,
    BrowserPlan,
    BrowserRun,
    run_browser_benchmark,
)
from webagentbench.browser_episode import EpisodeStep, EpisodeTrace
from webagentbench.browser_visual import (
    BrowserVisualEvidence,
    BrowserVisualFrame,
    BrowserVisualSpec,
    VisualTargetGeometry,
    _VisualRuntime,
    capture_browser_visual,
    compare_browser_visual,
    decode_viewport_png,
    replay_browser_visual,
)
from webagentbench.model import fingerprint

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser" / "visual"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(kind, payload):
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


def _png(width, height, rows, *, color=2, level=6):
    header = struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows, level))
        + _chunk(b"IEND", b"")
    )


def _flat_png(rgb=b"\x01\x02\x03", *, width=64, level=6):
    row = b"\x00" + rgb * width
    return _png(width, 64, row * 64, level=level)


def _fixture():
    return BenchmarkDataset.load(_EXAMPLE / "dataset.json"), BrowserPlan.load(
        _EXAMPLE / "plan.json"
    )


def _write_variant(root, first, second):
    shutil.copytree(_EXAMPLE, root)
    css = root / "fixture.css"
    original = css.read_text(encoding="utf-8")
    css.write_text(original.replace(first, second), encoding="utf-8")
    filename = root / "plan.json"
    manifest = json.loads(filename.read_text(encoding="utf-8"))
    manifest["fixtures"][0]["sha256"] = sha256(css.read_bytes()).hexdigest()
    filename.write_text(json.dumps(manifest), encoding="utf-8")
    return BrowserPlan.load(filename)


def _synthetic(image=None, *, spec=None, runtime=None, missing=False, targets=(), inputs=None):
    dataset, plan = _fixture() if inputs is None else inputs
    task = plan.tasks[0]
    steps, frames = [], []
    state = "put"
    if missing:
        outcome = BrowserOutcome(
            task.case_id, None, 0, task.page, "timeout", "navigation", EpisodeTrace("timeout", ())
        )
    else:
        for index, (value, checked) in enumerate(
            (("", 0), ("Field parcel", 0), ("Field parcel", 1))
        ):
            observations = (("confirmed", checked), ("parcel", value))
            decision, _, _ = task._evaluate(state, observations, index)
            steps.append(EpisodeStep(task.page, state, observations, decision))
            if decision is not None:
                state = decision.next_state
        outcome = BrowserOutcome(
            task.case_id, 1, 2, task.page, episode=EpisodeTrace("success", tuple(steps))
        )
    run = BrowserRun(plan.dataset_id, plan.id, "test", 1000, (outcome,), plan.schema_version)
    for index, step in enumerate(steps):
        png = (
            image
            if index == 1 and image is not None
            else _flat_png(width=spec.width if spec else 64)
        )
        frames.append(
            BrowserVisualFrame(
                task.case_id,
                index,
                step.page,
                fingerprint(outcome.to_dict()),
                fingerprint(step.to_dict()),
                sha256(png).hexdigest(),
                targets,
                png,
            )
        )
    return BrowserVisualEvidence(
        dataset,
        plan,
        run,
        spec or BrowserVisualSpec(64, 64),
        runtime or _VisualRuntime("test", "test", "test", "test", "test"),
        tuple(frames),
    )


def _mutate_archive(path, destination, mutation):
    with ZipFile(path) as archive:
        records = {name: archive.read(name) for name in archive.namelist()}
    mutation(records)
    with ZipFile(destination, "w") as archive:
        for name, data in sorted(records.items()):
            archive.writestr(name, data)


def _change_json(records, path, update):
    document = json.loads(records[path])
    update(document)
    records[path] = json.dumps(document).encode("ascii")


class BrowserVisualUnitTests(unittest.TestCase):
    def test_decoder_recovers_all_filters_and_alpha(self):
        samples = bytes((10, 20, 30, 40, 50, 60))
        scanlines = (
            b"\x00"
            + samples
            + b"\x01\x0a\x14\x1e\x1e\x1e\x1e"
            + b"\x02\x00\x00\x00\x00\x00\x00"
            + b"\x03\x05\x0a\x0f\x0f\x0f\x0f"
            + b"\x04\x00\x00\x00\x00\x00\x00"
        )
        decoded = decode_viewport_png(_png(2, 5, scanlines))
        self.assertEqual((decoded.width, decoded.height), (2, 5))
        self.assertEqual(decoded.rgba, b"\x0a\x14\x1e\xff\x28\x32\x3c\xff" * 5)
        self.assertEqual(decode_viewport_png(_png(1, 1, b"\0\1\2\3\4", color=6)).rgba, b"\1\2\3\4")

    def test_decoder_rejects_unbounded_corrupt_and_overlong_png(self):
        valid = _flat_png()
        corrupt = valid[:-8] + bytes((valid[-8] ^ 1,)) + valid[-7:]
        for image in (corrupt, valid + b"extra", _png(5000, 1, b""), _png(1, 1, b"\0" * 500)):
            with self.subTest(image_size=len(image)), self.assertRaises(ValueError):
                decode_viewport_png(image)

    def test_decoder_verifies_png_chunk_structure_and_compression(self):
        header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
        ihdr = _chunk(b"IHDR", header)
        pixels = zlib.compress(b"\0\1\2\3")
        image = _chunk(b"IDAT", pixels)
        end = _chunk(b"IEND", b"")
        text = _chunk(b"tEXt", b"Note\x00geometry")
        split = _chunk(b"IDAT", pixels[:3]) + _chunk(b"IDAT", pixels[3:])
        self.assertEqual(
            decode_viewport_png(_PNG_SIGNATURE + ihdr + text + split + text + end).rgba,
            b"\1\2\3\xff",
        )
        failures = (
            (b"not a PNG", "bounded PNG"),
            (_PNG_SIGNATURE + _chunk(b"bad!", b""), "invalid chunk type"),
            (_PNG_SIGNATURE + struct.pack(">I4sI", 100, b"IHDR", 0), "truncated"),
            (_PNG_SIGNATURE + image + end, "begin with one image header"),
            (_PNG_SIGNATURE + _chunk(b"IHDR", header[:-1] + b"\1") + image + end, "noninterlaced"),
            (_PNG_SIGNATURE + ihdr + image + text + image + end, "must be consecutive"),
            (_PNG_SIGNATURE + ihdr + image + _chunk(b"acTL", b""), "animated chunk"),
            (_PNG_SIGNATURE + ihdr + image, "no terminal chunk"),
            (_PNG_SIGNATURE + ihdr + _chunk(b"IDAT", b"invalid") + end, "valid zlib stream"),
            (_PNG_SIGNATURE + ihdr + _chunk(b"IDAT", pixels[:-1]) + end, "decoded scanlines"),
            (_PNG_SIGNATURE + ihdr + _chunk(b"IDAT", pixels + b"extra") + end, "decoded scanlines"),
            (_png(1, 1, b"\5\1\2\3"), "decoded scanlines"),
        )
        for malformed, message in failures:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                decode_viewport_png(malformed)

    def test_strict_spec(self):
        spec = BrowserVisualSpec.load(_EXAMPLE / "spec.json")
        self.assertEqual(
            [row["test_id"] for row in spec.to_dict()["targets"]],
            sorted(row["test_id"] for row in spec.to_dict()["targets"]),
        )
        for update in (
            {"schema_version": True},
            {"viewport": {"width": True, "height": 64}},
            {"viewport": {"width": 1920, "height": 1920}},
            {"targets": [{"test_id": f"target-{i}"} for i in range(33)]},
            {"targets": [{"test_id": "entry", "role": "invented"}]},
            {"targets": [{"test_id": "entry"}, {"test_id": "entry"}]},
            {"targets": [{"test_id": "#selector"}]},
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                BrowserVisualSpec.from_dict({**spec.to_dict(), **update})

    def test_archive_is_deterministic_and_rechecks_payload_and_frame_bindings(self):
        evidence = _synthetic()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original, rebuilt, changed = (root / name for name in ("a.zip", "b.zip", "c.zip"))
            evidence.save(original)
            restored = BrowserVisualEvidence.load(original)
            restored.save(rebuilt)
            self.assertEqual(restored, evidence)
            self.assertEqual(original.read_bytes(), rebuilt.read_bytes())
            self.assertEqual(restored.png("put-toggle", 2), _flat_png())
            with self.assertRaisesRegex(ValueError, "No visual frame"):
                restored.png("put-toggle", True)

            def change_image(records):
                name = next(name for name in records if name.startswith("images/"))
                records[name] = _flat_png(b"\x10\x20\x30")

            def change_binding(records):
                manifest = json.loads(records["visual.json"])
                manifest.pop("evidence_id")
                frame = manifest["frames"][0]
                frame.pop("frame_id")
                frame["step_id"] = "0" * 64
                frame["frame_id"] = fingerprint(frame)
                manifest["evidence_id"] = fingerprint(manifest)
                records["visual.json"] = json.dumps(manifest).encode("ascii")

            for mutation, message in (
                (change_image, "image checksum"),
                (change_binding, "verified episode step"),
                (lambda records: records.update({"../outside": b"extra"}), "record inventory"),
            ):
                with self.subTest(message=message):
                    _mutate_archive(original, changed, mutation)
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserVisualEvidence.load(changed)

    def test_archive_rejects_invalid_inventory_runtime_and_evidence_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original, changed = root / "original.zip", root / "changed.zip"
            _synthetic().save(original)
            cases = (
                ("format", "visual-format-unknown", "Unsupported browser visual"),
                ("frames", None, "exactly one frame"),
                ("evidence_id", "0" * 64, "identity differs from its verified contents"),
                ("run_id", "0" * 64, "identity differs from its verified contents"),
            )
            for key, value, message in cases:
                with self.subTest(key=key):
                    _mutate_archive(
                        original,
                        changed,
                        lambda records: _change_json(
                            records, "visual.json", lambda manifest: manifest.update({key: value})
                        ),
                    )
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserVisualEvidence.load(changed)

            cases = (
                (
                    "visual.json",
                    lambda doc: doc["runtime"].update(chromium="other"),
                    "does not match the verified",
                ),
                (
                    "visual.json",
                    lambda doc: doc["runtime"].update(machine="x" * 129),
                    "length limit",
                ),
                (
                    "visual.json",
                    lambda doc: doc["frames"][0].update(frame_id="0" * 64),
                    "frame identity",
                ),
                (
                    "visual.json",
                    lambda doc: doc["frames"][0].update(targets={}),
                    "target inventory",
                ),
                ("plan.json", lambda doc: doc.update(fixtures=[]), "invalid fixture inventory"),
            )
            for filename, update, message in cases:
                with self.subTest(message=message):
                    _mutate_archive(
                        original,
                        changed,
                        lambda records: _change_json(records, filename, update),
                    )
                    with self.assertRaisesRegex(ValueError, message):
                        BrowserVisualEvidence.load(changed)

    def test_archive_rejects_corrupt_container_and_bounded_payloads(self):
        evidence = _synthetic()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original, changed = root / "original.zip", root / "changed.zip"
            evidence.save(original)
            with ZipFile(original) as archive, ZipFile(changed, "w", ZIP_DEFLATED) as compressed:
                for name in archive.namelist():
                    compressed.writestr(name, archive.read(name))
            with self.assertRaisesRegex(ValueError, "uncompressed records"):
                BrowserVisualEvidence.load(changed)
            with self.assertRaisesRegex(ValueError, "central directory"):
                changed.write_bytes(original.read_bytes() + b"extra")
                BrowserVisualEvidence.load(changed)
            with self.assertRaisesRegex(ValueError, "total byte budget"):
                changed.write_bytes(b"too short")
                BrowserVisualEvidence.load(changed)
            with self.assertRaisesRegex(ValueError, "Invalid browser visual archive"):
                data = original.read_bytes()
                offset = struct.unpack_from("<I", data, len(data) - 6)[0]
                changed.write_bytes(data[:offset] + b"BAD!" + data[offset + 4 :])
                BrowserVisualEvidence.load(changed)
            with self.assertRaisesRegex(ValueError, "entry count differs from its footer"):
                data = bytearray(original.read_bytes())
                count = struct.unpack_from("<H", data, len(data) - 12)[0]
                struct.pack_into("<HH", data, len(data) - 14, count + 1, count + 1)
                changed.write_bytes(data)
                BrowserVisualEvidence.load(changed)

            cases = (
                (lambda records: records.pop("run.json"), "is missing or exceeds"),
                (lambda records: records.update({"dataset.json": b"\xff"}), "is not valid JSON"),
            )
            for mutation, message in cases:
                _mutate_archive(original, changed, mutation)
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    BrowserVisualEvidence.load(changed)
            with patch("webagentbench.browser_visual._MAX_IMAGES_BYTES", 8):
                with self.assertRaisesRegex(ValueError, "Visual archive PNGs exceed"):
                    BrowserVisualEvidence.load(original)
                with self.assertRaisesRegex(ValueError, "Browser visual PNGs exceed"):
                    evidence.save(root / "over-budget.zip")
            with patch("webagentbench.browser_visual._MAX_TOTAL_BYTES", 8):
                with self.assertRaisesRegex(ValueError, "exceeds its byte limit"):
                    evidence.save(root / "over-budget.zip")
            dataset_bytes = len(json.dumps(evidence.dataset.to_dict()))
            with patch("webagentbench.browser_visual._MAX_TOTAL_BYTES", dataset_bytes):
                with self.assertRaisesRegex(ValueError, "fixtures exceed their byte budget"):
                    BrowserVisualEvidence.load(original)
            self.assertFalse((root / "over-budget.zip").exists())

    def test_rejects_legacy_plans_and_frame_budget_before_browser_start(self):
        root = _EXAMPLE.parent
        dataset = BenchmarkDataset.load(root / "dataset.json")
        plan = BrowserPlan.load(root / "plan.json")
        spec = BrowserVisualSpec(64, 64)
        with self.assertRaisesRegex(ValueError, "requires an episode plan"):
            capture_browser_visual(dataset, plan, spec)
        valid = _synthetic()
        with patch("webagentbench.browser_visual._MAX_FRAMES", 2):
            with self.assertRaisesRegex(ValueError, "at most 2 planned frames"):
                capture_browser_visual(valid.dataset, valid.plan, spec)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "extra-frames.zip"
            oversized = replace(valid, frames=valid.frames[:1] * 257)
            with self.assertRaisesRegex(ValueError, "exceeds its frame budget"):
                oversized.save(output)
            self.assertFalse(output.exists())

    def test_archive_validates_target_identity_and_clipping_without_browser(self):
        spec = BrowserVisualSpec.from_dict(
            {
                "schema_version": 1,
                "viewport": {"width": 64, "height": 64},
                "targets": [{"test_id": "clipped", "role": "textbox"}],
            }
        )
        observed = VisualTargetGeometry(
            "clipped",
            "textbox",
            "visible",
            (-6.0, 60.0, 10.0, 8.0),
            (0.0, 60.0, 4.0, 4.0),
        )
        valid = _synthetic(spec=spec, targets=(observed,))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence.zip"
            valid.save(output)
            self.assertEqual(BrowserVisualEvidence.load(output).frames[0].targets, (observed,))
            for invalid, message in (
                (replace(observed, test_id="other"), "does not match its request"),
                (replace(observed, bounds=(True, 60.0, 10.0, 8.0)), "bounded finite numbers"),
                (replace(observed, bounds=(-6.0, 60.0, 0.0, 8.0)), "positive area"),
                (replace(observed, status="outside_viewport"), "conflicts with its viewport"),
                (
                    replace(observed, visible_bounds=(0.0, 60.0, 5.0, 4.0)),
                    "does not match its viewport",
                ),
            ):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    _synthetic(spec=spec, targets=(invalid,)).save(output)
            self.assertEqual(BrowserVisualEvidence.load(output), valid)

    def test_comparison_defines_png_pixels_alignment_and_incompatible_geometry(self):
        baseline = _synthetic()
        recompressed = compare_browser_visual(baseline, _synthetic(_flat_png(level=0)))
        middle = recompressed["frames"][1]
        self.assertFalse(middle["same_png"])
        self.assertEqual((middle["pixel_status"], middle["different_pixels"]), ("same_pixels", 0))
        changed = compare_browser_visual(baseline, _synthetic(_flat_png(b"\x10\x20\x30")))
        self.assertEqual([row["different_pixels"] for row in changed["frames"]], [0, 4096, 0])
        runtime = replace(baseline.runtime, system_release="other")
        variants = (
            (_synthetic(runtime=runtime), "runtime_mismatch"),
            (_synthetic(spec=BrowserVisualSpec(65, 64)), "viewport_mismatch"),
        )
        for other, reason in variants:
            report = compare_browser_visual(baseline, other)
            self.assertTrue(all(row["pixel_status"] == reason for row in report["frames"]))
            self.assertTrue(all(row["different_pixels"] is None for row in report["frames"]))
        missing = compare_browser_visual(baseline, _synthetic(missing=True))
        self.assertEqual([row["step"] for row in missing["baseline_only"]], [0, 1, 2])
        self.assertEqual((missing["candidate_only"], missing["frames"]), ([], []))

    def test_comparison_keeps_different_pages_and_dataset_slots_distinct(self):
        baseline = _synthetic()
        dataset, plan = _fixture()
        page = "alternate.html"
        alternate = replace(
            plan,
            fixtures=tuple(
                sorted(
                    (
                        replace(asset, path=page) if asset.path == "fixture.html" else asset
                        for asset in plan.fixtures
                    ),
                    key=lambda asset: asset.path,
                )
            ),
            tasks=(replace(plan.tasks[0], page=page),),
        )
        result = compare_browser_visual(baseline, _synthetic(inputs=(dataset, alternate)))
        self.assertTrue(result["same_dataset"])
        self.assertTrue(all(row["pixel_status"] == "page_mismatch" for row in result["frames"]))
        other_dataset = replace(dataset, name="Other local validation cases")
        other = _synthetic(inputs=(other_dataset, replace(plan, dataset_id=other_dataset.id)))
        result = compare_browser_visual(baseline, other)
        self.assertFalse(result["same_dataset"])
        self.assertEqual(result["frames"], [])
        self.assertEqual(result["baseline_only"], result["candidate_only"])
        self.assertEqual([row["step"] for row in result["baseline_only"]], [0, 1, 2])

    def test_invalid_geometry_or_missing_frame_fails_before_comparison(self):
        valid = _synthetic()
        with self.assertRaisesRegex(ValueError, "exactly one frame"):
            compare_browser_visual(valid, replace(valid, frames=valid.frames[1:]))
        image = _flat_png(width=65)
        with self.assertRaisesRegex(ValueError, "dimensions"):
            compare_browser_visual(valid, _synthetic(image))


@unittest.skipUnless(os.environ.get("WEBAGENTBENCH_TEST_BROWSER") == "1", "Chromium fixture test")
class BrowserVisualChromiumTests(unittest.TestCase):
    def test_real_put_toggle_preserves_trace_and_archived_replay(self):
        dataset, plan = _fixture()
        spec = BrowserVisualSpec.load(_EXAMPLE / "spec.json")
        evidence = capture_browser_visual(dataset, plan, spec)
        self.assertEqual(evidence.run.to_dict(), run_browser_benchmark(dataset, plan).to_dict())
        self.assertEqual([frame.step for frame in evidence.frames], [0, 1, 2])
        expected_pixels = ((16, 32, 48, 255), (49, 65, 89, 255), (80, 144, 96, 255))
        for frame, expected in zip(evidence.frames, expected_pixels, strict=True):
            self.assertEqual(evidence.png("put-toggle", frame.step), frame.png)
            pixels = decode_viewport_png(frame.png)
            self.assertEqual((pixels.width, pixels.height), (320, 240))
            pixel = (140 * pixels.width + 120) * 4
            self.assertEqual(tuple(pixels.rgba[pixel : pixel + 4]), expected)
            targets = {target.test_id: target for target in frame.targets}
            self.assertEqual(targets["entry"].bounds, (24.0, 24.0, 120.0, 28.0))
            self.assertEqual(targets["toggle"].bounds, (40.0, 80.0, 16.0, 16.0))
            self.assertEqual(targets["clip"].visible_bounds, (0.0, 181.0, 11.0, 20.0))
            for name, status in (
                ("outside", "outside_viewport"),
                ("hidden", "hidden"),
                ("missing", "missing"),
                ("duplicate", "ambiguous"),
                ("wrong-role", "role_mismatch"),
            ):
                self.assertEqual(targets[name].status, status)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "visual.zip"
            evidence.save(archive)
            owned_color = _write_variant(root / "alternate", "#509060", "#905060")
            candidate = capture_browser_visual(dataset, owned_color, spec)
            different = compare_browser_visual(evidence, candidate)
            self.assertFalse(different["same_plan"])
            self.assertEqual([row["different_pixels"] for row in different["frames"]], [0, 0, 5120])
            self.assertTrue(
                all(row["same_outcome"] and row["same_geometry"] for row in different["frames"])
            )
            replayed = replay_browser_visual(BrowserVisualEvidence.load(archive))
            self.assertTrue(replayed["equal"], replayed)
            self.assertEqual([row["different_pixels"] for row in replayed["frames"]], [0, 0, 0])


if __name__ == "__main__":
    unittest.main()
