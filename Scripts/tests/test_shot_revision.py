import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import shot_revision as shot


def fixture():
    guid = "ABCD" * 8
    bounds = {"start_tick": -500, "end_tick_exclusive": 2002}
    keys = [{"tick": 0, "value": 1.0}, {"tick": 1001, "value": 0.5}]
    for item in keys:
        item.update(interpolation="<RichCurveInterpMode.RCIM_CONSTANT: 1>",
                    tangent_mode="<RichCurveTangentMode.RCTM_AUTO: 0>", arrive=0.0, leave=0.0)
    section = {"class": "MovieSceneFloatSection", "range": bounds.copy(), "active": True, "locked": False,
               "channels": [{"class": "MovieSceneScriptingFloatChannel", "keys": keys}]}
    track = {"class": "MovieSceneFloatTrack", "property_path": "Intensity", "sections": [section]}
    snapshot = {"display_rate": {"numerator": 24000, "denominator": 1001},
                "tick_resolution": {"numerator": 24000, "denominator": 1}, "playback": bounds,
                "bindings": [{"binding_id": guid, "tracks": [track]}],
                "root_tracks": [{"class": "MovieSceneCameraCutTrack", "sections": [{"range": bounds.copy()}]}],
                "unsupported_for_revision": []}
    control = {"binding_id": guid, "track_index": 0, "section_index": 0, "channel_index": 0, "key_index": 1,
               "expected_tick": 1001, "expected_value": 0.5}
    return snapshot, control


