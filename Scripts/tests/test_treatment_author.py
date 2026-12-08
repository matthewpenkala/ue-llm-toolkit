"""Tests for treatment_author without Unreal.

A small fake of the Unreal Python API (FakeUnreal) stands in for the editor: it records the
possessables, tracks, channels and keys that Author writes, "saves" the take as a file in a
temporary Content folder, and a FakeInspector reads the result back in the same snapshot
format as shot_revision.Inspector. That lets author_take, author_binding, verify, take
metadata, beat marks, author_reel and main() run end to end on plans compiled by
treatment_spec. Tests marked expectedFailure document defects found in review.

ReadbackRealTakeTests replays receipts from an existing UE exploration workspace
when UE_TREATMENT_EXPLORE_DIR points to it.
"""

import copy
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
import treatment_author as author_mod  # noqa: E402
import treatment_spec as spec  # noqa: E402
from shot_revision import digest  # noqa: E402

EXPLORE_DIR = os.environ.get("UE_TREATMENT_EXPLORE_DIR")
EXPLORE = Path(EXPLORE_DIR) if EXPLORE_DIR else None
GLYPH_Y = (-182.2584, -145.2584, -100.2584, -59.2584, -23.2584, 16.7416, 61.7416, 105.7416, 141.7416)
MAP = "/Game/Treatments/Stage/ThresholdStage.ThresholdStage"
SOUND = "/Game/Treatments/Stage/ReferenceCue.ReferenceCue"
INTERP_ENUM = {"AUTO": ("RCIM_CUBIC: 2", "RCTM_AUTO: 0"), "SMART_AUTO": ("RCIM_CUBIC: 2", "RCTM_SMART_AUTO: 4"),
               "USER": ("RCIM_CUBIC: 2", "RCTM_USER: 1"), "BREAK": ("RCIM_CUBIC: 2", "RCTM_BREAK: 2"),
               "LINEAR": ("RCIM_LINEAR: 0", "RCTM_AUTO: 0"), "CONSTANT": ("RCIM_CONSTANT: 1", "RCTM_AUTO: 0")}


# --------------------------------------------------------------------------- plans


def measured_brief():
    roles = {
        "camera": {"kind": "camera", "actor_label": "Camera", "location": [-1150.0, 0.0, 104.0],
                   "rotation": [0.0, 0.0, 0.0], "settings": {"rest_focal_length": 50.0, "rest_aperture": 5.6}},
        "title": {"kind": "text3d_glyphs", "actor_label": "Title", "location": [0, 0, 80], "rotation": [0, 0, 0],
                  "settings": {"glyph_offsets": [[0.0, y, 0.0] for y in GLYPH_Y]}},
        "key": {"kind": "spot_light", "actor_label": "Key", "location": [-500.0, -650.0, 520.0],
                "rotation": [0.0, -26.9533, 52.4314], "settings": {"rest_intensity": 1400.0}},
        "rim": {"kind": "spot_light", "actor_label": "Rim", "location": [520.0, 380.0, 430.0],
                "rotation": [0.0, -26.918, -143.8418], "settings": {"rest_intensity": 700.0}},
        "flag": {"kind": "mesh", "actor_label": "Flag", "location": [-225.0, 300.0, 291.0],
                 "rotation": [0.0, 0.0, 0.0], "scale": [0.02, 8.0, 8.0]},
    }
    return {"schema": spec.BRIEF_SCHEMA, "shot": "Threshold", "intent": "Hold the title back, land it on 96.",
            "title_text": "THRESHOLD", "display_rate": {"numerator": 24, "denominator": 1},
            "tick_resolution": {"numerator": 24000, "denominator": 1},
            "frame_range": {"start_frame": 0, "end_frame_exclusive": 192}, "beats": {"downbeat": 96},
            "protected": [], "audio": {"path": "cue.wav", "origin_frame": 0},
            "stage": {"map": MAP, "preset": "/Game/Treatments/Stage/Review720.Review720", "sound": SOUND,
                      "content_path": "/Game/Treatments/Threshold", "roles": roles}}


def treatment(tid, *components, origin=None):
    return {"id": tid, "name": f"Treatment {tid}", "intent": f"Intent {tid}.",
            "components": [{"use": name, "params": params} for name, params in components],
            "origin": origin or {"kind": "proposal", "by": "agent"}}


def pass_one():
    return [
        treatment("A", ("camera.push", {"distance": 2600, "rise": 60, "shape": "in", "settle": 10}),
                  ("light.key_swell", {"floor": 0.05, "pre": 0.18, "ramp": 60})),
        treatment("B", ("type.converge", {"lead": 14, "spread": 3.4, "depth": 180, "stagger": 1, "drift": 0.3})),
        treatment("C", ("light.flag_sweep", {"release": 4, "travel": 550, "direction": -1, "creep": 0.22})),
        treatment("D", ("camera.rack", {"pull": 5, "soft_cm": 260, "f_stop": 1.2, "breathe": 0.18}),
                  ("camera.punch", {"punch": 0.12, "decay": 12})),
    ]


def compiled(t, number=1, b=None):
    return spec.compile_treatment(t, b or measured_brief(), 1, number)


def key_count(plan):
    return sum(len(keys) for b in plan["bindings"] for keys in b["channels"].values())


# --------------------------------------------------------------------------- fake Unreal


class Guid:
    def __init__(self, text):
        self.text = text

    def export_text(self):
        return self.text


class FakeKey:
    def __init__(self, tick, value, interpolation):
        self.tick, self.value, self.interpolation = tick, value, interpolation
        self.arrive = self.leave = None

    def set_arrive_tangent(self, value):
        self.arrive = value

    def set_leave_tangent(self, value):
        self.leave = value


class FakeChannel:
    def __init__(self, name, sequence):
        self.channel_name, self.sequence = name, sequence
        self.default, self.keys = None, []

    def set_default(self, value):
        self.default = float(value)

    def add_key(self, time, new_value, sub_frame, time_unit, interpolation):
        if time_unit != "DISPLAY_RATE" or sub_frame != 0.0:
            raise AssertionError("keys must be added in whole display frames")
        handle = FakeKey(time.value * self.sequence.ticks_per_frame(), float(new_value), interpolation)
        self.keys.append(handle)
        return handle


