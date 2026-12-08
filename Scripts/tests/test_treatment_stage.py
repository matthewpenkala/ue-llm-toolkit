"""Tests for treatment_stage helpers, stage inspection and the stage receipt, without Unreal.

Stage.inspect and main() run against a small fake of the `unreal` module holding the stage
actors of the real "Threshold" stage. The receipt they produce is fed to
treatment_spec.apply_stage_receipt and compiled, which checks the contract between the two
modules. Tests marked expectedFailure document defects found in review.
"""

import copy
import hashlib
import json
import math
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import treatment_spec as spec  # noqa: E402
import treatment_stage as stage_mod  # noqa: E402

EXPLORE_DIR = os.environ.get("UE_TREATMENT_EXPLORE_DIR")
EXPLORE = Path(EXPLORE_DIR) if EXPLORE_DIR else None
STAGE_RECEIPT = None
if EXPLORE is not None:
    STAGE_RECEIPT = EXPLORE / "stage/stage-build_stage.json"
    if not STAGE_RECEIPT.is_file():
        STAGE_RECEIPT = EXPLORE / "stage/stage-build.json"
GLYPH_Y = (-182.2584, -145.2584, -100.2584, -59.2584, -23.2584, 16.7416, 61.7416, 105.7416, 141.7416)
MAP = "/Game/Treatments/Stage/ThresholdStage.ThresholdStage"
PRESET = "/Game/Treatments/Stage/Review720.Review720"
SOUND = "/Game/Treatments/Stage/ReferenceCue.ReferenceCue"


def brief():
    roles = {
        "camera": {"kind": "camera", "actor_label": "Camera", "location": [-1150, 0, 104], "rotation": [0, 0, 0],
                   "settings": {"focal_length": 50.0, "aperture": 5.6, "focus_role": "title"}},
        "title": {"kind": "text3d_glyphs", "actor_label": "Title", "location": [0, 0, 80], "rotation": [0, 0, 0],
                  "settings": {"aim_height": 23}},
        "key": {"kind": "spot_light", "actor_label": "Key", "location": [-500, -650, 520], "rotation": [0, 0, 0],
                "settings": {"intensity": 1400.0, "aim_role": "title"}},
        "rim": {"kind": "spot_light", "actor_label": "Rim", "location": [520, 380, 430], "rotation": [0, 0, 0],
                "settings": {"intensity": 700.0, "aim_role": "title"}},
        "flag": {"kind": "mesh", "actor_label": "Flag", "location": [-225, 300, 291], "rotation": [0, 0, 0],
                 "scale": [0.02, 8.0, 8.0], "settings": {"hidden_in_camera": True}},
    }
    return {"schema": spec.BRIEF_SCHEMA, "shot": "Threshold", "intent": "Hold back, then land on the downbeat.",
            "title_text": "THRESHOLD", "display_rate": {"numerator": 24, "denominator": 1},
            "tick_resolution": {"numerator": 24000, "denominator": 1},
            "frame_range": {"start_frame": 0, "end_frame_exclusive": 192}, "beats": {"downbeat": 96},
            "protected": [], "stage": {"map": MAP, "preset": PRESET, "sound": SOUND,
                                       "content_path": "/Game/Treatments/Threshold", "roles": roles}}


