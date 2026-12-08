import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import treatment_metrics as tm  # noqa: E402

try:
    import numpy  # noqa: F401
    from PIL import Image  # noqa: F401
    HAVE_IMAGING = True
except ImportError:
    HAVE_IMAGING = False


def png_bytes(width, height, gray):
    """A valid 8-bit grayscale PNG, written with the standard library only."""
    rows = b"".join(b"\x00" + bytes(gray(x, y) for x in range(width)) for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def brief(protected, beats=None, title="THRESHOLD"):
    return {"frame_range": {"start_frame": 0, "end_frame_exclusive": 24}, "beats": beats or {"downbeat": 12},
            "protected": protected, "title_text": title}


class PureFunctionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows OCR launcher")
    def test_partial_ocr_output_is_not_a_legibility_measurement(self):
        def incomplete_output(argv, **_options):
            first = Path(argv[argv.index("-ListFile") + 1]).read_text(encoding="utf-8").splitlines()[0]
            output = Path(argv[argv.index("-OutFile") + 1])
            output.write_text(json.dumps({"path": first, "text": ""}), encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "en-US", "")

        with patch.object(tm.subprocess, "run", side_effect=incomplete_output), \
                patch.object(tm.shutil, "which", return_value="powershell.exe"):
            records, info = tm.ocr_frames(["first.png", "second.png"])
        self.assertIsNone(records)
        self.assertFalse(info["available"])
        self.assertIn("1 of 2", info["reason"])

    def test_similarity_ignores_case_spacing_and_punctuation(self):
        self.assertEqual(tm.similarity("threshold", "THRESHOLD"), 1.0)
        self.assertEqual(tm.similarity("T HRESHOL D", "THRESHOLD"), 1.0)
        self.assertAlmostEqual(tm.similarity("HRESHOL", "THRESHOLD"), 7 / 9)
        self.assertEqual(tm.similarity("", "THRESHOLD"), 0.0)
        self.assertEqual(tm.similarity(None, "THRESHOLD"), 0.0)

    def test_first_run_needs_consecutive_frames(self):
        self.assertIsNone(tm.first_run([False, True, False, True, False]))
        self.assertEqual(tm.first_run([False, True, True, True]), 1)

    def test_held_from_tolerates_single_dropouts_only(self):
        # The held stretch may contain single dropouts but must start on two consecutive reads.
        self.assertEqual(tm.held_from([False, False, True, False, True, True]), 4)
        self.assertEqual(tm.held_from([False, True, True, False, True, True]), 1)
        self.assertIsNone(tm.held_from([False, True, False, True, False, True]))
        self.assertEqual(tm.held_from([True, False, False, True, True]), 3)
        self.assertIsNone(tm.held_from([True, True, False]))
        self.assertEqual(tm.held_from([True, True], dropout=0), 0)

    def test_resample_is_fixed_length_and_handles_none(self):
        values = tm.resample([None, 2, 4, 6], points=2)
        self.assertEqual(values, [1.0, 5.0])
        self.assertEqual(len(tm.resample([], points=5)), 5)

    def test_title_box_scales_ocr_words_into_analysis_space(self):
        record = {"words": [{"text": "THRESHOLD", "x": 640, "y": 360, "w": 320, "h": 90},
                            {"text": "noise", "x": 0, "y": 0, "w": 10, "h": 10}]}
        x0, y0, x1, y1 = tm.title_box(record, (1280, 720), "THRESHOLD")
        self.assertLess(x0, 160)
        self.assertGreater(x1, 240)
        self.assertLess(y0, 90)
        self.assertGreater(y1, 112)
        self.assertIsNone(tm.title_box({"words": []}, (1280, 720), "THRESHOLD"))

    def test_protected_checks(self):
        beats = {"start": 0, "end": 23, "downbeat": 12}
        events = {"first_readable": 11, "readable": 13, "lock": 14, "hits": {"downbeat": 14}, "peak": 14, "ocr": True}
        rows = {c["id"]: tm.evaluate(c, events, 0, 24, beats) for c in (
            {"id": "a", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 0},
            {"id": "b", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 2},
            {"id": "c", "kind": "legible_by", "beat": "downbeat", "tolerance_frames": 0},
            {"id": "d", "kind": "legible_hold", "min_frames": 11},
            {"id": "e", "kind": "legible_hold", "min_frames": 12},
            {"id": "f", "kind": "peak_motion_near", "beat": "downbeat", "tolerance_frames": 1},
            {"id": "g", "kind": "note", "text": "Keep the wordmark."})}
        self.assertEqual({k: v["status"] for k, v in rows.items()},
                         {"a": "fail", "b": "pass", "c": "fail", "d": "pass", "e": "fail", "f": "fail",
                          "g": "unmeasured"})
        self.assertEqual(rows["f"]["observed"], "frame 14 (+2)")

    def test_legibility_checks_are_unmeasured_without_ocr(self):
        events = {"first_readable": None, "readable": None, "lock": 3, "hits": {}, "ocr": False}
        row = tm.evaluate({"id": "a", "kind": "legible_by", "beat": "downbeat"}, events, 0, 24,
                          {"start": 0, "end": 23, "downbeat": 12})
        self.assertEqual(row["status"], "unmeasured")


@unittest.skipUnless(HAVE_IMAGING, "NumPy and Pillow are needed for the fast measurement path")
class MeasureTakeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.run_dir = Path(work.name) / "render"
        frames = self.run_dir / "frames"
        frames.mkdir(parents=True)
        members, blobs = [], []
        for i in range(24):
            # Dark until frame 12, then a bright block appears: one hard change on the beat.
            data = png_bytes(64, 36, lambda x, y, i=i: 200 if i >= 12 and 16 <= x < 48 and 10 <= y < 26 else 20)
            name = f"review_{i:04d}_{i:04d}.png"
            (frames / name).write_bytes(data)
            members.append({"path": f"frames/{name}", "width": 64, "height": 36})
            blobs.append({"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {"schema_version": 1, "status": "succeeded", "launcher_completion": "verified",
                    "project_file": "C:/P/P.uproject", "engine_version": "5.7.4", "editor_pid": 1,
                    "map": "/Game/M.M", "sequence": "/Game/S.S", "preset": "/Game/P.P",
                    "start_frame": 0, "end_frame_exclusive": 24,
                    "display_rate": {"numerator": 24, "denominator": 1}, "frames": members, "frame_blobs": blobs}
        (self.run_dir / "review.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_measures_hit_lock_and_checks_without_ocr(self):
        protected = [{"id": "hit", "kind": "peak_motion_near", "beat": "downbeat", "tolerance_frames": 0},
                     {"id": "restraint", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 2}]
        result = tm.measure_take(self.run_dir, brief(protected), "01-A", ocr=False)
        self.assertEqual(result["schema"], tm.SCHEMA)
        self.assertEqual(result["events"]["hits"], {"downbeat": 12})
        self.assertEqual(result["events"]["peak"], 12)
        self.assertEqual(result["relative"]["downbeat"]["hit"], 0)
        self.assertEqual(result["events"]["lock"], 12)
        self.assertIsNone(result["curves"]["readable"])
        self.assertEqual(len(result["curves"]["motion"]), 24)
        self.assertIsNone(result["curves"]["motion"][0])
        self.assertGreater(result["restraint"]["downbeat"], 0.9)
        statuses = {c["id"]: c["status"] for c in result["protected"]}
        self.assertEqual(statuses, {"hit": "pass", "restraint": "unmeasured"})
        self.assertEqual(len(result["descriptor"]), 4 * tm.DESCRIPTOR_POINTS)

    def test_write_metrics_refuses_to_overwrite(self):
        output = self.run_dir.parent / "metrics.json"
        tm.write_metrics(self.run_dir, brief([]), "01-A", output, ocr=False)
        with self.assertRaises(FileExistsError):
            tm.write_metrics(self.run_dir, brief([]), "01-A", output, ocr=False)

    def test_zero_motion_cannot_produce_a_beat_hit(self):
        protected = [{"id": "hit", "kind": "peak_motion_near", "beat": "downbeat", "tolerance_frames": 20}]
        with patch.object(tm.Planes, "motion", return_value=[None] + [0.0] * 23):
            result = tm.measure_take(self.run_dir, brief(protected), "01-A", ocr=False)
        self.assertIsNone(result["events"]["peak"])
        self.assertEqual(result["events"]["hits"], {})
        self.assertEqual(result["protected"][0]["status"], "unmeasured")

    def test_a_tampered_frame_is_refused(self):
        frame = next((self.run_dir / "frames").glob("*.png"))
        frame.write_bytes(png_bytes(64, 36, lambda x, y: 99))
        with self.assertRaises(ValueError):
            tm.measure_take(self.run_dir, brief([]), "01-A", ocr=False)


if __name__ == "__main__":
    unittest.main()