class FakeSection:
    def __init__(self, track):
        self.track = track
        self.bounded = [True, True]
        names = author_mod.TRANSFORM_ORDER if track.cls == "MovieScene3DTransformTrack" else ["None"]
        self.channels = [FakeChannel(n, track.sequence) for n in names] if track.cls in (
            "MovieScene3DTransformTrack", "MovieSceneFloatTrack") else []
        self.range = self.camera = self.sound = self.start_offset = self.looping = None
        self.subsequence = self.display_name = None

    def set_start_frame_bounded(self, value):
        self.bounded[0] = value

    def set_end_frame_bounded(self, value):
        self.bounded[1] = value

    def get_all_channels(self):
        return list(self.channels)

    def set_range(self, start, end):
        self.range = (start, end)

    def set_camera_binding_id(self, binding_id):
        self.camera = binding_id

    def set_sound(self, sound):
        self.sound = sound

    def set_start_offset(self, frame):
        self.start_offset = frame.value

    def set_looping(self, value):
        self.looping = value

    def set_sequence(self, sequence):
        self.subsequence = sequence

    def get_sequence(self):
        return self.subsequence

    def set_shot_display_name(self, name):
        self.display_name = name


class FakeTrack:
    def __init__(self, cls, sequence):
        self.cls, self.sequence = cls.__name__, sequence
        self.sections, self.property = [], None

    def add_section(self):
        section = FakeSection(self)
        self.sections.append(section)
        return section

    def get_sections(self):
        return list(self.sections)

    def set_property_name_and_path(self, name, path):
        self.property = (name, path)


TRACK_TYPES = {}


def make_track(cls, sequence):
    """A FakeTrack that is also an instance of the requested Unreal track class (for isinstance checks)."""
    kind = TRACK_TYPES.setdefault(cls, type(cls.__name__, (FakeTrack, cls), {}))
    return kind(cls, sequence)


class FakeBinding:
    def __init__(self, sequence, obj, guid):
        self.sequence, self.obj, self.guid = sequence, obj, guid
        self.tracks, self.parent = [], None

    def is_valid(self):
        return True

    def get_id(self):
        return Guid(self.guid)

    def add_track(self, cls):
        track = make_track(cls, self.sequence)
        self.tracks.append(track)
        return track

    def set_parent(self, parent):
        self.parent = parent


class FakeMeta:
    def __init__(self):
        self.values = {}

    def __getattr__(self, name):
        if name.startswith("set_"):
            return lambda value, *rest: self.values.__setitem__(name[4:], value)
        raise AttributeError(name)


def unreal_class(name, base=object):
    """A distinct named class, so isinstance() and class names behave like Unreal's."""
    return type(name, (base,), {})


class FakeSequence:
    def __init__(self, path, engine):
        self.path, self.engine = path, engine
        self.tick = SimpleNamespace(numerator=24000, denominator=1)
        self.display = SimpleNamespace(numerator=30, denominator=1)
        self.playback = [0, 0]
        self.bindings, self.tracks, self.marks, self.meta = [], [], [], {}

    def ticks_per_frame(self):
        ratio = (self.tick.numerator * self.display.denominator) / (self.tick.denominator * self.display.numerator)
        assert ratio == int(ratio)
        return int(ratio)

    def get_path_name(self):
        return self.path

    def get_tick_resolution(self):
        return self.tick

    def set_tick_resolution_directly(self, rate):
        self.tick = rate

    def set_display_rate(self, rate):
        self.display = rate

    def set_playback_start(self, frame):
        self.playback[0] = frame

    def set_playback_end(self, frame):
        self.playback[1] = frame

    def add_possessable(self, obj):
        binding = FakeBinding(self, obj, f"{len(self.bindings) + 1:08X}" + "ABCDEF01" * 3)
        self.bindings.append(binding)
        return binding

    def add_track(self, cls):
        track = make_track(cls, self)
        self.tracks.append(track)
        return track

    def get_tracks(self):
        return list(self.tracks)

    def get_binding_id(self, binding):
        return binding.guid

    def find_or_add_meta_data_by_class(self, cls):
        return self.meta.setdefault(cls.__name__, FakeMeta())

    def add_marked_frame_to_sequence(self, mark, unit):
        self.marks.append((mark.values, unit))

    def get_package(self):
        return self


class FakeMark:
    def __init__(self):
        self.values = {}

    def set_editor_property(self, name, value):
        self.values[name] = getattr(value, "value", value)


class FakeVector(SimpleNamespace):
    pass


class FakeComponent:
    def __init__(self, **props):
        self.props = props

    def get_editor_property(self, name):
        return self.props[name]


class FakeActor:
    def __init__(self, label, location, rotation=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0), **components):
        self.label = label
        self.attach_parent = None
        self.location = FakeVector(x=location[0], y=location[1], z=location[2])
        self.rotation = FakeVector(roll=rotation[0], pitch=rotation[1], yaw=rotation[2])
        self.scale = FakeVector(x=scale[0], y=scale[1], z=scale[2])
        self.components = components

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
        return self.components["camera"]

    def get_editor_property(self, name):
        if name == "light_component":
            return self.components["light"]
        raise KeyError(name)


def stage_actors():
    focus = FakeComponent(manual_focus_distance=1150.00048828125)
    actors = [FakeActor("Camera", (-1150.0, 0.0, 104.0), camera=FakeComponent(
                  current_focal_length=50.0, current_aperture=5.599999904632568, focus_settings=focus)),
              FakeActor("Key", (-500.0, -650.0, 520.0), (1.8e-07, -26.953281402587876, 52.4314079284668),
                        light=FakeComponent(intensity=1400.0)),
              FakeActor("Rim", (520.0, 380.0, 430.0), (0.0, -26.918, -143.8418), light=FakeComponent(intensity=700.0)),
              FakeActor("Flag", (-225.0, 300.0, 291.0), scale=(0.02, 8.0, 8.0)),
              FakeActor("Stage_Floor", (0.0, 0.0, 0.0))]
    actors += [FakeActor(f"Title_G{i:02d}", (0.0, y, 80.0)) for i, y in enumerate(GLYPH_Y)]
    return actors