def stage_hash(stage):
    """The digest treatment_stage.main records as stage_spec_sha256 (treatment_spec.digest)."""
    return hashlib.sha256(json.dumps(stage, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


class FakeProps:
    def __init__(self, **props):
        self.props = props

    def get_editor_property(self, name):
        return self.props[name]


class FakeActor:
    def __init__(self, label, location, rotation=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0), camera=None, light=None):
        self.label = label
        self.attach_parent = None
        self.location = SimpleNamespace(x=location[0], y=location[1], z=location[2])
        self.rotation = SimpleNamespace(roll=rotation[0], pitch=rotation[1], yaw=rotation[2])
        self.scale = SimpleNamespace(x=scale[0], y=scale[1], z=scale[2])
        self.camera, self.light = camera, light

    def get_actor_label(self):
        return self.label

    def get_attach_parent_actor(self):
        return self.attach_parent

    def get_actor_location(self):
        return self.location

    def get_actor_rotation(self):
        return self.rotation

    def get_actor_scale3d(self):
        return self.scale

    def get_cine_camera_component(self):
        return self.camera

    def get_editor_property(self, name):
        if name == "light_component" and self.light is not None:
            return self.light
        raise AttributeError(name)


def stage_actors():
    focus = FakeProps(manual_focus_distance=1150.00048828125, focus_method="<CameraFocusMethod.MANUAL: 1>")
    actors = [FakeActor("Camera", (-1150.0, 0.0, 104.0), camera=FakeProps(
                  current_focal_length=50.0, current_aperture=5.599999904632568, focus_settings=focus)),
              FakeActor("Key", (-500.0, -650.0, 520.0), (1.8409442085191897e-07, -26.953281402587876, 52.4314079284668),
                        light=FakeProps(intensity=1400.0)),
              FakeActor("Rim", (520.0, 380.0, 430.0), (-5.04e-07, -26.918035507202163, -143.8418121337891),
                        light=FakeProps(intensity=700.0)),
              FakeActor("Flag", (-225.0, 300.0, 291.0), scale=(0.02, 8.0, 8.0)),
              FakeActor("Stage_Floor", (0.0, 0.0, 0.0)), FakeActor("Title_Measure_Old", (0.0, 0.0, -100000.0))]
    # Spawned in reverse to show members are ordered by label, not by level order.
    actors += [FakeActor(f"Title_G{i:02d}", (0.0, y - 1.2e-7, 80.0)) for i, y in reversed(list(enumerate(GLYPH_Y)))]
    return actors


class FakeStageUnreal(types.ModuleType):
    def __init__(self, root, actors=None):
        super().__init__("unreal")
        self.root = root
        self.content = root / "Content"
        self.project = root / "Lab.uproject"
        self.project.write_text("{}", encoding="utf-8")
        self.actor_list = actors if actors is not None else stage_actors()
        self.logs, self.errors, self.spawned = [], [], []
        for name in ("LevelEditorSubsystem", "EditorActorSubsystem", "EditorAssetSubsystem", "SpotLight", "RectLight",
                     "DirectionalLight"):
            setattr(self, name, type(name, (), {}))
        self.Paths = SimpleNamespace(convert_relative_path_to_full=lambda path: path,
                                     project_content_dir=lambda: str(self.content) + "/",
                                     get_project_file_path=lambda: str(self.project))
        self.AssetToolsHelpers = SimpleNamespace(get_asset_tools=lambda: SimpleNamespace())
        self.SystemLibrary = SimpleNamespace(get_engine_version=lambda: "5.7.4-fake")
        self.MathLibrary = SimpleNamespace(find_look_at_rotation=self.look_at)
        self.ComponentMobility = SimpleNamespace(MOVABLE="MOVABLE")
        self.LightUnits = SimpleNamespace(CANDELAS="CANDELAS")
        for path, suffix, payload in ((MAP, ".umap", b"map"), (PRESET, ".uasset", b"preset")):
            target = stage_mod.package_file(self.content, path, suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)

    def Vector(self, x, y, z):  # noqa: N802 - Unreal's names
        return (x, y, z)

    def Rotator(self, roll, pitch, yaw):  # noqa: N802
        return SimpleNamespace(roll=roll, pitch=pitch, yaw=yaw)

    def LinearColor(self, *rgba):  # noqa: N802
        return rgba

    @staticmethod
    def look_at(start, target):
        dx, dy, dz = (t - s for s, t in zip(start, target))
        return SimpleNamespace(roll=0.0, pitch=math.degrees(math.atan2(dz, math.hypot(dx, dy))),
                               yaw=math.degrees(math.atan2(dy, dx)))

    def log(self, message):
        self.logs.append(message)

    def log_error(self, message):
        self.errors.append(message)

    def spawn(self, cls, location, rotation):
        actor = mock.MagicMock(name=f"spawned {cls.__name__}")
        self.spawned.append((cls.__name__, location, rotation, actor))
        return actor

    def get_editor_subsystem(self, cls):
        return {"LevelEditorSubsystem": SimpleNamespace(
                    load_level=lambda package: stage_mod.package_file(self.content, package + "." + package.rsplit(
                        "/", 1)[1], ".umap").is_file()),
                "EditorActorSubsystem": SimpleNamespace(get_all_level_actors=lambda: list(self.actor_list),
                                                        spawn_actor_from_class=self.spawn),
                "EditorAssetSubsystem": SimpleNamespace(does_asset_exist=lambda package: False),
                }[cls.__name__]


class StageCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="treatment-stage-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ue = FakeStageUnreal(self.root)

    def stage(self, operation="inspect_stage", source=None):
        request = {"operation": operation, "project_file": str(self.ue.project), "brief": source or brief(),
                   "receipt": str(self.root / "stage.json")}
        return stage_mod.Stage(self.ue, request), request

    def run_main(self, operation="inspect_stage", source=None, **overrides):
        _, request = self.stage(operation, source)
        request.update(overrides)
        request_file = self.root / "request.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        with mock.patch.dict(sys.modules, {"unreal": self.ue}), \
                mock.patch.dict(os.environ, {stage_mod.REQUEST_ENV: str(request_file)}):
            stage_mod.main()
        return json.loads(Path(request["receipt"]).read_text(encoding="utf-8")), request


# --------------------------------------------------------------------------- pure helpers


class HelperTests(unittest.TestCase):
    def test_package_file_maps_object_paths_into_content(self):
        content = Path("C:/Project/Content")
        self.assertEqual(stage_mod.package_file(content, MAP, ".umap"),
                         content / "Treatments" / "Stage" / "ThresholdStage.umap")
        self.assertEqual(stage_mod.package_file(content, "/Game/A-B/Cue_2.Cue_2", ".uasset"),
                         content / "A-B" / "Cue_2.uasset")
        self.assertEqual(stage_mod.package_name(PRESET), "/Game/Treatments/Stage/Review720")

    def test_package_file_refuses_anything_but_game_object_paths(self):
        content = Path("C:/Project/Content")
        for bad in ("/Engine/BasicShapes/Cube.Cube", "/Game/Treatments/Stage/ThresholdStage", "Game/A.A",
                    "/Game/../Outside.Outside", "/Game/A/B.C.D", "/Game/A B/C.C", "/Game.Game", ""):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "Expected a /Game object path"):
                stage_mod.package_file(content, bad, ".uasset")

    def test_package_name_refuses_invalid_paths_clearly(self):
        # Regression for a defect found in review and fixed: treatment_stage.py:44-45 (package_name): OBJECT.fullmatch(...) is used without a check, so an
        # invalid path raises AttributeError ("'NoneType' object has no attribute 'group'"). validate_stage
        # accepts /Engine sounds, so import_sound() on such a brief fails this way (and inspect() fails in
        # package_file). Suggested fix: raise ValueError like package_file, or restrict stage.sound to /Game.
        with self.assertRaises(ValueError):
            stage_mod.package_name("/Engine/EngineSounds/Silence.Silence")

    def test_roles_target_lifts_by_aim_height(self):
        roles = brief()["stage"]["roles"]
        self.assertEqual(stage_mod.roles_target(roles, "title"), [0.0, 0.0, 103.0])
        self.assertEqual(stage_mod.roles_target(roles, "flag"), [-225.0, 300.0, 291.0])
        roles["flag"].pop("settings")
        self.assertEqual(stage_mod.roles_target(roles, "flag"), [-225.0, 300.0, 291.0])
        with self.assertRaisesRegex(ValueError, "Unknown aim/focus role 'logo'"):
            stage_mod.roles_target(roles, "logo")
        self.assertAlmostEqual(math.dist(roles["camera"]["location"], stage_mod.roles_target(roles, "title")),
                               1150.0004347825, places=6)

    def test_transform_record(self):
        actor = FakeActor("A", (1.0, 2.0, 3.0), (4.0, 5.0, 6.0), (7.0, 8.0, 9.0))
        self.assertEqual(stage_mod.transform_record(actor), {"location": [1.0, 2.0, 3.0], "rotation": [4.0, 5.0, 6.0],
                                                             "scale": [7.0, 8.0, 9.0]})


class WriteJsonAtomicTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="write-json-test-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.path = self.folder / "stage-build.json"

    def test_writes_indented_utf8_json_with_newline(self):
        stage_mod.write_json_atomic(self.path, {"title": "THRÉSHOLD", "n": [1, 2.5]})
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("}\n"))
        self.assertIn('"title": "THRÉSHOLD"', text)
        self.assertEqual(json.loads(text), {"title": "THRÉSHOLD", "n": [1, 2.5]})
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["stage-build.json"])

    def test_replaces_an_existing_receipt(self):
        self.path.write_text('{"status": "failed"}', encoding="utf-8")
        stage_mod.write_json_atomic(str(self.path), {"status": "succeeded"})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"status": "succeeded"})
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["stage-build.json"])

    def test_failed_serialisation_leaves_the_target_untouched(self):
        self.path.write_text('{"status": "failed"}', encoding="utf-8")
        for payload, error in (({"value": float("nan")}, ValueError), ({"value": object()}, TypeError),
                               ({"value": float("inf")}, ValueError)):
            with self.subTest(payload=payload), self.assertRaises(error):
                stage_mod.write_json_atomic(self.path, payload)
            self.assertEqual(self.path.read_text(encoding="utf-8"), '{"status": "failed"}')
            self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["stage-build.json"])

    def test_missing_directory_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            stage_mod.write_json_atomic(self.folder / "missing" / "x.json", {})


