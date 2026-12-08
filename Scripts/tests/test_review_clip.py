import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zlib
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from review_clip import build_clip, display_rate, file_identity, media_tools, render_inputs, verify_movie


def solid_png(width, height, rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    scanlines = (b"\x00" + bytes(rgb) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


class ClipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.frames = self.root / "render" / "frames"
        self.frames.mkdir(parents=True)
        self.manifest = self.frames.parent / "review.json"
        members = []
        self.colors = [(220, 10, 10), (10, 220, 10), (10, 10, 220)]
        for i in range(8):
            prefix = "review_FinalImage." if i % 2 else "review_"
            name = f"{prefix}{i-2:04d}_{i:04d}.png"
            (self.frames / name).write_bytes(solid_png(16, 16, self.colors[i % 3]))
            members.append({"path": f"frames/{name}", "width": 16, "height": 16})
        self.data = {"schema_version": 1, "engine_version": "5.7.4", "editor_pid": 123,
                     "status": "succeeded", "project_file": "retired/Example.uproject",
                     "map": "/Game/Hero.Hero", "sequence": "/Game/Move.Move", "preset": "/Game/Low.Low",
                     "start_frame": -2, "end_frame_exclusive": 6, "frames": members,
                     "display_rate": {"numerator": 30000, "denominator": 1001}}
        self.write_source()

    def write_source(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def test_rate_must_be_known_and_equivalent_to_native(self):
        self.assertEqual(display_rate({}, "24000/1001"), (Fraction(24000, 1001), "caller"))
        self.assertEqual(display_rate(self.data, "60000/2002")[0], Fraction(30000, 1001))
        for data, supplied in [({}, None), ({}, "0/24"), ({}, "29.97"), (self.data, "30"),
                               ({"display_rate": {"numerator": True, "denominator": 1}}, "24")]:
            with self.subTest(data=data, supplied=supplied), self.assertRaises(ValueError):
                display_rate(data, supplied)

    def test_rechecks_reported_frames_and_rejects_an_extra_png(self):
        image = self.data["frames"][0]
        image["width"] = 99
        self.write_source()
        with self.assertRaisesRegex(ValueError, "dimensions"):
            render_inputs(self.manifest, None)
        image["width"] = 16
        self.write_source()
        (self.frames / "other.png").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "Unlisted PNG"):
            render_inputs(self.manifest, None)

    def test_refuses_renderer_receipt_until_the_launcher_finishes(self):
        self.data["launcher_completion"] = "pending"
        self.write_source()
        with self.assertRaisesRegex(ValueError, "verified clean completion"):
            render_inputs(self.manifest, None)
        self.data["launcher_completion"] = "verified"
        self.write_source()
        data, _, _, _ = render_inputs(self.manifest, None)
        self.assertEqual(data["launcher_completion"], "verified")

    def test_present_but_incomplete_native_byte_inventory_is_rejected(self):
        blobs = [file_identity(self.manifest.parent / m["path"]) for m in self.data["frames"]]
        for invalid in (None, blobs[:-1], [{**blob, "size_bytes": True} for blob in blobs]):
            with self.subTest(invalid=invalid):
                self.data["frame_blobs"] = invalid
                self.write_source()
                with self.assertRaisesRegex(ValueError, "frame_blobs"):
                    render_inputs(self.manifest, None)

    def test_rejects_missing_audio_or_origin_and_existing_destination_before_tools(self):
        dest = self.root / "out"
        with patch("review_clip.run_tool") as tool:
            with self.assertRaisesRegex(ValueError, "together"):
                build_clip(self.manifest, dest, audio_origin_frame=0)
            with self.assertRaises(FileNotFoundError):
                build_clip(self.manifest, dest, audio_file=self.root / "absent.wav", audio_origin_frame=0)
            self.assertFalse(dest.exists())
            dest.mkdir()
            with self.assertRaises(FileExistsError):
                build_clip(self.manifest, dest)
            tool.assert_not_called()

    def media_tools(self):
        try:
            ffmpeg, ffprobe = media_tools(os.environ.get("UE_REVIEW_FFMPEG"),
                                         os.environ.get("UE_REVIEW_FFPROBE", "ffprobe"))
        except FileNotFoundError as error:
            self.skipTest(str(error))
        encoders = subprocess.check_output([ffmpeg, "-hide_banner", "-encoders"])
        if b"libx264 " not in encoders or b" aac " not in encoders:
            self.skipTest("A full FFmpeg build with libx264 and AAC is required")
        return ffmpeg, ffprobe

    def test_bad_png_data_with_valid_header_never_publishes_a_movie_or_receipt(self):
        ffmpeg, ffprobe = self.media_tools()
        path = self.manifest.parent / self.data["frames"][2]["path"]
        contents = bytearray(path.read_bytes())
        data_offset = contents.index(b"IDAT") + 4
        contents[data_offset] = 0
        path.write_bytes(contents)
        dest = self.root / "damaged"
        with self.assertRaises(RuntimeError):
            build_clip(self.manifest, dest, ffmpeg=ffmpeg, ffprobe=ffprobe)
        self.assertFalse((dest / "review.mp4").exists())
        self.assertFalse((dest / "review-clip.json").exists())

    def test_silent_movie_frames_are_in_source_order_at_exact_fractional_rate(self):
        ffmpeg, ffprobe = self.media_tools()
        receipt = json.loads(build_clip(self.manifest, self.root / "silent", ffmpeg=ffmpeg,
                                        ffprobe=ffprobe).read_text())
        self.assertIsNone(receipt["reference_audio"])
        self.assertEqual(receipt["render_frame_binding"], "legacy_geometry")
        self.assertEqual(receipt["verification"]["decoded_frames"], 8)
        self.assertTrue(receipt["verification"]["all_picture_timestamps_verified"])
        for i, frame in enumerate(receipt["frames"]):
            self.assertEqual(frame["source_frame"], i - 2)
            self.assertEqual(frame["sha256"], hashlib.sha256((self.frames.parent / frame["path"]).read_bytes()).hexdigest())
        clip = self.root / "silent" / receipt["output"]["path"]
        rgb = subprocess.check_output([ffmpeg, "-v", "error", "-i", str(clip), "-map", "0:v:0",
                                       "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
        for i in range(8):
            pixel = rgb[i * 16 * 16 * 3:][:3]
            for channel, expected in zip(pixel, self.colors[i % 3]):
                self.assertLess(abs(channel - expected), 8)

    def test_native_frame_bytes_are_bound_and_stale_pixels_are_rejected(self):
        ffmpeg, ffprobe = self.media_tools()
        self.data["frame_blobs"] = [file_identity(self.manifest.parent / m["path"])
                                    for m in self.data["frames"]]
        self.write_source()
        receipt = json.loads(build_clip(self.manifest, self.root / "bound", ffmpeg=ffmpeg,
                                        ffprobe=ffprobe).read_text())
        self.assertEqual(receipt["render_frame_binding"], "sha256")
        (self.manifest.parent / self.data["frames"][1]["path"]).write_bytes(solid_png(16, 16, (0, 0, 0)))
        with self.assertRaisesRegex(ValueError, "Staged PNG bytes"):
            build_clip(self.manifest, self.root / "stale", ffmpeg=ffmpeg, ffprobe=ffprobe)
        self.assertFalse((self.root / "stale" / "review.mp4").exists())

    def test_longer_fractional_clip_seeks_to_exact_picture_with_aligned_audio(self):
        ffmpeg, ffprobe = self.media_tools()
        rate = Fraction(30000, 1001)
        count = 47
        for i in range(count):
            if i == len(self.data["frames"]):
                self.data["frames"].append({"path": f"frames/review_{i-2:04d}_{i:04d}.png",
                                             "width": 16, "height": 16})
            (self.manifest.parent / self.data["frames"][i]["path"]).write_bytes(
                solid_png(16, 16, (20 + 4 * i, 30, 40)))
        self.data["end_frame_exclusive"] = count - 2
        self.write_source()
        source = self.root / "marker.wav"
        with wave.open(str(source), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", ""))
            wav.writeframes(b"".join(struct.pack("<h", int(14000 * math.sin(i * .1)) if 48000 <= i < 50000 else 0)
                                     for i in range(60000)))
        destination = self.root / "seekable"
        receipt = json.loads(build_clip(self.manifest, destination, audio_file=source, audio_origin_frame=-2,
                                        ffmpeg=ffmpeg, ffprobe=ffprobe).read_text())
        clip = destination / "review.mp4"
        packet_info = json.loads(subprocess.check_output([
            ffprobe, "-v", "error", "-select_streams", "v:0", "-show_packets",
            "-show_entries", "packet=pts,flags", "-of", "json", clip,
        ]))
        keyframes = sorted(int(packet["pts"]) // 1001 for packet in packet_info["packets"] if "K" in packet["flags"])
        self.assertEqual(keyframes[0], 0)
        self.assertGreaterEqual(len(keyframes), 4)
        observed = max(b - a for a, b in zip(keyframes, [*keyframes[1:], count]))
        self.assertLessEqual(observed, 14)
        self.assertEqual(receipt["verification"]["seek"], {"keyframe_count": len(keyframes), "max_gop_frames": 14,
                                                            "observed_max_gop_frames": observed})
        with self.assertRaisesRegex(ValueError, "keyframe interval"):
            verify_movie(ffprobe, ffmpeg, clip, rate, count, 16, 16, receipt["reference_audio"], max_gop_frames=1)

        # Compare an input-side random seek to decoding the same displayed frame in order.
        frame_output = ["-map", "0:v:0", "-frames:v", "1", "-pix_fmt", "rgb24",
                        "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
        sought = subprocess.check_output([ffmpeg, "-v", "error", "-ss", "1.3013", "-i", clip, *frame_output])
        sequential = subprocess.check_output([
            ffmpeg, "-v", "error", "-i", clip, "-vf", r"select=eq(n\,39)", *frame_output,
        ])
        self.assertEqual(len(sought), 16 * 16 * 3)
        self.assertEqual(sought, sequential)
        pcm = subprocess.check_output([ffmpeg, "-v", "error", "-i", clip, "-map", "0:a:0", "-f", "s16le", "-"])
        expected = round(count * 48000 / rate)
        self.assertEqual(receipt["reference_audio"]["output_samples"], expected)
        self.assertGreaterEqual(len(pcm), expected * 2)
        samples = [abs(sample) for (sample,) in struct.iter_unpack("<h", pcm[:expected * 2])]
        self.assertLess(max(samples[47500:47700]), 200)
        self.assertGreater(max(samples[48300:48700]), 10000)
        self.assertLess(max(samples[50300:]), 200)

    def test_geometry_changed_during_staging_cannot_be_silently_resized(self):
        ffmpeg, ffprobe = self.media_tools()
        import shutil
        copy = shutil.copyfile
        changed = self.manifest.parent / self.data["frames"][1]["path"]

        def change_before_copy(source, target):
            if Path(source) == changed:
                changed.write_bytes(solid_png(32, 16, (0, 0, 0)))
            return copy(source, target)

        with patch("review_clip.shutil.copyfile", side_effect=change_before_copy):
            with self.assertRaisesRegex(ValueError, "Staged PNG dimensions"):
                build_clip(self.manifest, self.root / "raced", ffmpeg=ffmpeg, ffprobe=ffprobe)
        self.assertFalse((self.root / "raced" / "review.mp4").exists())

    def test_reference_wave_is_trimmed_or_delayed_to_declared_sequence_origin(self):
        ffmpeg, ffprobe = self.media_tools()
        src = self.root / "reference sound.wav"
        with wave.open(str(src), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", ""))
            wav.writeframes(b"".join(struct.pack("<h", 0 if i < 2300 else int(12000 * math.sin(i * .1)))
                                     for i in range(7000)))
        for delta in (1, -1):
            with self.subTest(delta=delta):
                dest = self.root / str(delta)
                receipt = json.loads(build_clip(self.manifest, dest, audio_file=src,
                                                audio_origin_frame=-2 + delta,
                                                ffmpeg=ffmpeg, ffprobe=ffprobe).read_text())
                audio = receipt["reference_audio"]
                shift = round(Fraction(delta * 48000 * 1001, 30000))
                self.assertEqual(audio["leading_silence_samples"] - audio["trim_start_samples"], shift)
                self.assertEqual(audio["output_samples"], round(Fraction(8 * 48000 * 1001, 30000)))
                pcm = subprocess.check_output([ffmpeg, "-v", "error", "-i", str(dest / "review.mp4"),
                                               "-map", "0:a:0", "-f", "s16le", "-"])
                samples = [abs(s[0]) for s in struct.iter_unpack("<h", pcm)]
                # AAC rings near a transition. Inspect the sustained signal and
                # silence away from each boundary, including the padded tail.
                onset = 2300 + shift
                self.assertLess(max(samples[:onset-300]), 200)
                self.assertGreater(max(samples[onset+300:onset+700]), 9000)
                self.assertLess(max(samples[7000+shift+800:audio["output_samples"]]), 200)
        with self.assertRaisesRegex(ValueError, "does not overlap"):
            build_clip(self.manifest, self.root / "outside", audio_file=src, audio_origin_frame=8,
                       ffmpeg=ffmpeg, ffprobe=ffprobe)
        self.assertFalse((self.root / "outside" / "review-clip.json").exists())


if __name__ == "__main__":
    unittest.main()
