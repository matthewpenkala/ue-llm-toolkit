import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from render_review import ReviewRequest, file_identity, review_source_identity, sequence_display_rate, verify_frames
from run_review import run


def one_pixel_png(rgb=b"\xff\x00\x00"):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" + rgb))
        + chunk(b"IEND", b"")
    )


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name).resolve()
        self.project = self.root / "Example Project.uproject"
        self.project.write_text("{}", encoding="utf-8")
        self.frames = self.root / "frames"
        self.frames.mkdir()

    def write_request(self, **overrides):
        payload = {
            "project_file": str(self.project),
            "map": "/Game/Maps/Harbor.Harbor",
            "sequence": "/Game/Cinematics/Review.Review",
            "preset": "/Game/Cinematics/Preview.Preview",
            "start_frame": -4,
            "end_frame_exclusive": 2,
            "run_dir": str(self.root / "new run"),
            **overrides,
        }
        request = self.root / "request.json"
        request.write_text(json.dumps(payload), encoding="utf-8-sig")
        return request

    def test_loads_project_with_spaces_and_signed_frame_range(self):
        request = ReviewRequest.read(self.write_request())
        self.assertEqual(request.project_file, self.project)
        self.assertEqual(request.start_frame, -4)
        self.assertEqual(request.end_frame_exclusive, 2)
        self.assertFalse(request.run_dir.exists())

    def test_rejects_malformed_requests_before_dispatch(self):
        for overrides, error in (
            ({"unexpected": True}, "exactly"),
            ({"sequence": "Review.uasset"}, "Unreal object path"),
            ({"start_frame": True}, "32-bit integer"),
            ({"start_frame": 2}, "greater"),
            ({"run_dir": "relative"}, "absolute"),
            ({"run_dir": str(self.root / "{sequence_name}")}, "braces"),
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, error):
                ReviewRequest.read(self.write_request(**overrides))

    def test_identity_tracks_primary_packages_and_leaves_unavailable_assets_explicit(self):
        request = ReviewRequest.read(self.write_request(preset="/Plugin/Cinema/Preview.Preview"))
        content = self.root / "Content"
        (content / "Maps").mkdir(parents=True)
        (content / "Cinematics").mkdir()
        (content / "Maps" / "Harbor.umap").write_bytes(b"map")
        sequence = content / "Cinematics" / "Review.uasset"
        sequence.write_bytes(b"sequence")
        before = review_source_identity(request, content)
        self.assertEqual(before["packages"]["map"]["content_relative_file"], "Maps/Harbor.umap")
        self.assertIsNone(before["packages"]["preset"]["sha256"])
        sequence.write_bytes(b"new sequence bytes")
        after = review_source_identity(request, content)
        self.assertNotEqual(before["packages"]["sequence"]["sha256"], after["packages"]["sequence"]["sha256"])
        self.assertEqual(before["packages"]["map"], after["packages"]["map"])
        self.assertEqual(before["project_sha256"], after["project_sha256"])

    def test_display_rate_preserves_rational_rate_or_reports_unavailable(self):
        self.assertIsNone(sequence_display_rate(SimpleNamespace(), object()))
        extensions = SimpleNamespace(
            get_display_rate=lambda _: SimpleNamespace(numerator=24000, denominator=1001),
        )
        unreal = SimpleNamespace(MovieSceneSequenceExtensions=extensions)
        self.assertEqual(sequence_display_rate(unreal, object()), {
            "numerator": 24000, "denominator": 1001,
        })

    def test_only_complete_unique_frames_inside_the_run_count(self):
        frame = self.frames / "review_0001_0000.png"
        frame.write_bytes(one_pixel_png())
        self.assertEqual(verify_frames([frame], self.frames, 1, 2), [
            {"path": "frames/review_0001_0000.png", "width": 1, "height": 1},
        ])
        with self.assertRaisesRegex(ValueError, "source frame 1 twice"):
            verify_frames([frame, frame], self.frames, 1, 3)
        with self.assertRaisesRegex(ValueError, "Expected 2 beauty frames"):
            verify_frames([frame], self.frames, 1, 3)
        outside = self.root / frame.name
        outside.write_bytes(one_pixel_png())
        with self.assertRaisesRegex(ValueError, "outside"):
            verify_frames([outside], self.frames, 1, 2)
        frame.write_bytes(one_pixel_png()[:-4])
        with self.assertRaisesRegex(ValueError, "Incomplete PNG"):
            verify_frames([frame], self.frames, 1, 2)

    def test_frames_must_match_the_source_range_and_zero_based_order(self):
        filenames = ["review_-0001_0000.png", "review_FinalImage.0000_0001.png"]
        frames = [self.frames / filename for filename in filenames]
        for frame in frames:
            frame.write_bytes(one_pixel_png())

        verified = verify_frames(reversed(frames), self.frames, -1, 1)
        self.assertEqual([Path(frame["path"]).name for frame in verified], filenames)
        with self.assertRaisesRegex(ValueError, "requested source frame range"):
            verify_frames(frames, self.frames, 0, 2)
        wrong_ordinal = self.frames / "review_0000_0000.png"
        frames[1].rename(wrong_ordinal)
        with self.assertRaisesRegex(ValueError, "requested source frame range"):
            verify_frames([frames[0], wrong_ordinal], self.frames, -1, 1)

    def test_launcher_rejects_existing_run_before_opening_editor(self):
        request_file = self.write_request()
        ReviewRequest.read(request_file).run_dir.mkdir()
        with patch("run_review.subprocess.Popen") as popen:
            with self.assertRaisesRegex(FileExistsError, "fresh run_dir"):
                run(Path(sys.executable), request_file, 10, local_ddc=True)
            popen.assert_not_called()

    def test_successful_exit_requires_manifest_from_launched_process(self):
        request_file = self.write_request()
        request = ReviewRequest.read(request_file)

        def exited(*, timeout):
            self.assertEqual(timeout, 10)
            request.run_dir.mkdir()
            (request.run_dir / "review.json").write_text(
                json.dumps({"schema_version": 1, "editor_pid": 4321, "status": "succeeded"}),
                encoding="utf-8",
            )
            return 0

        with patch("run_review.subprocess.Popen") as popen:
            popen.return_value.pid = 1234
            popen.return_value.wait.side_effect = exited
            with self.assertRaisesRegex(RuntimeError, "does not match this editor process"):
                run(Path(sys.executable), request_file, 10, local_ddc=False)

    def test_success_manifest_requires_a_frame_inventory(self):
        request_file = self.write_request()
        request = ReviewRequest.read(request_file)

        def write_incomplete_manifest(*, timeout):
            request.run_dir.mkdir()
            manifest = {
                key: getattr(request, key)
                for key in ("map", "sequence", "preset", "start_frame", "end_frame_exclusive")
            }
            manifest.update(
                schema_version=1, editor_pid=1234, project_file=str(self.project),
                status="succeeded", frames=[{}],
            )
            (request.run_dir / "review.json").write_text(json.dumps(manifest), encoding="utf-8")
            return 0

        with patch("run_review.subprocess.Popen") as popen:
            popen.return_value.pid = 1234
            popen.return_value.wait.side_effect = write_incomplete_manifest
            with self.assertRaisesRegex(RuntimeError, "invalid frame inventory"):
                run(Path(sys.executable), request_file, 10, local_ddc=False)

    def test_engine_shutdown_error_does_not_accept_success_manifest(self):
        request_file = self.write_request()
        request = ReviewRequest.read(request_file)

        def write_manifest_and_fail(**_):
            request.run_dir.mkdir()
            manifest = {
                key: getattr(request, key)
                for key in ("map", "sequence", "preset", "start_frame", "end_frame_exclusive")
            }
            manifest.update(
                schema_version=1, editor_pid=1234, project_file=str(self.project), status="succeeded",
            )
            (request.run_dir / "review.json").write_text(json.dumps(manifest), encoding="utf-8")
            return 3

        with patch("run_review.subprocess.Popen") as popen:
            popen.return_value.pid = 1234
            popen.return_value.wait.side_effect = write_manifest_and_fail
            with self.assertRaisesRegex(RuntimeError, "exited 3 after writing a success manifest"):
                run(Path(sys.executable), request_file, 10, local_ddc=True, no_cef=True)
            self.assertIn("-nocef", popen.call_args.args[0])

    def test_clean_exit_verifies_new_frame_bytes_and_rejects_a_same_size_replacement(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                request_file = self.write_request(
                    start_frame=1, end_frame_exclusive=2, run_dir=str(self.root / f"run-{replace}"),
                )
                request = ReviewRequest.read(request_file)
                path = request.run_dir / "frames/review_0001_0000.png"
                receipt = request.run_dir / "review.json"

                def write_pending_receipt(**_):
                    path.parent.mkdir(parents=True)
                    path.write_bytes(one_pixel_png())
                    blob = file_identity(path)
                    payload = {
                        key: getattr(request, key)
                        for key in ("map", "sequence", "preset", "start_frame", "end_frame_exclusive")
                    }
                    payload.update(
                        schema_version=1, editor_pid=1234, project_file=str(self.project),
                        status="succeeded", launcher_completion="pending", frame_blobs=[blob],
                        frames=[{"path": "frames/review_0001_0000.png", "width": 1, "height": 1}],
                    )
                    receipt.write_text(json.dumps(payload), encoding="utf-8")
                    if replace:
                        path.write_bytes(one_pixel_png(b"\x00\x00\xff"))
                        self.assertEqual(path.stat().st_size, blob["size_bytes"])
                    return 0

                with patch("run_review.subprocess.Popen") as popen:
                    popen.return_value.pid = 1234
                    popen.return_value.wait.side_effect = write_pending_receipt
                    if replace:
                        with self.assertRaisesRegex(RuntimeError, "frame bytes"):
                            run(Path(sys.executable), request_file, 10, local_ddc=False)
                    else:
                        self.assertEqual(run(Path(sys.executable), request_file, 10, local_ddc=False), receipt)
                self.assertEqual(
                    json.loads(receipt.read_text(encoding="utf-8"))["launcher_completion"],
                    "pending" if replace else "verified",
                )

    def test_timeout_terminates_and_reaps_the_owned_process(self):
        request_file = self.write_request()
        with patch("run_review.subprocess.Popen") as popen:
            process = popen.return_value
            process.wait.side_effect = [subprocess.TimeoutExpired("editor", 10), 1]
            with self.assertRaises(subprocess.TimeoutExpired):
                run(Path(sys.executable), request_file, 10, local_ddc=False)
            process.kill.assert_called_once_with()
            self.assertEqual(process.wait.call_count, 2)