# --------------------------------------------------------------------------- inspection


class InspectTests(StageCase):
    def test_inspect_records_the_rest_pose(self):
        stage, _ = self.stage()
        result = stage.inspect()
        roles = result["roles"]
        self.assertEqual(sorted(roles), ["camera", "flag", "key", "rim", "title"])
        title = roles["title"]
        self.assertEqual([m["actor_label"] for m in title["members"]], [f"Title_G{i:02d}" for i in range(9)])
        self.assertEqual(title["glyph_offsets"], [[0.0, y, 0.0] for y in GLYPH_Y])
        self.assertEqual(roles["camera"]["focal_length"], 50.0)
        self.assertEqual(roles["camera"]["focus_distance"], 1150.00048828125)
        self.assertEqual(roles["camera"]["focus_method"], "<CameraFocusMethod.MANUAL: 1>")
        self.assertEqual(roles["key"]["intensity"], 1400.0)
        self.assertNotIn("intensity", roles["flag"])
        self.assertEqual(roles["flag"]["scale"], [0.02, 8.0, 8.0])
        packages = result["packages"]
        self.assertEqual(packages["map"], {"object_path": MAP, "sha256": hashlib.sha256(b"map").hexdigest()})
        self.assertEqual(packages["preset"]["sha256"], hashlib.sha256(b"preset").hexdigest())
        self.assertEqual(packages["sound"], {"object_path": SOUND, "sha256": None})

    def test_inspect_refuses_ambiguous_or_missing_actors(self):
        self.ue.actor_list.append(FakeActor("Rim", (0.0, 0.0, 0.0), light=FakeProps(intensity=1.0)))
        with self.assertRaisesRegex(ValueError, "exactly one actor labelled 'Rim', found 2"):
            self.stage()[0].inspect()
        self.ue.actor_list[:] = [a for a in stage_actors() if not a.label.startswith("Title_G")]
        with self.assertRaisesRegex(ValueError, "No glyph actors labelled Title_G00"):
            self.stage()[0].inspect()
        stage_mod.package_file(self.ue.content, MAP, ".umap").unlink()
        with self.assertRaisesRegex(RuntimeError, "Could not load"):
            self.stage()[0].inspect()

    def test_inspect_rejects_attached_role_actors_and_glyphs(self):
        for label in ("Camera", "Title_G04"):
            with self.subTest(label=label):
                self.ue.actor_list[:] = stage_actors()
                actor = next(actor for actor in self.ue.actor_list if actor.label == label)
                actor.attach_parent = FakeActor("Artist Rig", (1.0, 2.0, 3.0))
                with self.assertRaisesRegex(ValueError, f"{label!r} is attached to 'Artist Rig'"):
                    self.stage()[0].inspect()

    def test_inspect_allows_attached_actors_outside_the_brief(self):
        floor = next(actor for actor in self.ue.actor_list if actor.label == "Stage_Floor")
        floor.attach_parent = FakeActor("Scenery Rig", (1.0, 2.0, 3.0))
        self.assertIn("camera", self.stage()[0].inspect()["roles"])

    def test_inspection_feeds_apply_stage_receipt_and_compiles(self):
        receipt, request = self.run_main()
        self.assertEqual(receipt["status"], "succeeded", receipt.get("error"))
        with self.assertRaisesRegex(spec.SpecError, "not verified by the launcher"):
            spec.apply_stage_receipt(request["brief"], receipt)
        receipt["launcher_completion"] = "verified"  # what editor_job.run_job does after a clean exit
        measured = spec.apply_stage_receipt(request["brief"], receipt)
        self.assertEqual(measured["stage"]["roles"]["title"]["settings"]["glyph_offsets"],
                         [[0.0, y, 0.0] for y in GLYPH_Y])
        self.assertEqual(measured["stage"]["roles"]["key"]["rotation"], [0.0, -26.9533, 52.4314])
        self.assertEqual(measured["stage"]["roles"]["camera"]["settings"]["rest_focus_distance"], 1150.0005)
        t = {"id": "B", "name": "Converge", "intent": "Letters snap.", "origin": {"kind": "proposal", "by": "agent"},
             "components": [{"use": "type.converge"}, {"use": "light.key_swell"}, {"use": "camera.rack"}]}
        plan = spec.compile_treatment(t, measured, 1, 2)
        self.assertEqual(len(next(b for b in plan["bindings"] if b["role"] == "title")["channels"]), 9)


