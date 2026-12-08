import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from review_clip import file_identity
from shot_review_handoff import build_handoff
from shot_revision import digest, plan_snapshot


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.content = self.root / "Content"
        self.content.mkdir()
        self.project = self.root / "Demo.uproject"
        self.project.write_text("{}", encoding="utf-8")
        self.output = self.root / "handoff.json"
        self.wav = self.root / "reference.wav"
        self.wav.write_bytes(b"fixture wave")
        self.rate = {"numerator": 24, "denominator": 1}
        self.map = self.package("Stage", ".umap")
        self.preset = self.package("Preset", ".uasset")
        self.baseline = self.package("Source", ".uasset")
        self.candidate = self.package("Candidate", ".uasset")
        bounds = {"start_tick": 0, "end_tick_exclusive": 3000}
        key = {"tick": 1400, "value": 1, "interpolation": "<RichCurveInterpMode.RCIM_LINEAR: 0>",
               "arrive": 0.0, "leave": 0.0}
        section = {"class": "MovieSceneFloatSection", "range": bounds, "locked": False, "active": True,
                   "channels": [{"class": "MovieSceneScriptingFloatChannel", "keys": [key]}]}
        control = {"binding_id": "0" * 32, "track_index": 0, "section_index": 0, "channel_index": 0,
                   "key_index": 0, "expected_tick": 1400, "expected_value": 1}
        snapshot = {
            "display_rate": self.rate, "tick_resolution": {"numerator": 24000, "denominator": 1},
            "playback": bounds, "bindings": [{"binding_id": control["binding_id"],
                "tracks": [{"class": "MovieSceneFloatTrack", "property_path": "Intensity", "sections": [section]}]}],
            "root_tracks": [], "unsupported_for_revision": [],
        }
        identity = {"project_file": str(self.project), "sequence": self.baseline["object_path"],
                    "source_file_sha256": self.baseline["sha256"], "snapshot": snapshot}
        self.native = {
            **identity, "status": "succeeded", "operation": "revise", "readback": "saved_package_reloaded",
            "engine_version": "5.7.4", "output_sequence": self.candidate["object_path"],
            "output_file_sha256": self.candidate["sha256"], "snapshot_sha256": digest(identity),
            "request_sha256": "1" * 64, "changed": {**control, "new_tick": 1000},
            "after_snapshot": plan_snapshot(snapshot, control, 1000), "derived_linear_tangents": [],
        }
        self.revision = self.root / "revision.json"
        write_json(self.revision, self.native)
        self.before, self.before_clip = self.make_view("before", self.baseline)
        self.after, self.after_clip = self.make_view("after", self.candidate)

    def package(self, name, suffix):
        path = self.content / (name + suffix)
        path.write_bytes(name.encode())
        return {"object_path": f"/Game/{name}.{name}", "content_relative_file": path.name,
                "sha256": file_identity(path)["sha256"]}

    def make_view(self, label, sequence):
        folder, clip_dir = self.root / label, self.root / (label + "-clip")
        folder.mkdir()
        clip_dir.mkdir()
        render = folder / "review.json"
        receipt = clip_dir / "review-clip.json"
        movie = clip_dir / "review.mp4"
        movie.write_bytes(label.encode())
        packages = {"sequence": sequence, "preset": self.preset, "map": self.map}
        editable = {
            **{key: value["object_path"] for key, value in packages.items()},
            "project_file": str(self.project), "source_identity": {
                "scope": "descriptor_and_accessible_primary_packages",
                "project_sha256": file_identity(self.project)["sha256"], "packages": packages,
            },
        }
        timing = {"start_frame": 1, "end_frame_exclusive": 2, "display_rate": self.rate}
        frame = "frames/review_0001_0000.png"
        write_json(render, {
            "status": "succeeded", "launcher_completion": "verified",
            "schema_version": 1, **editable, **timing, "editor_pid": 42,
            "engine_version": "5.7.4", "frames": [{"path": frame, "width": 16, "height": 8}],
        })
        write_json(receipt, {
            "schema": "ue-llm-toolkit.review-clip.v1", "editable_source": editable, **timing,
            "render_manifest": {"path": str(render), **file_identity(render)}, "render_editor_pid": 42,
            "render_engine_version": "5.7.4", "display_rate": {**self.rate, "source": "render_manifest"},
            "frames": [{"path": frame, "source_frame": 1, "sha256": "a" * 64, "size_bytes": 88}],
            "output": {"path": movie.name, **file_identity(movie)},
            "reference_audio": {"path": "../reference.wav", **file_identity(self.wav), "origin_frame": 1,
                "sample_rate": 48000, "channels": 1, "source_sample_count": 48000, "trim_start_samples": 0,
                "leading_silence_samples": 0, "used_source_samples": 2000, "trailing_silence_samples": 0,
                "output_samples": 2000, "rounding": "nearest sample, ties to even"},
            "verification": {"codec": "h264", "width": 16, "height": 8, "audio_codec": "aac",
                "decoded_frames": 1, "all_picture_timestamps_verified": True, "full_decode": True},
        })
        return render, receipt

    def build(self, **overrides):
        args = dict(revision=self.revision, baseline_render=self.before.parent, candidate_render=self.after,
                    baseline_clip=self.before_clip, candidate_clip=self.after_clip.parent,
                    note="Resolve the title earlier.", output=self.output)
        return build_handoff(**{**args, **overrides})

    def test_archived_frame_inventory_and_live_editable_media_link(self):
        data = json.loads(self.build().read_text())
        self.assertEqual(data["changed"], self.native["changed"])
        self.assertEqual(data["creative_review"], {"status": "unreviewed"})
        self.assertEqual(data["native_frame_byte_binding"], {"baseline": False, "candidate": False})
        self.assertEqual(data["revision_launcher_binding"], "legacy_receipt")
        self.assertEqual(data["candidate"]["primary_package"], self.candidate)
        self.assertEqual(data["shared"]["reference_audio"]["sha256"], file_identity(self.wav)["sha256"])
        for view, render in (("baseline", self.before), ("candidate", self.after)):
            link = data[view]["render_manifest"]
            self.assertEqual((self.root / link["path"]).resolve(), render)
            self.assertEqual(link["sha256"], file_identity(render)["sha256"])
        with self.assertRaises(FileExistsError):
            self.build()

    def test_batch_handoff_binds_exact_launcher_request(self):
        edit = self.native.pop("changed")
        request = {"operation": "revise", "project_file": str(self.project), "sequence": self.native["sequence"],
                   "output_sequence": self.native["output_sequence"], "expected_snapshot_sha256": self.native["snapshot_sha256"],
                   "edits": [edit]}
        self.native.update(changes=[edit], request_project_file=str(self.project), launcher_completion="verified",
                           request_sha256=digest(request))
        # Signed zeros have the same native numeric value even when JSON encodes them differently.
        after_key = self.native["after_snapshot"]["bindings"][0]["tracks"][0]["sections"][0]["channels"][0]["keys"][0]
        after_key["arrive"] = -0.0
        write_json(self.revision, self.native)
        result = json.loads(self.build().read_text())
        self.assertEqual(result["changes"], [edit])
        self.output.unlink()
        self.native["changes"] = [{**edit, "new_tick": 1001}]
        write_json(self.revision, self.native)
        with self.assertRaisesRegex(ValueError, "request digest"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_existing_candidate_retains_readback_provenance_and_binds_single_edit_request(self):
        control = dict(self.native["changed"])
        request = {"operation": "verify_existing", "project_file": str(self.project),
                   "sequence": self.native["sequence"], "output_sequence": self.native["output_sequence"],
                   "expected_snapshot_sha256": self.native["snapshot_sha256"], "new_tick": control.pop("new_tick"),
                   "control": control}
        self.native.update(operation="verify_existing", readback="existing_saved_package_inspected",
                           request_project_file=str(self.project), launcher_completion="verified",
                           request_sha256=digest(request))
        write_json(self.revision, self.native)
        result = json.loads(self.build().read_text())
        self.assertEqual(result["revision_operation"], "verify_existing")
        self.assertEqual(result["readback"], "existing_saved_package_inspected")
        self.output.unlink()
        self.native["request_sha256"] = digest({**request, "operation": "revise"})
        write_json(self.revision, self.native)
        with self.assertRaisesRegex(ValueError, "request digest"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_rejects_stale_or_swapped_evidence_without_creating_output(self):
        with self.assertRaisesRegex(ValueError, "different render manifest"):
            self.build(candidate_clip=self.before_clip)
        for path, error in ((self.after, "Render manifest"), (self.after_clip.parent / "review.mp4", "Review clip"),
                            (self.wav, "Reference audio"), (self.content / "Candidate.uasset", "sequence package")):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, error):
                    self.build()
                self.assertFalse(self.output.exists())
                path.write_bytes(original)

    def test_rejects_other_audio_origins_and_missing_verification(self):
        original = self.after_clip.read_bytes()
        for field, value, error in (("origin_frame", 2, "audio"), ("full_decode", False, "video verification"),
                                    ("path", "//server/audio.wav", "local file")):
            with self.subTest(field=field):
                data = json.loads(original)
                group = "verification" if field == "full_decode" else "reference_audio"
                data[group][field] = value
                write_json(self.after_clip, data)
                with self.assertRaisesRegex(ValueError, error):
                    self.build()
                self.assertFalse(self.output.exists())

    def test_rejects_native_readback_drift_and_wrong_sequence_hash(self):
        self.native["after_snapshot"]["root_tracks"].append({"class": "MovieSceneAudioTrack"})
        write_json(self.revision, self.native)
        with self.assertRaisesRegex(ValueError, "readback differs"):
            self.build()
        self.native["after_snapshot"]["root_tracks"] = []
        self.native["output_file_sha256"] = self.baseline["sha256"]
        write_json(self.revision, self.native)
        with self.assertRaisesRegex(ValueError, "sequence SHA-256"):
            self.build()

    def test_individually_valid_clips_still_need_the_same_map_and_format(self):
        render_bytes, clip_bytes = self.after.read_bytes(), self.after_clip.read_bytes()
        other_map = self.package("StageB", ".umap")
        for field in ("map", "width"):
            with self.subTest(field=field):
                render, clip = json.loads(render_bytes), json.loads(clip_bytes)
                if field == "map":
                    for editable in (render, clip["editable_source"]):
                        editable["map"] = other_map["object_path"]
                        editable["source_identity"]["packages"]["map"] = other_map
                else:
                    render["frames"][0]["width"] = clip["verification"]["width"] = 32
                write_json(self.after, render)
                clip["render_manifest"].update(file_identity(self.after))
                write_json(self.after_clip, clip)
                with self.assertRaisesRegex(ValueError, f"Before/after evidence differs in {field}"):
                    self.build()
                self.assertFalse(self.output.exists())

    def test_silent_pair_is_explicit_and_one_missing_soundtrack_fails(self):
        for clip in (self.before_clip, self.after_clip):
            record = json.loads(clip.read_text())
            record["reference_audio"] = record["verification"]["audio_codec"] = None
            write_json(clip, record)
            if clip == self.before_clip:
                with self.assertRaisesRegex(ValueError, "differs in reference_audio"):
                    self.build()
        self.assertIsNone(json.loads(self.build().read_text())["shared"]["reference_audio"])

    def test_rejects_remote_inputs(self):
        for url in ("https://example.org/receipt", "file://server/receipt", "\\\\server\\share\\receipt"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "local file path"):
                self.build(revision=url)

    def test_native_frame_binding_is_checked_and_disclosed_for_each_review(self):
        render = json.loads(self.after.read_text())
        clip = json.loads(self.after_clip.read_text())
        render["frame_blobs"] = [{k: member[k] for k in ("sha256", "size_bytes")}
                                 for member in clip["frames"]]
        write_json(self.after, render)
        clip["render_manifest"].update(file_identity(self.after))
        clip["render_frame_binding"] = "sha256"
        write_json(self.after_clip, clip)
        result = json.loads(self.build().read_text())
        self.assertEqual(result["native_frame_byte_binding"], {"baseline": False, "candidate": True})
        self.output.unlink()
        clip["frames"][0]["sha256"] = "b" * 64
        write_json(self.after_clip, clip)
        with self.assertRaisesRegex(ValueError, "Native render frame"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_pending_native_launcher_cannot_create_a_handoff(self):
        self.native["launcher_completion"] = "pending"
        write_json(self.revision, self.native)
        with self.assertRaisesRegex(ValueError, "native revision launcher"):
            self.build()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
