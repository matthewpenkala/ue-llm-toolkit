import json
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from render_review import file_identity
from review_otio import build_otio


class ReviewOTIOTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.handoff = self.root / "handoff.json"
        self.revision = self.root / "revision.json"
        self.output = self.root / "cut.otio"
        self.timing = {"start_frame": -12, "end_frame_exclusive": 84,
                       "display_rate": {"numerator": 24000, "denominator": 1001}}
        self.audio = {"sample_rate": 48000, "output_samples": 192192, "origin_frame": -12}
        binding = "B" * 32
        change = {"binding_id": binding, "track_index": 0, "section_index": 0, "channel_index": 0,
                  "key_index": 0, "expected_tick": -2002, "expected_value": 2.0, "new_tick": 15515}
        self.native = {
            "sequence": "/Game/Old.Old", "output_sequence": "/Game/New.New", "operation": "revise",
            "status": "succeeded", "readback": "saved_package_reloaded", "launcher_completion": "verified",
            "changed": change,
            "snapshot": {"display_rate": self.timing["display_rate"],
                         "tick_resolution": {"numerator": 24000, "denominator": 1},
                         "bindings": [{"binding_id": binding, "name": "Key light", "tracks": [{
                             "property_path": "Intensity", "sections": [{"channels": [{
                                 "name": "Intensity", "keys": [{"tick": -2002, "value": 2.0}]}]}],
                         }]}]},
        }
        self.views = {}
        self.receipts = {}
        self.movies = {}
        for role, sequence in (("baseline", self.native["sequence"]), ("candidate", self.native["output_sequence"])):
            directory = self.root / f"{role} # 50% Café"
            directory.mkdir()
            movie = directory / "review.mp4"
            movie.write_bytes(role.encode())
            self.movies[role] = movie
            self.receipts[role] = directory / "review-clip.json"
            self.views[role] = {
                "sequence": sequence, "clip": self.reference(movie),
                "receipt": {
                    "schema": "ue-llm-toolkit.review-clip.v1", **self.timing,
                    "editable_source": {"sequence": sequence},
                    "output": {"path": movie.name, **file_identity(movie)},
                    "verification": {"full_decode": True, "all_picture_timestamps_verified": True,
                                     "decoded_frames": 96, "codec": "h264", "width": 320, "height": 180},
                },
            }

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def reference(self, path):
        return {"path": path.relative_to(self.root).as_posix(), **file_identity(path)}

    def build_input(self, *, audio):
        self.write(self.revision, self.native)
        change_field = "changes" if "changes" in self.native else "changed"
        record = {"schema": "ue-llm-toolkit.shot-review-handoff.v1", "status": "verified", "note": "Test cue timing",
                  "shared": {**self.timing, "width": 320, "height": 180, "reference_audio": self.audio if audio else None},
                  "revision": self.reference(self.revision), change_field: self.native[change_field],
                  "creative_review": {"status": "unreviewed"}}
        for role, item in self.views.items():
            receipt = item["receipt"]
            receipt["reference_audio"] = {"path": "test.wav", **self.audio} if audio else None
            receipt["verification"]["audio_codec"] = "aac" if audio else None
            self.write(self.receipts[role], receipt)
            record[role] = {"sequence": item["sequence"], "clip": item["clip"],
                            "clip_receipt": self.reference(self.receipts[role])}
        self.write(self.handoff, record)
        return record

    def test_fractional_native_clock_and_aligned_video_and_audio(self):
        self.build_input(audio=True)
        self.assertEqual(build_otio(self.handoff, self.output), self.output)
        timeline = json.loads(self.output.read_text(encoding="utf-8"))
        meta = timeline["metadata"]["ue_llm_toolkit"]
        self.assertEqual(meta["display_rate"], {"numerator": 24000, "denominator": 1001})
        self.assertEqual(meta["creative_review"], {"status": "unreviewed"})
        self.assertEqual(meta["handoff"], file_identity(self.handoff))
        self.assertEqual(timeline["global_start_time"]["value"], -12)
        self.assertAlmostEqual(timeline["global_start_time"]["rate"], 24000 / 1001)
        tracks = timeline["tracks"]["children"]
        self.assertEqual([(track["kind"], track["enabled"]) for track in tracks],
                         [("Video", False), ("Video", True), ("Audio", True)])
        baseline, candidate, audio = (track["children"][0] for track in tracks)
        for clip, role in ((audio, "candidate"), (baseline, "baseline"), (candidate, "candidate")):
            source = clip["source_range"]
            reference = clip["media_references"][clip["active_media_reference_key"]]
            self.assertEqual(source["start_time"]["value"], 0)
            self.assertEqual(source["duration"]["value"], 96)
            self.assertEqual(reference["available_range"], source)
            self.assertEqual(reference["target_url"], self.movies[role].as_uri())
        self.assertEqual(baseline["markers"][0]["marked_range"]["start_time"]["value"], 10)
        self.assertAlmostEqual(candidate["markers"][0]["marked_range"]["start_time"]["value"],
                               float(Fraction(15515, 1001) + 12))

    def test_relative_picture_only_export_with_baseline_visible(self):
        self.native["changed"]["new_tick"] = 84084  # Exactly at the exclusive end.
        self.build_input(audio=False)
        directory = self.root / "exports"
        directory.mkdir()
        destination = directory / "relative.otio"
        result = build_otio(self.handoff, destination, active="baseline", relative_media=True)
        timeline = json.loads(result.read_text(encoding="utf-8"))
        tracks = timeline["tracks"]["children"]
        self.assertEqual([(track["kind"], track["enabled"]) for track in tracks],
                         [("Video", False), ("Video", True)])
        self.assertEqual(tracks[0]["children"][0]["markers"], [])
        reference = tracks[1]["children"][0]["media_references"]["DEFAULT_MEDIA"]
        target = reference["target_url"]
        self.assertTrue(target.startswith("../"))
        self.assertIn("%23", target)
        self.assertIn("%25", target)
        self.assertEqual((directory / unquote(target)).resolve(), self.movies["baseline"])

    def test_same_tick_batch_cues_are_combined_but_remain_individually_traceable(self):
        first = self.native.pop("changed")
        second = {**first, "track_index": 1, "channel_index": 1, "expected_value": 0.0, "new_tick": 2002}
        self.native["changes"] = [first, second]
        self.native["snapshot"]["bindings"][0]["tracks"].append({
            "property_path": "Transform", "sections": [{"channels": [
                {"name": "Location.X", "keys": []},
                {"name": "Location.Y", "keys": [{"tick": -2002, "value": 0.0}]},
            ]}],
        })
        self.build_input(audio=False)
        build_otio(self.handoff, self.output)
        timeline = json.loads(self.output.read_text(encoding="utf-8"))
        before, after = [track["children"][0]["markers"] for track in timeline["tracks"]["children"]]
        self.assertEqual(len(before), 1)
        self.assertEqual(before[0]["name"], "Key light | Intensity + 1 more")
        self.assertEqual(before[0]["metadata"]["ue_llm_toolkit"]["native_tick"], -2002)
        controls = before[0]["metadata"]["ue_llm_toolkit"]["controls"]
        self.assertEqual([control["channel_name"] for control in controls], ["Intensity", "Location.Y"])
        self.assertEqual([marker["name"] for marker in after],
                         ["Key light | Transform | Location.Y", "Key light | Intensity"])

    def test_refuses_same_size_replaced_media(self):
        self.build_input(audio=False)
        self.movies["baseline"].write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "baseline review media size or SHA-256 mismatch"):
            build_otio(self.handoff, self.output)
        self.assertFalse(self.output.exists())

    def test_existing_candidate_export_requires_matching_native_provenance(self):
        self.native.update(operation="verify_existing", readback="existing_saved_package_inspected")
        record = self.build_input(audio=False)
        with self.assertRaisesRegex(ValueError, "Native revision receipt differs"):
            build_otio(self.handoff, self.output)
        record.update(revision_operation="verify_existing", readback="existing_saved_package_inspected")
        self.write(self.handoff, record)
        timeline = json.loads(build_otio(self.handoff, self.output).read_text(encoding="utf-8"))
        metadata = timeline["metadata"]["ue_llm_toolkit"]
        self.assertEqual(metadata["revision_operation"], "verify_existing")
        self.assertEqual(metadata["readback"], "existing_saved_package_inspected")

    def test_refuses_replaced_receipt(self):
        self.build_input(audio=False)
        self.receipts["baseline"].write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "baseline clip receipt size or SHA-256 mismatch"):
            build_otio(self.handoff, self.output)
        self.assertFalse(self.output.exists())

    def test_refuses_rate_mismatch_in_identified_receipt(self):
        self.views["candidate"]["receipt"]["display_rate"] = {"numerator": 24, "denominator": 1}
        self.build_input(audio=True)
        with self.assertRaisesRegex(ValueError, "candidate receipt timing"):
            build_otio(self.handoff, self.output)
        self.assertFalse(self.output.exists())

    def test_refuses_pending_native_revision_and_unverified_handoff(self):
        self.native["launcher_completion"] = "pending"
        record = self.build_input(audio=True)
        with self.assertRaisesRegex(ValueError, "Native revision receipt differs"):
            build_otio(self.handoff, self.output)
        record["status"] = "pending"
        self.write(self.handoff, record)
        with self.assertRaisesRegex(ValueError, "Expected a verified toolkit shot-review handoff"):
            build_otio(self.handoff, self.output)
        self.assertFalse(self.output.exists())

    def test_refuses_existing_output(self):
        self.build_input(audio=False)
        self.output.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            build_otio(self.handoff, self.output)
        self.assertEqual(self.output.read_bytes(), b"existing")

    def test_upstream_open_timeline_io_roundtrip_when_installed(self):
        try:
            import opentimelineio as otio
        except ImportError:
            self.skipTest("Official OpenTimelineIO reader is optional")
        self.build_input(audio=True)
        build_otio(self.handoff, self.output, active="baseline")
        original = otio.adapters.read_from_file(str(self.output))
        exported = otio.adapters.write_to_string(original)
        timeline = otio.adapters.read_from_string(exported)
        self.assertEqual(timeline.duration().value, 96)
        self.assertEqual(timeline.duration().rate, 24000 / 1001)
        self.assertEqual(timeline.global_start_time.value, -12)
        pictures = timeline.video_tracks()
        self.assertEqual([track.enabled for track in pictures], [False, True])
        flattened = otio.algorithms.flatten_stack(pictures)
        self.assertEqual(len(flattened), 1)
        self.assertEqual(flattened[0].metadata["ue_llm_toolkit"]["take"], "baseline")
        baseline = pictures[-1][0]
        audio_track = timeline.audio_tracks()[0]
        self.assertEqual(audio_track[0].media_reference.target_url, baseline.media_reference.target_url)
        self.assertEqual(baseline.markers[0].marked_range.start_time.value, 10)


if __name__ == "__main__":
    unittest.main()