class MainTests(StageCase):
    def test_inspect_receipt(self):
        receipt, request = self.run_main()
        self.assertEqual(receipt["schema"], stage_mod.RECEIPT_SCHEMA)
        self.assertEqual(receipt["operation"], "inspect_stage")
        self.assertEqual(receipt["launcher_completion"], "pending")
        self.assertEqual(receipt["editor_pid"], os.getpid())
        self.assertEqual(receipt["engine_version"], "5.7.4-fake")
        self.assertEqual(receipt["stage_spec_sha256"], stage_hash(brief()["stage"]))
        self.assertEqual(receipt["resolved_rotations"]["key"], [0, 0, 0])
        self.assertNotIn("glyph_layout", receipt)

    def test_failures_are_recorded(self):
        receipt, _ = self.run_main(operation="rebuild_stage")
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("operation must be build_stage or inspect_stage", receipt["error"])
        self.assertNotIn("launcher_completion", receipt)
        self.assertTrue(self.ue.errors)
        receipt, _ = self.run_main(project_file=str(self.root / "Other.uproject"))
        self.assertEqual(receipt["status"], "failed")

    def test_request_path_must_be_absolute(self):
        with mock.patch.dict(sys.modules, {"unreal": self.ue}), \
                mock.patch.dict(os.environ, {stage_mod.REQUEST_ENV: "request.json"}), \
                self.assertRaisesRegex(ValueError, "absolute request JSON"):
            stage_mod.main()

    def test_aimed_lights_resolve_their_rotation(self):
        stage, request = self.stage("build_stage")
        role = copy.deepcopy(request["brief"]["stage"]["roles"]["key"])
        stage.build_light("key", role)
        cls, location, rotation, actor = self.ue.spawned[0]
        self.assertEqual(cls, "SpotLight")
        self.assertAlmostEqual(rotation.pitch, -26.9533, places=3)
        self.assertAlmostEqual(rotation.yaw, 52.4314, places=3)
        actor.set_actor_label.assert_called_once_with("Key")
        light = actor.get_editor_property.return_value
        light.set_intensity.assert_called_once_with(1400.0)
        light.set_editor_property.assert_any_call("intensity_units", "CANDELAS")
        self.assertEqual(role["rotation"], [0.0, -26.9533, 52.4314])

    def test_build_receipt_hashes_the_submitted_stage(self):
        # Regression for a defect found in review and fixed: treatment_stage.py:288-292 + :476: build_light writes each aimed light's resolved rotation back
        # into request["brief"]["stage"]["roles"][...]["rotation"], and main() computes brief_stage_sha256
        # only afterwards, so a build_stage receipt hashes a mutated stage that no brief contains. Confirmed
        # on the real run: the receipt records 975c05de..., the submitted brief.json stage hashes to
        # 0b5a562b.... A receipt cannot be matched to the brief it was built from. Suggested fix: compute the
        # digest from a deep copy taken before building (and keep resolved rotations out of the request).
        submitted = brief()

        def build_stage(stage):
            for name, role in stage.stage["roles"].items():
                if role["kind"] == "spot_light":
                    stage.build_light(name, role)

        with mock.patch.object(stage_mod.Stage, "build_stage", build_stage):
            receipt, _ = self.run_main("build_stage", source=copy.deepcopy(submitted))
        self.assertEqual(receipt["status"], "succeeded", receipt.get("error"))
        self.assertEqual(receipt["stage_spec_sha256"], stage_hash(submitted["stage"]))