class FakeUnreal(types.ModuleType):
    """Enough of the `unreal` module for treatment_author."""

    def __init__(self, root, actors=None, save_ok=True, reload_error=""):
        super().__init__("unreal")
        self.root = root
        self.content = root / "Content"
        self.project = root / "Lab.uproject"
        self.project.write_text("{}", encoding="utf-8")
        self.logs, self.errors = [], []
        self.actors_list = actors if actors is not None else stage_actors()
        self.loaded = {}
        self.save_ok, self.reload_error = save_ok, reload_error
        for name in ("EditorAssetSubsystem", "LevelEditorSubsystem", "EditorActorSubsystem",
                     "MovieScene3DTransformTrack", "MovieSceneFloatTrack", "MovieSceneCameraCutTrack",
                     "MovieSceneAudioTrack", "MovieSceneCinematicShotTrack", "MovieSceneMetaData", "TakeMetaData"):
            setattr(self, name, unreal_class(name))
        self.LevelSequence = FakeSequence
        self.SoundWave = unreal_class("SoundWave")
        self.sound = self.SoundWave()
        self.sound.get_editor_property = lambda name: {"duration": 8.0}[name]
        self.loaded[SOUND] = self.sound
        self.MovieSceneTimeUnit = SimpleNamespace(DISPLAY_RATE="DISPLAY_RATE", TICK_RESOLUTION="TICK_RESOLUTION")
        self.MovieSceneKeyInterpolation = SimpleNamespace(**{name: name for name in INTERP_ENUM})
        self.ReloadPackagesInteractionMode = SimpleNamespace(ASSUME_NEGATIVE="ASSUME_NEGATIVE")
        self.EditorLoadingAndSavingUtils = SimpleNamespace(reload_packages=self.reload_packages)
        self.SystemLibrary = SimpleNamespace(get_engine_version=lambda: "5.7.4-fake")
        self.Paths = SimpleNamespace(convert_relative_path_to_full=lambda path: path,
                                     project_content_dir=lambda: str(self.content) + "/",
                                     get_project_file_path=lambda: str(self.project))
        self.AssetToolsHelpers = SimpleNamespace(get_asset_tools=lambda: SimpleNamespace(create_asset=self.create_asset))
        self.map_file = self.package_file(MAP, ".umap")
        self.map_file.parent.mkdir(parents=True)
        self.map_file.write_bytes(b"stage map")

    # module-level functions
    def FrameNumber(self, value):  # noqa: N802 - Unreal's names
        return SimpleNamespace(value=value)

    def FrameRate(self, numerator, denominator):  # noqa: N802
        return SimpleNamespace(numerator=numerator, denominator=denominator)

    def LevelSequenceFactoryNew(self):  # noqa: N802
        return "factory"

    def MovieSceneMarkedFrame(self):  # noqa: N802
        return FakeMark()

    def log(self, message):
        self.logs.append(message)

    def log_error(self, message):
        self.errors.append(message)

    def load_asset(self, path):
        return self.loaded.get(path)

    def get_editor_subsystem(self, cls):
        return {"EditorAssetSubsystem": SimpleNamespace(does_asset_exist=self.does_asset_exist,
                                                        save_loaded_asset=self.save_loaded_asset),
                "LevelEditorSubsystem": SimpleNamespace(load_level=self.load_level),
                "EditorActorSubsystem": SimpleNamespace(get_all_level_actors=lambda: list(self.actors_list)),
                }[cls.__name__]

    # helpers
    def package_file(self, object_path, suffix=".uasset"):
        return (self.content / object_path.split(".", 1)[0].removeprefix("/Game/")).with_suffix(suffix)

    def does_asset_exist(self, package):
        return self.package_file(package).exists() or any(p.split(".", 1)[0] == package for p in self.loaded)

    def load_level(self, package):
        return self.package_file(package, ".umap").exists()

    def create_asset(self, name, folder, cls, factory):
        sequence = cls(f"{folder}/{name}.{name}", self)
        self.loaded[sequence.path] = sequence
        return sequence

    def save_loaded_asset(self, asset, only_if_is_dirty=True):
        if not self.save_ok:
            return False
        snapshot = FakeInspector(self).sequence(asset) if isinstance(asset, FakeSequence) else {}
        path = self.package_file(asset.get_path_name())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(digest(snapshot), encoding="ascii")
        return True

    def reload_packages(self, packages, mode):
        return (not self.reload_error, self.reload_error)


class FakeInspector:
    """Reads a FakeSequence back in the snapshot format of shot_revision.Inspector (schema 2)."""

    def __init__(self, ue):
        self.ue = ue

    @staticmethod
    def channel(channel):
        keys = []
        for k in channel.keys:
            mode, tangent = INTERP_ENUM[k.interpolation]
            keys.append({"tick": k.tick, "value": k.value, "interpolation": f"<RichCurveInterpMode.{mode}>",
                         "tangent_mode": f"<RichCurveTangentMode.{tangent}>",
                         "arrive": 0.0 if k.arrive is None else k.arrive, "leave": 0.0 if k.leave is None else k.leave})
        return {"class": "MovieSceneScriptingDoubleChannel", "name": str(channel.channel_name),
                "default": channel.default, "keys": keys}

    def track(self, track):
        sections = []
        for section in track.sections:
            ticks = track.sequence.ticks_per_frame()
            low, high = section.range if section.range else (None, None)
            row = {"class": track.cls.replace("Track", "Section"), "channels": [self.channel(c) for c in section.channels],
                   "range": {"start_tick": low * ticks if section.bounded[0] and low is not None else None,
                             "end_tick_exclusive": high * ticks if section.bounded[1] and high is not None else None}}
            if track.cls == "MovieSceneCameraCutTrack":
                row["camera_binding_id"] = section.camera
            if track.cls == "MovieSceneAudioTrack":
                row["sound"] = SOUND if section.sound is not None else None
            sections.append(row)
        row = {"class": track.cls, "sections": sections}
        if track.property is not None:
            row["property_path"] = track.property[1]
        return row

    def sequence(self, sequence):
        ticks = sequence.ticks_per_frame()
        return {"schema_version": 2, "time_space": "sequence_local_ticks",
                "display_rate": {"numerator": sequence.display.numerator, "denominator": sequence.display.denominator},
                "tick_resolution": {"numerator": sequence.tick.numerator, "denominator": sequence.tick.denominator},
                "playback": {"start_tick": sequence.playback[0] * ticks, "end_tick_exclusive": sequence.playback[1] * ticks},
                "bindings": sorted(({"binding_id": b.guid, "parent_id": b.parent.guid if b.parent else None,
                                     "kind": "possessable", "tracks": [self.track(t) for t in b.tracks]}
                                    for b in sequence.bindings), key=lambda b: b["binding_id"]),
                "root_tracks": [self.track(t) for t in sequence.tracks], "unsupported_for_revision": []}


class FakeEngineCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="treatment-author-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ue = FakeUnreal(self.root)
        patcher = mock.patch.object(author_mod, "Inspector", FakeInspector)
        patcher.start()
        self.addCleanup(patcher.stop)

    def author(self, request=None):
        author = author_mod.Author(self.ue, request or {})
        author.load_stage(MAP)
        return author

    def authored(self, plan, slate="Threshold"):
        author = self.author()
        entry = {"plan": plan, **({"slate": slate} if slate else {})}
        return author, author.author_take(entry), self.ue.loaded[plan["sequence"]]


# --------------------------------------------------------------------------- pure helpers


class HelperTests(unittest.TestCase):
    def test_interp_names_cover_every_spec_key(self):
        cases = {("cubic", "auto"): "AUTO", ("cubic", "smart_auto"): "SMART_AUTO", ("cubic", "user"): "USER",
                 ("cubic", "break"): "BREAK", ("linear", "auto"): "LINEAR", ("linear", "user"): "LINEAR",
                 ("constant", "auto"): "CONSTANT", ("constant", "break"): "CONSTANT"}
        for (interp, tangent), name in cases.items():
            self.assertEqual(author_mod.interp_name(spec.key(0, 1.0, interp, tangent)), name)
        for interp in spec.INTERPOLATIONS:
            for tangent in spec.TANGENTS:
                name = author_mod.interp_name(spec.key(0, 1.0, interp, tangent))
                self.assertIn(name, author_mod.EXPECT)
        self.assertEqual(set(author_mod.INTERP.values()), set(author_mod.EXPECT))
        with self.assertRaises(KeyError):
            author_mod.interp_name(spec.key(0, 1.0, "bezier", "auto"))
        with self.assertRaises(KeyError):
            author_mod.interp_name(spec.key(0, 1.0, "cubic", "weighted"))

    def test_resolve_modes(self):
        self.assertEqual(author_mod.resolve("offset", -1150.0, -2600.0), -3750.0)
        self.assertEqual(author_mod.resolve("scale", 1400.0, 0.05), 70.0)
        self.assertEqual(author_mod.resolve("absolute", 5.6, 1.2), 1.2)
        modes = {spec["mode"] for table in spec.NATIVE.values() for spec in table.values()}
        self.assertEqual(modes, {"offset", "scale", "absolute"})

    def test_native_spec_and_transform_order(self):
        self.assertEqual(author_mod.TRANSFORM_ORDER[:3], ["Location.X", "Location.Y", "Location.Z"])
        self.assertEqual(author_mod.NATIVE_SPEC({"kind": "spot_light"}, "intensity")["path"], "Intensity")
        self.assertEqual(author_mod.NATIVE_SPEC({"kind": "text3d_glyphs"}, "g08.Rotation.Y")["channel"], "Rotation.Y")
        with self.assertRaises(KeyError):
            author_mod.NATIVE_SPEC({"kind": "mesh"}, "intensity")

    def test_rest_transform_reads_actor_pose(self):
        actor = FakeActor("Key", (1.0, 2.0, 3.0), (4.0, 5.0, 6.0), (7.0, 8.0, 9.0))
        self.assertEqual(author_mod.rest_transform(actor),
                         dict(zip(author_mod.TRANSFORM_ORDER, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0])))

    def test_find_channel(self):
        transform = {"class": "MovieScene3DTransformTrack", "sections": [{"channels": [
            {"name": name, "keys": [name]} for name in author_mod.TRANSFORM_ORDER]}]}
        floats = [{"class": "MovieSceneFloatTrack", "property_path": path, "sections": [{"channels": [{"keys": [path]}]}]}
                  for path in ("CurrentFocalLength", "FocusSettings.ManualFocusDistance", "CurrentAperture",
                               "Intensity")]
        tracks = [transform, *floats]
        find = author_mod.Author.find_channel
        self.assertEqual(find(tracks, "Location.Y")["keys"], ["Location.Y"])
        self.assertEqual(find(tracks, "g03.Rotation.Y")["keys"], ["Rotation.Y"])
        self.assertEqual(find(tracks, "focal_length")["keys"], ["CurrentFocalLength"])
        self.assertEqual(find(tracks, "focus_distance")["keys"], ["FocusSettings.ManualFocusDistance"])
        self.assertEqual(find(tracks, "aperture")["keys"], ["CurrentAperture"])
        self.assertEqual(find(tracks, "intensity")["keys"], ["Intensity"])
        for address, available in (("Location.Y", floats), ("intensity", [transform]), ("zoom", tracks)):
            with self.subTest(address), self.assertRaisesRegex(RuntimeError, f"Track for {address} missing"):
                find(available, address)

    def test_reserve_locks_and_refuses_existing_destinations(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "Threshold_001.uasset"
            lock = destination.with_name("Threshold_001.uasset.take-lock")
            with author_mod.reserve(destination):
                self.assertEqual(lock.read_text(encoding="ascii"), str(os.getpid()))
                with self.assertRaises(FileExistsError), author_mod.reserve(destination):
                    pass
                self.assertTrue(lock.exists(), "a second reservation must not release the first")
            self.assertFalse(lock.exists())
            destination.write_bytes(b"take")
            with self.assertRaisesRegex(FileExistsError, "Destination already exists"), author_mod.reserve(destination):
                pass
            self.assertFalse(lock.exists())
            self.assertEqual(destination.read_bytes(), b"take")

    def test_package_paths_stay_inside_content(self):
        with tempfile.TemporaryDirectory() as folder:
            author = object.__new__(author_mod.Author)
            author.content = Path(folder).resolve()
            self.assertEqual(author.package_path("/Game/Treatments/Threshold/Threshold_001.Threshold_001"),
                             author.content / "Treatments" / "Threshold" / "Threshold_001.uasset")
            self.assertEqual(author.package_path(MAP, ".umap").suffix, ".umap")
            for bad in ("/Game/../../Outside.Outside", "/Engine/Maps/Entry.Entry"):
                with self.subTest(bad), self.assertRaisesRegex(ValueError, "outside project Content"):
                    author.package_path(bad)


# --------------------------------------------------------------------------- authoring with the fake engine


class AuthorTakeTests(FakeEngineCase):
    def test_pass_one_takes_author_and_read_back(self):
        for number, t in enumerate(pass_one(), 1):
            plan = compiled(t, number)
            with self.subTest(plan["take"]):
                _, record, sequence = self.authored(plan)
                self.assertEqual({k: v for k, v in record["readback"].items() if k not in ("keys_verified", "defaults_verified")},
                                 {"camera_cut": "verified", "playback_and_rates": "verified", "audio": "verified",
                                  "audio_tracks": 1})
                # Every planned key plus every channel default (rest pose and take settings) is re-read.
                self.assertGreaterEqual(record["readback"]["keys_verified"], key_count(plan))
                self.assertEqual(record["plan_sha256"], digest(plan))
                self.assertEqual(record["sequence"], plan["sequence"])
                destination = self.ue.package_file(plan["sequence"])
                self.assertEqual(record["package_sha256"], author_mod.file_sha256(destination))
                self.assertEqual(record["snapshot_sha256"], digest(record["snapshot"]))
                self.assertFalse(destination.with_name(destination.name + ".take-lock").exists())
                self.assertEqual((sequence.display.numerator, sequence.tick.numerator), (24, 24000))
                self.assertEqual(sequence.playback, [0, 192])
                self.assertEqual(record["audio"], {"sound": SOUND, "start_frame": 0, "end_frame": 192})
                self.assertEqual(record["marked_frames"], [{"label": "downbeat", "frame": 96}])
                self.assertEqual(record["take_metadata"]["slate"], "Threshold")
                self.assertEqual(record["take_metadata"]["take_number"], number)
        self.assertEqual(self.ue.map_file.read_bytes(), b"stage map")

    def test_keys_resolve_against_the_actor_rest_pose(self):
        _, record, _ = self.authored(compiled(pass_one()[0]))
        camera = record["bindings"]["camera"]
        self.assertEqual([(k["tick"], k["value"], k["interpolation"]) for k in camera["tracks"]["Location.X"]],
                         [(0, -3750.0, "USER"), (67000, -3022.0, "AUTO"), (96000, -1150.0, "AUTO"),
                          (99000, -1111.0, "AUTO"), (106000, -1150.0, "USER")])
        self.assertEqual(camera["tracks"]["Location.Z"][0]["value"], 164.0)
        key = record["bindings"]["key"]
        self.assertEqual([k["value"] for k in key["tracks"]["intensity"]], [70.0, 70.0, 252.0, 1400.0])
        self.assertEqual(key["rest"]["intensity"], 1400.0)
        self.assertEqual(set(key["component_bindings"]), {"light"})

    def test_user_and_break_keys_get_flat_tangents_only(self):
        _, record, sequence = self.authored(compiled(pass_one()[0]))
        camera_track = next(t for b in sequence.bindings for t in b.tracks if t.cls == "MovieScene3DTransformTrack")
        location_x = next(c for c in camera_track.sections[0].channels if c.channel_name == "Location.X")
        self.assertEqual([(k.interpolation, k.arrive, k.leave) for k in location_x.keys],
                         [("USER", 0.0, 0.0), ("AUTO", None, None), ("AUTO", None, None), ("AUTO", None, None),
                          ("USER", 0.0, 0.0)])
        self.assertEqual(camera_track.sections[0].bounded, [False, False])
        defaults = {c.channel_name: c.default for c in camera_track.sections[0].channels}
        self.assertEqual(defaults["Location.X"], -1150.0)
        self.assertEqual(defaults["Scale.Z"], 1.0)

    def test_glyph_roles_bind_one_actor_per_letter(self):
        plan = compiled(pass_one()[1])
        _, record, sequence = self.authored(plan)
        self.assertEqual(sorted(record["bindings"]), ["camera"] + [f"title/g{i:02d}" for i in range(9)])
        g00 = record["bindings"]["title/g00"]
        self.assertEqual(g00["actor_label"], "Title_G00")
        self.assertEqual(sorted(g00["tracks"]), ["Location.X", "Location.Y"])
        self.assertEqual(g00["tracks"]["Location.Y"][-1]["value"], GLYPH_Y[0])
        self.assertEqual(record["bindings"]["camera"]["tracks"], {})
        self.assertEqual(len(sequence.bindings), 10)

    def test_lens_settings_and_keys_share_one_component_binding(self):
        plan = compiled(pass_one()[3])
        _, record, sequence = self.authored(plan)
        camera = record["bindings"]["camera"]
        self.assertEqual(set(camera["component_bindings"]), {"camera"})
        self.assertEqual(sorted(camera["tracks"]), ["focal_length", "focus_distance"])
        self.assertAlmostEqual(camera["tracks"]["focal_length"][2]["value"], 56.0)
        self.assertEqual(camera["tracks"]["focal_length"][1]["interpolation"], "CONSTANT")
        self.assertEqual(camera["rest"]["aperture"], 5.599999904632568)
        child = next(b for b in sequence.bindings if b.parent is not None)
        aperture = next(t for t in child.tracks if t.property == ("CurrentAperture", "CurrentAperture"))
        self.assertEqual(aperture.sections[0].channels[0].default, 1.2)
        self.assertEqual(aperture.sections[0].channels[0].keys, [])
        focal = next(t for t in child.tracks if t.property[0] == "CurrentFocalLength")
        self.assertEqual(focal.sections[0].channels[0].default, 50.0)

    def test_transform_and_glyph_settings_set_channel_defaults(self):
        plan = compiled(pass_one()[2])
        flag = next(b for b in plan["bindings"] if b["role"] == "flag")
        flag["settings"]["Location.Z"] = 25.0
        plan["bindings"].append({"role": "title", "kind": "text3d_glyphs", "actor_label": "Title",
                                 "settings": {"g03.Rotation.Y": -10.0, "g05.Scale.Z": 1.5}, "channels": {}})
        plan["bindings"].sort(key=lambda b: b["role"])
        _, record, sequence = self.authored(plan)
        self.assertEqual(sorted(record["bindings"]), ["camera", "flag", "title/g03", "title/g05"])
        self.assertEqual(record["bindings"]["title/g03"]["tracks"], {})

        def defaults(label):
            binding = next(b for b in sequence.bindings if b.obj.get_actor_label() == label)
            return {c.channel_name: c.default for c in binding.tracks[0].sections[0].channels}

        self.assertEqual(defaults("Flag")["Location.Z"], 291.0 + 25.0)
        self.assertEqual(defaults("Title_G03")["Rotation.Y"], -10.0)
        self.assertEqual(defaults("Title_G05")["Scale.Z"], 1.5)
        self.assertEqual(defaults("Title_G05")["Location.Y"], GLYPH_Y[5])

    def test_take_metadata_records_lineage_and_degrades_without_takes_plugin(self):
        hybrid = treatment("H", ("type.converge", {}), ("light.flag_sweep", {}), origin={
            "kind": "hybrid", "by": "director", "parents": ["01-B", "01-C"], "reason": "Letters in the eclipse."})
        for index, take in enumerate(("01-B", "01-C")):
            hybrid["components"][index]["from"] = {"take": take, "component": 0}
        author, record, sequence = self.authored(compiled(hybrid, 5))
        self.assertEqual(record["take_metadata"]["notes"],
                         "01-H Treatment H: Intent H. | components: type.converge, light.flag_sweep | "
                         "hybrid of 01-B, 01-C: Letters in the eclipse.")
        self.assertEqual(sequence.meta["TakeMetaData"].values,
                         {"slate": "Threshold", "take_number": 5, "description": record["take_metadata"]["notes"]})
        self.assertEqual(author.notes, [])
        author, record, _ = self.authored(compiled(pass_one()[0], 2), slate=None)
        self.assertEqual(set(record["take_metadata"]), {"notes"})
        self.assertIn("TakeMetaData unavailable", author.notes[0])

    def test_beats_are_marked_in_frame_order(self):
        b = measured_brief()
        b["beats"] = {"downbeat": 96, "pickup": 72, "tail": 150}
        _, record, sequence = self.authored(compiled(pass_one()[2], b=b))
        self.assertEqual(record["marked_frames"], [{"label": "pickup", "frame": 72},
                                                   {"label": "downbeat", "frame": 96}, {"label": "tail", "frame": 150}])
        self.assertEqual([m[0] for m in sequence.marks], [{"frame_number": 72, "label": "pickup"},
                                                          {"frame_number": 96, "label": "downbeat"},
                                                          {"frame_number": 150, "label": "tail"}])

    def test_existing_takes_are_refused_and_left_untouched(self):
        plan = compiled(pass_one()[0])
        self.authored(plan)
        destination = self.ue.package_file(plan["sequence"])
        before = destination.read_bytes()
        with self.assertRaisesRegex(FileExistsError, "already exists"):
            self.authored(plan)
        self.assertEqual(destination.read_bytes(), before)
        self.assertFalse(destination.with_name(destination.name + ".take-lock").exists())

    def test_stage_problems_are_reported(self):
        plan = compiled(pass_one()[0])
        self.ue.actors_list.append(FakeActor("Key", (0.0, 0.0, 0.0), light=FakeComponent(intensity=1.0)))
        with self.assertRaisesRegex(ValueError, "exactly one stage actor labelled 'Key', found 2"):
            self.authored(plan)
        self.ue.actors_list[:] = [a for a in stage_actors() if a.label != "Camera"]
        with self.assertRaisesRegex(ValueError, "labelled 'Camera', found 0"):
            self.authored(compiled(pass_one()[2], 3))
        self.ue.map_file.unlink()
        with self.assertRaisesRegex(RuntimeError, "Could not load the stage map"):
            self.author()

    def test_attached_camera_is_refused_before_creating_a_take(self):
        plan = compiled(pass_one()[0])
        camera = next(actor for actor in self.ue.actors_list if actor.label == "Camera")
        camera.attach_parent = FakeActor("Camera Rig", (1.0, 2.0, 3.0))
        with self.assertRaisesRegex(ValueError, "'Camera' is attached to 'Camera Rig'"):
            self.authored(plan)
        self.assertNotIn(plan["sequence"], self.ue.loaded)
        self.assertFalse(self.ue.package_file(plan["sequence"]).exists())

    def test_save_and_reload_failures_are_reported(self):
        self.ue.save_ok = False
        with self.assertRaisesRegex(RuntimeError, "failed to save"):
            self.authored(compiled(pass_one()[0]))
        self.ue.save_ok, self.ue.reload_error = True, "package is locked"
        with self.assertRaisesRegex(RuntimeError, "Could not reload .*package is locked"):
            self.authored(compiled(pass_one()[0], 2))

    def test_non_sound_assets_are_refused(self):
        self.ue.loaded[SOUND] = object()
        with self.assertRaisesRegex(ValueError, "is not a SoundWave"):
            self.authored(compiled(pass_one()[0]))


# --------------------------------------------------------------------------- readback


class VerifyTests(FakeEngineCase):
    def setUp(self):
        super().setUp()
        plan = compiled(treatment("M", ("camera.push", {"rise": 30}), ("camera.rack", {}), ("camera.punch", {}),
                                  ("type.converge", {"depth": 40}), ("light.flag_sweep", {}),
                                  ("light.key_swell", {})))
        self.plan = plan
        self.verifier, record, _ = self.authored(plan)
        self.snapshot = record.pop("snapshot")
        self.record = {k: v for k, v in record.items() if k not in ("readback", "snapshot_sha256")}
        self.expected_keys = key_count(plan)

    def verify(self, snapshot=None, record=None):
        return self.verifier.verify(self.plan, record or self.record, snapshot or self.snapshot, 1000)

    def tampered(self, fn):
        snapshot = copy.deepcopy(self.snapshot)
        fn(snapshot)
        return snapshot

    def binding_row(self, snapshot, role):
        guid = self.record["bindings"][role]["binding_id"]
        return next(b for b in snapshot["bindings"] if b["binding_id"] == guid)

    def channel(self, snapshot, role, name):
        row = self.binding_row(snapshot, role)
        track = next(t for t in row["tracks"] if t["class"] == "MovieScene3DTransformTrack")
        return next(c for c in track["sections"][0]["channels"] if c["name"] == name)

    def test_complete_take_verifies_every_key(self):
        result = self.verify()
        self.assertGreaterEqual(result["keys_verified"], self.expected_keys)
        self.assertEqual({k: v for k, v in result.items() if k not in ("keys_verified", "defaults_verified")},
                         {"camera_cut": "verified", "playback_and_rates": "verified", "audio": "verified",
                          "audio_tracks": 1})
        self.assertGreater(self.expected_keys, 100)

    def test_binding_ids_compare_case_insensitively(self):
        snapshot = self.tampered(lambda s: [b.update(binding_id=b["binding_id"].lower(),
                                                     parent_id=(b["parent_id"] or "").lower() or None)
                                            for b in s["bindings"]])
        self.assertEqual(self.verify(snapshot)["keys_verified"], self.expected_keys)

    def test_key_value_tolerance(self):
        def nudge(delta):
            return self.tampered(lambda s: self.channel(s, "camera", "Location.X")["keys"][1].update(
                value=self.channel(s, "camera", "Location.X")["keys"][1]["value"] + delta))

        self.verify(nudge(1e-4))
        with self.assertRaisesRegex(RuntimeError, r"camera\.Location\.X: key readback"):
            self.verify(nudge(0.5))

    def test_readback_differences_are_refused(self):
        def key(s, index=0):
            return self.channel(s, "camera", "Location.X")["keys"][index]

        cases = {
            "tick": (lambda s: key(s).update(tick=1), "key readback"),
            "interpolation": (lambda s: key(s).update(interpolation="<RichCurveInterpMode.RCIM_LINEAR: 0>"),
                              "key readback"),
            "tangent": (lambda s: key(s).update(tangent_mode="<RichCurveTangentMode.RCTM_AUTO: 0>"), "key readback"),
            "dropped key": (lambda s: self.channel(s, "camera", "Location.X")["keys"].pop(), "expected 2 keys, read 1"),
            "extra key": (lambda s: self.channel(s, "camera", "Location.X")["keys"].append(dict(key(s))),
                          "expected 2 keys, read 3"),
            "binding": (lambda s: s["bindings"].remove(self.binding_row(s, "flag")), "Binding for flag missing"),
            "glyph binding": (lambda s: s["bindings"].remove(self.binding_row(s, "title/g04")),
                              "Binding for title/g04 missing"),
            "parent": (lambda s: next(b for b in s["bindings"] if b["parent_id"]).update(parent_id=None),
                       "lost its parent"),
            "track": (lambda s: self.binding_row(s, "camera").update(tracks=[]), "Track for Location.X missing"),
            "no cut": (lambda s: s.update(root_tracks=[t for t in s["root_tracks"]
                                                       if t["class"] != "MovieSceneCameraCutTrack"]), "Camera cut"),
            "two cuts": (lambda s: s["root_tracks"].append(copy.deepcopy(next(
                t for t in s["root_tracks"] if t["class"] == "MovieSceneCameraCutTrack"))), "Camera cut"),
            "cut target": (lambda s: next(t for t in s["root_tracks"] if t["class"] == "MovieSceneCameraCutTrack")[
                "sections"][0].update(camera_binding_id="F" * 32), "Camera cut"),
        }
        for name, (fn, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(RuntimeError, message):
                self.verify(self.tampered(fn))

    def test_float_track_readback_is_checked(self):
        def tamper(s):
            row = next(b for b in s["bindings"] if b["parent_id"] == self.record["bindings"]["camera"]["binding_id"])
            track = next(t for t in row["tracks"] if t["property_path"] == "FocusSettings.ManualFocusDistance")
            track["sections"][0]["channels"][0]["keys"][-1]["value"] += 50

        with self.assertRaisesRegex(RuntimeError, r"camera\.focus_distance: key readback"):
            self.verify(self.tampered(tamper))

    def test_take_settings_are_read_back(self):
        # Regression for a defect found in review and fixed: treatment_author.py:318-348 (Author.verify): only keyed channels are compared. Take settings
        # (static channel defaults such as camera.rack's aperture f/1.4, the whole look of a shallow-focus
        # take, or glyph/transform settings) are written with set_default but never read back, so a take
        # whose aperture reverted to the rest f/5.6 is reported as verified.
        def tamper(s):
            row = next(b for b in s["bindings"] if b["parent_id"] == self.record["bindings"]["camera"]["binding_id"])
            track = next(t for t in row["tracks"] if t["property_path"] == "CurrentAperture")
            track["sections"][0]["channels"][0]["default"] = 5.6

        with self.assertRaises(RuntimeError):
            self.verify(self.tampered(tamper))

    def test_planned_audio_must_survive_reload(self):
        # Regression for a defect found in review and fixed: treatment_author.py:347-348 (Author.verify): the plan names a sound, but verify only counts
        # audio tracks; a take that lost its audio section after reload reports audio_tracks 0 as verified.
        with self.assertRaises(RuntimeError):
            self.verify(self.tampered(lambda s: s.update(root_tracks=[
                t for t in s["root_tracks"] if t["class"] != "MovieSceneAudioTrack"])))

    def test_playback_range_and_rates_are_read_back(self):
        # Regression for a defect found in review and fixed: treatment_author.py:318-348 (Author.verify): the snapshot's playback range, display rate and
        # tick resolution are never compared with the plan, so a take saved with the wrong playback end
        # (it decides how many frames render_review renders) passes readback.
        with self.assertRaises(RuntimeError):
            self.verify(self.tampered(lambda s: s["playback"].update(end_tick_exclusive=96000)))


# --------------------------------------------------------------------------- reel and main


class ReelRequests:
    def takes(self):
        entries = []
        for number, t in enumerate(pass_one(), 1):
            plan = compiled(t, number)
            self.ue.loaded[plan["sequence"]] = FakeSequence(plan["sequence"], self.ue)
            entries.append({"take": plan["take"], "sequence": plan["sequence"], "frames": 192,
                            "label": f"{plan['take']} {plan['provenance']['name']}"})
        return entries

    def request(self, **extra):
        return {"reel": "/Game/Treatments/Threshold/Reels/Pass01.Pass01",
                "display_rate": {"numerator": 24, "denominator": 1}, "takes": self.takes(), **extra}


class ReelTests(FakeEngineCase, ReelRequests):
    def test_reel_lays_takes_end_to_end(self):
        result = author_mod.author_reel(self.ue, self.request(gap_frames=12))
        self.assertEqual([(s["start_frame"], s["end_frame"]) for s in result["sections"]],
                         [(0, 192), (204, 396), (408, 600), (612, 804)])
        reel = self.ue.loaded[result["sequence"]]
        self.assertEqual(reel.playback, [0, 804])
        shots = reel.tracks[0].sections
        self.assertEqual([s.display_name for s in shots], ["01-A Treatment A", "01-B Treatment B",
                                                           "01-C Treatment C", "01-D Treatment D"])
        self.assertEqual(result["package_sha256"], author_mod.file_sha256(self.ue.package_file(result["sequence"])))

    def test_reel_refuses_existing_reels_and_missing_takes(self):
        author_mod.author_reel(self.ue, self.request())
        with self.assertRaisesRegex(FileExistsError, "already exists"):
            author_mod.author_reel(self.ue, self.request())
        request = self.request(reel="/Game/Treatments/Threshold/Reels/Pass01b.Pass01b")
        request["takes"][2]["sequence"] = "/Game/Treatments/Threshold/Missing.Missing"
        with self.assertRaisesRegex(ValueError, "not a saved Level Sequence"):
            author_mod.author_reel(self.ue, request)

    def test_reel_without_takes_is_a_clear_error(self):
        # Regression for a defect found in review and fixed: treatment_author.py:402 (author_reel): an empty takes list reaches sections[-1] and raises
        # IndexError ("list index out of range") instead of refusing the request up front.
        with self.assertRaisesRegex(ValueError, "take"):
            author_mod.author_reel(self.ue, {**self.request(), "takes": []})


class MainTests(FakeEngineCase, ReelRequests):
    def run_main(self, request):
        request = {"project_file": str(self.ue.project), "receipt": str(self.root / "author.json"), **request}
        request_file = self.root / "request.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        with mock.patch.dict(sys.modules, {"unreal": self.ue}), \
                mock.patch.dict(os.environ, {author_mod.REQUEST_ENV: str(request_file)}):
            author_mod.main()
        receipt = json.loads((self.root / "author.json").read_text(encoding="utf-8"))
        self.assertFalse((self.root / "author.tmp").exists())
        return receipt

    def test_successful_job_writes_a_pending_receipt(self):
        plans = [compiled(t, n) for n, t in enumerate(pass_one(), 1)]
        receipt = self.run_main({"takes": [{"plan": p, "slate": "Threshold"} for p in plans]})
        self.assertEqual(receipt["status"], "succeeded", receipt.get("error"))
        self.assertEqual(receipt["schema"], author_mod.RECEIPT_SCHEMA)
        self.assertEqual(receipt["launcher_completion"], "pending")
        self.assertEqual(receipt["editor_pid"], os.getpid())
        self.assertEqual(receipt["map_sha256"], author_mod.file_sha256(self.ue.map_file))
        self.assertEqual(receipt["engine_version"], "5.7.4-fake")
        self.assertEqual([t["take"] for t in receipt["takes"]], ["01-A", "01-B", "01-C", "01-D"])
        self.assertEqual([t["readback"]["keys_verified"] for t in receipt["takes"]], [key_count(p) for p in plans])
        self.assertEqual(receipt["notes"], [])

    def test_failures_are_recorded_in_a_failed_receipt(self):
        plan = compiled(pass_one()[0])
        other = copy.deepcopy(compiled(pass_one()[1], 2))
        other["map"] = "/Game/Treatments/Stage/Other.Other"
        receipt = self.run_main({"takes": [{"plan": plan}, {"plan": other}]})
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("must share the stage map", receipt["error"])
        self.assertNotIn("launcher_completion", receipt)
        self.assertTrue(self.ue.errors)
        receipt_path = self.root / "author.json"
        receipt_path.unlink()
        receipt = self.run_main({"project_file": str(self.root / "Other.uproject"), "takes": [{"plan": plan}]})
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("FileNotFoundError", receipt["error"])

    def test_attached_glyph_in_later_take_is_refused_before_creating_any_take(self):
        plans = [compiled(treatment, index) for index, treatment in enumerate(pass_one()[:2], 1)]
        glyph = next(actor for actor in self.ue.actors_list if actor.label == "Title_G04")
        glyph.attach_parent = FakeActor("Title Rig", (1.0, 2.0, 3.0))
        receipt = self.run_main({"takes": [{"plan": plan} for plan in plans]})
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("'Title_G04' is attached to 'Title Rig'", receipt["error"])
        self.assertEqual(receipt["takes"], [])
        for plan in plans:
            self.assertNotIn(plan["sequence"], self.ue.loaded)
            self.assertFalse(self.ue.package_file(plan["sequence"]).exists())

    def test_reel_operation(self):
        receipt = self.run_main({"operation": "reel", **self.request()})
        self.assertEqual(receipt["status"], "succeeded", receipt.get("error"))
        self.assertEqual(receipt["launcher_completion"], "pending")
        self.assertEqual(len(receipt["reel"]["sections"]), 4)


# --------------------------------------------------------------------------- real UE 5.7.4 receipts


@unittest.skipUnless(EXPLORE is not None and (EXPLORE / "passes/01/author.json").is_file(),
                     "Set UE_TREATMENT_EXPLORE_DIR to a workspace with saved take receipts")
class ReadbackRealTakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plans = json.loads((EXPLORE / "passes" / "01" / "plans.json").read_text(encoding="utf-8"))
        cls.receipt = json.loads((EXPLORE / "passes" / "01" / "author.json").read_text(encoding="utf-8"))
        cls.verifier = object.__new__(author_mod.Author)

    def test_real_snapshots_verify_exactly_as_recorded(self):
        self.assertEqual(self.receipt["status"], "succeeded")
        self.assertEqual(self.receipt["launcher_completion"], "verified")
        for plan, take in zip(self.plans, self.receipt["takes"]):
            with self.subTest(take["take"]):
                self.assertEqual(take["plan_sha256"], digest(plan))
                self.assertEqual(take["snapshot_sha256"], digest(take["snapshot"]))
                # Receipts written before defaults were recorded verify the same keys, plus the newer
                # playback, rate and audio checks.
                result = self.verifier.verify(plan, take, take["snapshot"], 1000)
                self.assertEqual(result["keys_verified"], take["readback"]["keys_verified"])
                self.assertEqual(take["readback"]["keys_verified"], key_count(plan))
                self.assertEqual((result["playback_and_rates"], result["audio"]), ("verified", "verified"))

    def test_real_snapshot_detects_a_moved_key(self):
        plan, take = self.plans[0], copy.deepcopy(self.receipt["takes"][0])
        guid = take["bindings"]["camera"]["binding_id"]
        row = next(b for b in take["snapshot"]["bindings"] if b["binding_id"] == guid)
        channel = next(c for c in row["tracks"][0]["sections"][0]["channels"] if c["name"] == "Location.X")
        channel["keys"][2]["tick"] += 1000
        with self.assertRaisesRegex(RuntimeError, "camera.Location.X: key readback"):
            self.verifier.verify(plan, take, take["snapshot"], 1000)

    def test_real_rest_values_match_resolved_keys(self):
        for plan, take in zip(self.plans, self.receipt["takes"]):
            for binding in plan["bindings"]:
                if binding["kind"] == "text3d_glyphs":
                    continue
                record = take["bindings"][binding["role"]]
                for address, keys in binding["channels"].items():
                    native = spec.NATIVE[binding["kind"]][address]
                    track = native.get("channel", address)
                    rest = record["rest"][track if native["track"] == "transform" else address]
                    for planned, written in zip(keys, record["tracks"][track]):
                        self.assertTrue(math.isclose(author_mod.resolve(native["mode"], rest, planned["value"]),
                                                     written["value"], rel_tol=1e-9, abs_tol=1e-9))


if __name__ == "__main__":
    unittest.main()
