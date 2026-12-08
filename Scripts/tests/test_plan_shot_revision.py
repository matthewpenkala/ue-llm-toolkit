import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from plan_shot_revision import compose, compose_cues, write_plan
from shot_revision import digest, file_digest, read_request


class RevisionPlanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        content = self.root / "Content"
        content.mkdir()
        self.project = self.root / "Demo.uproject"
        self.project.write_text("{}", encoding="utf-8")
        self.asset = content / "Approved.uasset"
        self.asset.write_bytes(b"approved fixture")
        self.guid = "ABCD" * 8
        self.keys = [{"tick": t, "value": 2.5, "interpolation": "constant"} for t in (1000, 84000)]
        bounds = {"start_tick": -24000, "end_tick_exclusive": 200000}
        self.track = {
            "class": "MovieSceneDoubleTrack", "property_path": "Type.Resolve",
            "sections": [{"class": "MovieSceneDoubleSection", "active": True, "locked": False, "range": bounds,
                          "channels": [{"class": "MovieSceneScriptingDoubleChannel", "keys": self.keys}]}],
        }
        self.binding = {"binding_id": self.guid, "tracks": [{"class": "MovieScene3DTransformTrack"}, self.track]}
        self.snapshot = {
            "display_rate": {"numerator": 24, "denominator": 1}, "tick_resolution": {"numerator": 24000, "denominator": 1},
            "bindings": [self.binding], "unsupported_for_revision": [], "playback": bounds,
        }
        self.options = {
            "binding_id": self.guid.lower(), "property_path": "Type.Resolve", "at_frame": 84,
            "move_frames": -12, "output_sequence": "/Game/Candidate.Candidate",
        }

    def receipt(self):
        identity = {"project_file": str(self.project), "sequence": "/Game/Approved.Approved",
                    "source_file_sha256": file_digest(self.asset), "snapshot": self.snapshot}
        return {**identity, "snapshot_sha256": digest(identity), "status": "succeeded", "operation": "inspect"}

    def test_display_frame_edit_roundtrips_through_commandlet_parser_and_preserves_existing_request(self):
        receipt = self.root / "inspect.json"
        output = self.root / "approved note.json"
        receipt.write_text(json.dumps(self.receipt()), encoding="utf-8")
        write_plan(inspection=receipt, write_request=output, **self.options)
        request = read_request(output)
        self.assertEqual(request["new_tick"], 72000)
        self.assertEqual(request["control"], {
            "binding_id": self.guid, "track_index": 1, "section_index": 0, "channel_index": 0,
            "key_index": 1, "expected_tick": 84000, "expected_value": 2.5,
        })
        self.assertEqual(request["expected_snapshot_sha256"], self.receipt()["snapshot_sha256"])
        original = output.read_bytes()
        with self.assertRaises(FileExistsError):
            write_plan(inspection=receipt, write_request=output, **{**self.options, "move_frames": -2})
        self.assertEqual(output.read_bytes(), original)

    def test_fractional_rate_converts_exactly_and_subtick_requests_fail(self):
        self.snapshot["display_rate"] = {"numerator": 24000, "denominator": 1001}
        self.keys[-1]["tick"] = 84084
        self.assertEqual(compose(self.receipt(), **self.options)["new_tick"], 72072)
        self.snapshot["tick_resolution"] = {"numerator": 1000, "denominator": 1}
        for at, move in ((1, 24), (24, 1)):
            with self.subTest(at=at), self.assertRaisesRegex(ValueError, "between native ticks"):
                compose(self.receipt(), **{**self.options, "at_frame": at, "move_frames": move})

    def test_duplicate_or_missing_binding_property_or_key_fails(self):
        for items, label in ((self.snapshot["bindings"], "binding"), (self.binding["tracks"], "track"),
                             (self.keys, "key")):
            items.append(copy.deepcopy(items[-1]))
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, f"Expected one {label}"):
                compose(self.receipt(), **self.options)
            items.pop()
        with self.assertRaisesRegex(ValueError, "key at display frame"):
            compose(self.receipt(), **{**self.options, "at_frame": 85})

    def test_stale_snapshot_and_modified_saved_source_fail(self):
        record = self.receipt()
        self.keys[-1]["value"] = 3.0
        with self.assertRaisesRegex(ValueError, "inspection digest"):
            compose(record, **self.options)
        record = self.receipt()
        self.asset.write_bytes(b"edited after inspection")
        with self.assertRaisesRegex(ValueError, "changed since inspection"):
            compose(record, **self.options)

    def test_launcher_completion_must_be_verified_when_present(self):
        for completion in ("pending", "failed", None):
            with self.subTest(completion=completion), self.assertRaisesRegex(ValueError, "clean commandlet exit"):
                compose({**self.receipt(), "launcher_completion": completion}, **self.options)
        for extra in ({}, {"launcher_completion": "verified"}):
            self.assertEqual(compose({**self.receipt(), **extra}, **self.options)["new_tick"], 72000)

    def test_zero_move_colliding_key_and_existing_sequence_fail(self):
        for frames, message in ((0, "nonzero"), (-83, "across another key")):
            with self.subTest(frames=frames), self.assertRaisesRegex(ValueError, message):
                compose(self.receipt(), **{**self.options, "move_frames": frames})
        (self.asset.parent / "Candidate.uasset").touch()
        with self.assertRaisesRegex(FileExistsError, "already exists"):
            compose(self.receipt(), **self.options)

    def test_existing_candidate_plan_can_be_composed_before_or_after_native_edit(self):
        before = compose(self.receipt(), **self.options, verify_existing=True)
        candidate = self.asset.parent / "Candidate.uasset"
        candidate.write_bytes(b"native candidate")
        after = compose(self.receipt(), **self.options, verify_existing=True)
        self.assertEqual(before, after)
        self.assertEqual(after["operation"], "verify_existing")
        self.assertEqual(after["new_tick"], 72000)
        self.assertEqual(candidate.read_bytes(), b"native candidate")

    def test_cue_sheet_resolves_named_transform_channels_at_exact_fractional_rate(self):
        self.snapshot["display_rate"] = {"numerator": 24000, "denominator": 1001}
        self.keys[0]["tick"], self.keys[1]["tick"] = 1001, 84084
        channels = self.track["sections"][0]["channels"]
        channels[0]["name"] = "Location.Z"
        channels.insert(0, {**channels[0], "name": "Location.X", "keys": copy.deepcopy(self.keys)})
        self.track.update({"class": "MovieScene3DTransformTrack", "property_path": "Transform"})
        self.track["sections"][0]["class"] = "MovieScene3DTransformSection"
        self.track["sections"][0]["absolute_blend"] = True
        self.snapshot["schema_version"] = 2
        # Remove the synthetic spare track, which has no section inventory.
        self.binding["tracks"].pop(0)
        edit = {"binding_id": self.guid, "property_path": "Transform", "channel": "Location.Z", "at_frame": 84,
                "cue": "arrival", "offset_frames": 2}
        sheet = {"cues": {"arrival": 71}, "edits": [edit]}
        batch = compose_cues(self.receipt(), sheet, self.options["output_sequence"])
        self.assertEqual(batch["edits"][0]["channel_index"], 1)
        self.assertEqual(batch["edits"][0]["new_tick"], 73073)
        with self.assertRaisesRegex(ValueError, "Unknown cue"):
            compose_cues(self.receipt(), {**sheet, "cues": {"other": 71}}, self.options["output_sequence"])
        with self.assertRaisesRegex(ValueError, "only be selected once"):
            compose_cues(self.receipt(), {**sheet, "edits": [edit, edit]}, self.options["output_sequence"])
        self.track["sections"][0]["absolute_blend"] = False
        with self.assertRaisesRegex(ValueError, "absolute transform"):
            compose_cues(self.receipt(), sheet, self.options["output_sequence"])


if __name__ == "__main__":
    unittest.main()