class ShotRevisionTests(unittest.TestCase):
    def test_batch_preflights_collectively_and_predicts_only_changed_spacing(self):
        before, control = fixture()
        channel = shot.selected(before, control)[2]
        keys = channel["keys"]
        keys.insert(1, {**keys[-1], "tick": 501, "value": 0.75})
        previous = {**control, "expected_tick": 501, "expected_value": 0.75, "new_tick": 400}
        last = {**control, "key_index": 2, "new_tick": 501}
        for key in keys:
            key["interpolation"] = "<RichCurveInterpMode.RCIM_LINEAR: 0>"
        with self.assertRaisesRegex(ValueError, "across another key"):
            shot.plan_snapshot(before, {**control, "key_index": 2}, 501)
        request = {"edits": [last, previous], "project_file": "fixture"}
        after = shot.plan_revision(before, request)
        checked = shot.selected(after, control)[2]["keys"]
        self.assertEqual([key["tick"] for key in checked], [0, 400, 501])
        self.assertEqual([key["tick"] for key in keys], [0, 501, 1001])
        self.assertEqual(checked[0]["leave"], shot.float32(-0.25 / 400))
        self.assertEqual(checked[1]["leave"], shot.float32(-0.25 / 101))
        evidence = shot.revision_evidence(before, after, request)
        self.assertEqual(evidence["changes"], [last, previous])
        self.assertEqual(len(evidence["derived_linear_tangents"]), 1)
        with self.assertRaisesRegex(ValueError, "only be selected once"):
            shot.plan_revision(before, {"edits": [last, {**last, "binding_id": last["binding_id"].lower()}]})

    def test_key_retime_preserves_source_and_every_other_inspected_field(self):
        before, control = fixture()
        old_digest = shot.digest(before)
        expected = shot.plan_snapshot(before, control, 777)
        self.assertEqual(shot.selected(expected, control)[-1]["tick"], 777)
        self.assertEqual(shot.selected(before, control)[-1]["tick"], 1001)
        self.assertEqual(shot.digest(before), old_digest)
        shot.selected(expected, control)[-1]["tick"] = 1001
        self.assertEqual(before, expected)
        expected["root_tracks"][0]["sections"][0]["range"]["start_tick"] += 1
        self.assertNotEqual(shot.digest(expected), old_digest)

    def test_native_linear_slopes_are_predicted_and_other_fields_are_protected(self):
        before, control = fixture()
        channel = shot.selected(before, control)[2]
        for item in channel["keys"]:
            item["interpolation"] = "<RichCurveInterpMode.RCIM_LINEAR: 0>"
        planned = shot.plan_snapshot(before, control, 777)
        new_keys = shot.selected(planned, control)[2]["keys"]
        self.assertEqual(new_keys[0]["leave"], shot.float32(-0.5 / 777))
        self.assertEqual(new_keys[1]["arrive"], new_keys[0]["leave"])
        new_keys[0]["arrive"] = 0.25
        with self.assertRaisesRegex(RuntimeError, r"keys\[0\]\.arrive expected"):
            shot.assert_inventory(shot.plan_snapshot(before, control, 777), planned, "readback")
        channel["keys"][1]["interpolation"] = "<RichCurveInterpMode.RCIM_CUBIC: 2>"
        with self.assertRaisesRegex(ValueError, "Automatic cubic"):
            shot.plan_snapshot(before, control, 777)

    def test_retime_rejects_crossing_collision_no_change_and_out_of_range(self):
        before, control = fixture()
        for tick in (-2, 0, 1001, 2002):
            with self.subTest(tick=tick), self.assertRaises(ValueError):
                shot.plan_snapshot(before, control, tick)

    def test_weighted_linear_keys_fail_preflight_even_away_from_the_edited_key(self):
        before, control = fixture()
        channel = shot.selected(before, control)[2]
        linear = {**channel["keys"][0], "tick": -100,
                  "interpolation": "<RichCurveInterpMode.RCIM_LINEAR: 0>",
                  "tangent_weight_mode": "<RichCurveTangentWeightMode.RCTWM_WEIGHTED_BOTH: 3>"}
        channel["keys"].insert(0, linear)
        control["key_index"] += 1
        with self.assertRaisesRegex(ValueError, "Weighted linear"):
            shot.plan_snapshot(before, control, 777)
        linear["tangent_weight_mode"] = "<RichCurveTangentWeightMode.RCTWM_WEIGHTED_NONE: 0>"
        self.assertEqual(shot.selected(shot.plan_snapshot(before, control, 777), control)[-1]["tick"], 777)

    def test_stale_selectors_and_unprotected_tracks_fail(self):
        before, control = fixture()
        for field, value in (("binding_id", "F" * 32), ("track_index", 2), ("expected_tick", 999),
                             ("expected_value", 1), ("channel_index", 1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                shot.plan_snapshot(before, {**control, field: value}, 777)
        track, section, _, _ = shot.selected(before, control)
        for field, value in (("locked", True), ("active", False)):
            section[field] = value
            with self.assertRaises(ValueError):
                shot.plan_snapshot(before, control, 777)
            section[field] = not value
        track["class"] = "MovieScene3DTransformTrack"
        with self.assertRaises(ValueError):
            shot.plan_snapshot(before, control, 777)
        before["unsupported_for_revision"] = ["MovieSceneSubTrack"]
        with self.assertRaisesRegex(ValueError, "Unsupported protected"):
            shot.plan_snapshot(before, control, 777)

    def test_tick_bounds_use_native_range_and_exclusive_end(self):
        self.assertEqual(shot.parse_section_range("Exclusive:-2:Inclusive:3"),
                         {"start_tick": -1, "end_tick_exclusive": 4})
        self.assertEqual(shot.parse_section_range("Open:0:Open:0"),
                         {"start_tick": None, "end_tick_exclusive": None})
        with self.assertRaises(ValueError):
            shot.parse_section_range("[-1,4)")
        rate = {"numerator": 24000, "denominator": 1}

        def to_f32(value):
            return struct.unpack("f", struct.pack("f", value))[0]

        for tick in (-999, 0, 24024, 123456):
            self.assertEqual(shot.playback_tick(to_f32(tick / 24000), rate), tick)
        with self.assertRaisesRegex(ValueError, "unambiguously"):
            shot.playback_tick(to_f32(100000000 / 24000), rate)

    def test_audio_attach_inventory_uses_native_reference_and_time(self):
        binding = SimpleNamespace(export_text=lambda: "(Guid=AA,SequenceID=0,ResolveParentIndex=0)")
        tick = SimpleNamespace(frame_number=SimpleNamespace(value=-42), sub_frame=0.0)
        key = SimpleNamespace(get_time=lambda unit: tick, get_value=lambda: binding)
        channel = SimpleNamespace(channel_name="AttachActor",
                                  get_class=lambda: SimpleNamespace(get_name=lambda: "MovieSceneScriptingActorReferenceChannel"),
                                  get_default=lambda: binding, get_keys=lambda: [key])
        inspector = shot.Inspector(SimpleNamespace(MovieSceneTimeUnit=SimpleNamespace(TICK_RESOLUTION=1)))
        row = inspector.channel(channel)
        self.assertEqual(row["default"], binding.export_text())
        self.assertEqual(row["keys"], [{"tick": -42, "binding_native": binding.export_text()}])
        self.assertFalse(inspector.unsupported)

    def test_strict_request_refuses_duplicate_fields_aliases_and_ambiguous_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            project = folder / "Fixture.uproject"
            project.touch()
            _, control = fixture()
            before = {"project_file": str(project), "operation": "inspect", "sequence": "/Game/Shot.Shot"}
            path = folder / "request.json"
            path.write_text(json.dumps(before))
            self.assertEqual(shot.read_request(path), before)
            path.write_text('{"operation":"inspect","operation":"revise"}')
            with self.assertRaisesRegex(ValueError, "Repeated"):
                shot.read_request(path)
            req = {**before, "operation": "revise", "output_sequence": "/Game/Rev.Rev",
                   "expected_snapshot_sha256": "a" * 64, "new_tick": 777, "control": control}
            shot.validate_request(req)
            for bad in ({"sequence": "/Game/Shot.Alias"}, {"output_sequence": "/Game/shot.shot"},
                        {"new_tick": True}, {"new_tick": 777.5}, {"unexpected": 1},
                        {"control": {**control, "key_index": -1}}, {"control": {**control, "expected_value": True}}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    shot.validate_request({**req, **bad})

    def test_exclusive_destination_rejects_existing_and_concurrent_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Shot.uasset"
            with shot.reserve(path):
                with self.assertRaises(FileExistsError), shot.reserve(path):
                    self.fail("second writer acquired the same destination")
                path.write_bytes(b"approved")
            with self.assertRaises(FileExistsError), shot.reserve(path):
                self.fail("an existing destination was accepted")
            self.assertEqual(path.read_bytes(), b"approved")
            self.assertEqual(list(Path(tmp).iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