@unittest.skipUnless(STAGE_RECEIPT is not None and STAGE_RECEIPT.is_file(),
                     "Set UE_TREATMENT_EXPLORE_DIR to a workspace with a saved stage receipt")
class RealStageReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.brief = json.loads((EXPLORE / "brief.json").read_text(encoding="utf-8"))
        cls.receipt = json.loads(STAGE_RECEIPT.read_text(encoding="utf-8"))

    def test_real_receipt_shape(self):
        receipt = self.receipt
        self.assertEqual((receipt["schema"], receipt["status"], receipt["launcher_completion"]),
                         (stage_mod.RECEIPT_SCHEMA, "succeeded", "verified"))
        title = receipt["roles"]["title"]
        anchor = self.brief["stage"]["roles"]["title"]["location"]
        for member, offset in zip(title["members"], title["glyph_offsets"]):
            self.assertEqual(offset, [round(member["location"][i] - anchor[i], 4) for i in range(3)])
        self.assertEqual(receipt["glyph_layout"]["labels"], [m["actor_label"] for m in title["members"]])
        self.assertEqual(len(title["members"]), len(self.brief["title_text"].replace(" ", "")))
        for field in ("map", "preset", "sound"):
            self.assertEqual(receipt["packages"][field]["object_path"], self.brief["stage"][field])
            self.assertRegex(receipt["packages"][field]["sha256"], r"^[0-9a-f]{64}$")

    def test_real_receipt_digest_matches_its_era(self):
        # Receipts written before the fix recorded brief_stage_sha256 over a stage that aim resolution had
        # mutated; newer receipts record stage_spec_sha256 over the submitted stage, which
        # apply_stage_receipt checks when present.
        if "stage_spec_sha256" in self.receipt:
            self.assertEqual(self.receipt["stage_spec_sha256"], stage_hash(self.brief["stage"]))
        else:
            self.assertIn("brief_stage_sha256", self.receipt)


if __name__ == "__main__":
    unittest.main()
