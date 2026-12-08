import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from review_clip import file_identity
from review_compare import build_comparison, check_video, parse_regions


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.handoff = self.root / "handoff.json"
        self.output = self.root / "comparison.json"
        self.rate = {"numerator": 24000, "denominator": 1001}
        self.timing = {"start_frame": -1, "end_frame_exclusive": 3, "display_rate": self.rate}
        self.plane = {
            "baseline": bytes([10, 30, 20, 30, 20, 30, 20, 30]),
            "candidate": bytes([10, 30, 10, 30, 20, 30, 20, 30]),
        }
        self.record = {
            "schema": "ue-llm-toolkit.shot-review-handoff.v1",
            "status": "verified",
            "shared": {**self.timing, "width": 2, "height": 1},
            **{role: self.make_take(role, i) for i, role in enumerate(self.plane)},
        }
        write_json(self.handoff, self.record)
        self.probe_report = {
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 2, "height": 1,
                         "pix_fmt": "yuv444p", "time_base": "1/24000", "start_pts": 0, "duration_ts": 4004}],
            "frames": [{"media_type": "video", "pts": i * 1001, "width": 2, "height": 1,
                        "pix_fmt": "yuv444p"} for i in range(4)],
        }

    def make_take(self, role, index):
        folder = self.root / role
        folder.mkdir()
        movie = folder / "review.mp4"
        movie.write_bytes(role.encode())
        receipt = folder / "review-clip.json"
        sequence = f"/Game/{role}.{role}"
        output = {"path": movie.name, **file_identity(movie)}
        write_json(receipt, {
            "schema": "ue-llm-toolkit.review-clip.v1", **self.timing,
            "editable_source": {"sequence": sequence},
            "output": output,
            "verification": {"codec": "h264", "pixel_format": "yuv444p", "width": 2, "height": 1,
                             "decoded_frames": 4, "full_decode": True, "all_picture_timestamps_verified": True},
            "frames": [{"source_frame": i - 1, "sha256": str(index + 1) * 64, "size_bytes": 80}
                       for i in range(4)],
        })
        return {"sequence": sequence, "clip": {**output, "path": f"{role}/{movie.name}"},
                "clip_receipt": {"path": f"{role}/{receipt.name}", **file_identity(receipt)}}

    def tool_output(self, executable, args):
        if args == ["-version"]:
            return f"{executable} test version\n"
        self.assertEqual(executable, "ffprobe")
        self.assertTrue(Path(args[-1]).read_bytes() in (b"baseline", b"candidate"))
        return json.dumps(self.probe_report)

    def build(self, roi=()):
        with patch("review_compare.media_tools", return_value=("ffmpeg", "ffprobe")), patch(
            "review_compare.run_tool", side_effect=self.tool_output,
        ), patch("review_compare.decoded_luma", side_effect=lambda _, p: nullcontext(io.BytesIO(self.plane[p.stem]))):
            return json.loads(build_comparison(self.handoff, self.output, roi=roi).read_text(encoding="utf-8"))

    def test_exact_frames_and_roi_timing(self):
        data = self.build(["left,0,0,1,1", "right,1,0,1,1"])
        self.assertEqual(data["display_rate"], self.rate)
        self.assertEqual(data["handoff"]["sha256"], file_identity(self.handoff)["sha256"])
        self.assertEqual(data["baseline"]["clip"]["sha256"], self.record["baseline"]["clip"]["sha256"])
        decoded = data["measured_frames"][0]
        self.assertEqual((decoded["source_frame"], decoded["output_index"]), (-1, 0))
        self.assertEqual(decoded["baseline"]["decoded_luma_sha256"], hashlib.sha256(bytes([10, 30])).hexdigest())
        self.assertEqual(decoded["baseline"]["encoded_from_png_sha256"], "1" * 64)
        left = data["regions"]["left"]
        self.assertEqual(left["baseline_peak_change"],
                         {"source_frame": 0, "output_index": 1, "mean_absolute_luma_difference": 10.0})
        self.assertEqual(left["candidate_peak_change"]["source_frame"], 1)
        self.assertEqual(left["peak_cross_take_difference"]["source_frame"], 0)
        self.assertEqual([row["baseline_change"] for row in left["frames"]], [None, 10, 0, 0])
        self.assertEqual([row["candidate_change"] for row in left["frames"]], [None, 0, 10, 0])
        self.assertEqual([row["cross_take_difference"] for row in left["frames"]], [0, 10, 0, 0])
        right = data["regions"]["right"]
        self.assertEqual(right["baseline_peak_change"]["output_index"], 1)
        self.assertEqual(right["peak_cross_take_difference"]["output_index"], 0)
        self.assertEqual(right["peak_cross_take_difference"]["mean_absolute_luma_difference"], 0)

    def test_default_full_frame_and_fresh_destination(self):
        data = self.build()
        self.assertEqual(list(data["regions"]), ["full_frame"])
        self.assertEqual(data["regions"]["full_frame"]["baseline_peak_change"]["mean_absolute_luma_difference"], 5)
        with self.assertRaises(FileExistsError):
            self.build()

    def test_invalid_or_duplicate_regions(self):
        for roi in (["too_wide,0,0,3,1"], ["negative,-1,0,1,1"], ["empty,0,0,0,1"],
                    ["marked,0,0,1,1", "marked,1,0,1,1"], ["fraction,0.5,0,1,1"]):
            with self.subTest(roi=roi), self.assertRaises(ValueError):
                parse_regions(roi, 2, 1)

    def test_stale_mp4_and_clip_receipt_refuse_output(self):
        movie = self.root / "candidate/review.mp4"
        movie.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "candidate review MP4"):
            self.build()
        self.assertFalse(self.output.exists())
        movie.write_bytes(b"candidate")
        receipt = self.root / "candidate/review-clip.json"
        receipt.write_bytes(receipt.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "candidate clip receipt"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_timestamp_and_midclip_geometry_mismatch(self):
        for key, invalid in (("pts", 0), ("width", 1), ("pix_fmt", "gray")):
            with self.subTest(key=key):
                frame = self.probe_report["frames"][1]
                original, frame[key] = frame[key], invalid
                with patch("review_compare.run_tool", return_value=json.dumps(self.probe_report)):
                    with self.assertRaisesRegex(ValueError, "decoded index 1"):
                        check_video("ffprobe", self.root / "baseline/review.mp4", Fraction(24000, 1001), 4, 2, 1, {})
                frame[key] = original

    def test_failed_handoff_and_short_decode_refuse_output(self):
        self.plane["candidate"] = self.plane["candidate"][:-1]
        with self.assertRaisesRegex(ValueError, "Incomplete decoded luma at output index 3"):
            self.build()
        self.assertFalse(self.output.exists())
        self.record["status"] = "pending"
        write_json(self.handoff, self.record)
        with self.assertRaisesRegex(ValueError, "verified Unreal shot review handoff"):
            self.build()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
