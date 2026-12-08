"""Tests for treatment_spec: briefs, passes, treatments, components and native plans.

Fixtures mirror the real UE 5.7.4 "Threshold" exploration (24 fps, frames 0..191, downbeat 96,
nine measured glyphs). Tests marked expectedFailure document defects found in review; each
names the defect, and should start passing (and lose the decorator) once it is fixed.

The RealWorkspaceTests class replays an existing exploration workspace when
UE_TREATMENT_EXPLORE_DIR points to it.
"""

import copy
import json
import math
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import treatment_spec as spec  # noqa: E402
from treatment_spec import SpecError  # noqa: E402

EXPLORE_DIR = os.environ.get("UE_TREATMENT_EXPLORE_DIR")
EXPLORE = Path(EXPLORE_DIR) if EXPLORE_DIR else None
GLYPH_Y = (-182.2584, -145.2584, -100.2584, -59.2584, -23.2584, 16.7416, 61.7416, 105.7416, 141.7416)
CAMERA = [-1150.0, 0.0, 104.0]
TITLE = [0, 0, 80]


# --------------------------------------------------------------------------- fixtures


def stage(measured=True):
    roles = {
        "camera": {"kind": "camera", "actor_label": "Camera", "location": list(CAMERA), "rotation": [0.0, 0.0, 0.0],
                   "settings": {"focal_length": 50.0, "aperture": 5.6, "focus_role": "title"}},
        "title": {"kind": "text3d_glyphs", "actor_label": "Title", "location": list(TITLE), "rotation": [0, 0, 0],
                  "settings": {"font_size": 48.0, "aim_height": 23}},
        "key": {"kind": "spot_light", "actor_label": "Key", "location": [-500.0, -650.0, 520.0],
                "rotation": [0.0, -26.9533, 52.4314], "settings": {"intensity": 1400.0, "aim_role": "title"}},
        "rim": {"kind": "spot_light", "actor_label": "Rim", "location": [520.0, 380.0, 430.0],
                "rotation": [0.0, -26.918, -143.8418], "settings": {"intensity": 700.0, "color": [1.0, 0.86, 0.72]}},
        "flag": {"kind": "mesh", "actor_label": "Flag", "location": [-225.0, 300.0, 291.0], "rotation": [0.0, 0.0, 0.0],
                 "scale": [0.02, 8.0, 8.0], "settings": {"hidden_in_camera": True}},
    }
    if measured:
        roles["title"]["settings"].update(glyph_offsets=[[0.0, y, 0.0] for y in GLYPH_Y],
                                          glyph_labels=[f"Title_G{i:02d}" for i in range(len(GLYPH_Y))])
        roles["camera"]["settings"].update(rest_focal_length=50.0, rest_aperture=5.6, rest_focus_distance=1150.0005)
        roles["key"]["settings"]["rest_intensity"] = 1400.0
        roles["rim"]["settings"]["rest_intensity"] = 700.0
    return {"map": "/Game/Treatments/Stage/ThresholdStage.ThresholdStage",
            "preset": "/Game/Treatments/Stage/Review720.Review720",
            "sound": "/Game/Treatments/Stage/ReferenceCue.ReferenceCue",
            "content_path": "/Game/Treatments/Threshold",
            "build": {"review_resolution": [1280, 720]},
            "roles": roles}


def brief(measured=True):
    return {
        "schema": spec.BRIEF_SCHEMA,
        "shot": "Threshold",
        "intent": "An end title held back through the intro that lands on the first downbeat.",
        "title_text": "THRESHOLD",
        "display_rate": {"numerator": 24, "denominator": 1},
        "tick_resolution": {"numerator": 24000, "denominator": 1},
        "frame_range": {"start_frame": 0, "end_frame_exclusive": 192},
        "beats": {"downbeat": 96},
        "protected": [
            {"id": "restraint", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 6,
             "why": "The intro must not give the title away."},
            {"id": "delivery", "kind": "legible_by", "beat": "downbeat", "tolerance_frames": 12},
            {"id": "end_card", "kind": "legible_hold", "min_frames": 48},
            {"id": "hit", "kind": "peak_motion_near", "beat": "downbeat", "tolerance_frames": 4},
            {"id": "wordmark", "kind": "note", "text": "Never distort or re-letter the word."},
        ],
        "references": [{"note": "Synthetic cue with a hard downbeat at 4 s.", "path": "reference-cue.wav"}],
        "audio": {"path": "reference-cue.wav", "origin_frame": 0},
        "notes": "Test fixture.",
        "stage": stage(measured),
    }


def stage_receipt(source=None, **overrides):
    """A treatment_stage receipt that measures the rest pose of `source` (default: the unmeasured brief)."""
    source = source or brief(measured=False)
    roles = {}
    for name, role in source["stage"]["roles"].items():
        label = role.get("actor_label", name)
        if role["kind"] == "text3d_glyphs":
            anchor = role["location"]
            members = [{"actor_label": f"{label}_G{i:02d}", "location": [anchor[0], anchor[1] + y, anchor[2]],
                        "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]} for i, y in enumerate(GLYPH_Y)]
            roles[name] = {"kind": role["kind"], "actor_label": label, "members": members,
                           "glyph_offsets": [[0.0, y, 0.0] for y in GLYPH_Y]}
            continue
        record = {"kind": role["kind"], "actor_label": label,
                  "location": [float(v) + 1e-9 for v in role["location"]],
                  "rotation": [float(v) for v in role["rotation"]], "scale": [1.0, 1.0, 1.0]}
        if role["kind"] == "camera":
            record.update(focal_length=50.0, aperture=5.599999904632568, focus_distance=1150.00048828125,
                          focus_method="<CameraFocusMethod.MANUAL: 1>")
        elif role["kind"].endswith("_light"):
            record["intensity"] = float(role["settings"]["intensity"])
        roles[name] = record
    receipt = {"schema": "ue-llm-toolkit.treatment-stage.v1", "status": "succeeded", "operation": "inspect_stage",
               "editor_pid": 1234, "launcher_completion": "verified", "roles": roles,
               "packages": {"map": {"object_path": source["stage"]["map"], "sha256": "0" * 64}}}
    receipt.update(overrides)
    return receipt


def use(name, from_=None, **params):
    item = {"use": name, "params": params}
    if from_ is not None:
        item["from"] = {"take": from_[0], "component": from_[1]}
    return item


def treatment(tid, *components, origin=None, **extra):
    return {"id": tid, "name": f"Treatment {tid}", "intent": "A test treatment.",
            "components": list(components), "origin": origin or {"kind": "proposal", "by": "agent"}, **extra}


def single(name, **params):
    return treatment("X", use(name, **params))


def pass_one_treatments():
    """The four real pass-01 treatments (Approach, Converge, Eclipse, Rack)."""
    proposal = {"kind": "proposal", "by": "agent"}
    return [
        treatment("A", use("camera.push", start="start", arrive="downbeat", distance=2600, rise=60, shape="in", settle=10),
                  use("light.key_swell", at="downbeat", floor=0.05, pre=0.18, ramp=60, snap=2), origin=dict(proposal),
                  mechanism="Camera travel carries the buildup.", watch_for="Pressure or a slow zoom?"),
        treatment("B", use("type.converge", land="downbeat", lead=14, spread=3.4, depth=180, stagger=1,
                           order="center_out", overshoot=0.05, settle=8, drift=0.3), origin=dict(proposal)),
        treatment("C", use("light.flag_sweep", clear="downbeat", release=4, travel=550, direction=-1, creep=0.22,
                           axis="Location.Y"), origin=dict(proposal)),
        treatment("D", use("camera.rack", land="downbeat", pull=5, soft_cm=260, f_stop=1.2, breathe=0.18),
                  use("camera.punch", at="downbeat", punch=0.12, decay=12), origin=dict(proposal)),
    ]


def pass_plan(treatments=None, **extra):
    return {"schema": spec.PASS_SCHEMA, "pass": 1, "question": "Which mechanism lands the downbeat hardest?",
            "treatments": treatments if treatments is not None else pass_one_treatments(), **extra}


def compile_one(t, b=None, pass_number=1, take_number=1):
    return spec.compile_treatment(t, b or brief(), pass_number, take_number)


def binding(plan, role):
    found = [b for b in plan["bindings"] if b["role"] == role]
    if len(found) != 1:
        raise AssertionError(f"plan has {len(found)} bindings for {role}")
    return found[0]


def frames(keys):
    return [k["frame"] for k in keys]


def values(keys):
    return [k["value"] for k in keys]


class PlanAssertions:
    def assert_keys_close(self, actual, expected, places=7):
        self.assertEqual([(k["frame"], k["interp"], k["tangent"]) for k in actual],
                         [(k["frame"], k["interp"], k["tangent"]) for k in expected])
        for got, want in zip(actual, expected):
            self.assertAlmostEqual(got["value"], want["value"], places=places, msg=f"frame {got['frame']}")

    def assert_plan_well_formed(self, plan):
        """Every key strictly increasing, inside the range, native, finite; claims match the bindings."""
        spec.validate_plan(plan)
        start = plan["frame_range"]["start_frame"]
        end = plan["frame_range"]["end_frame_exclusive"]
        tokens = set()
        for b in plan["bindings"]:
            for address, keys in b["channels"].items():
                label = f"{b['role']}.{address}"
                self.assertIn(address, spec.NATIVE[b["kind"]], label)
                self.assertTrue(1 <= len(keys) <= spec.MAX_KEYS_PER_CHANNEL, label)
                fs = frames(keys)
                self.assertTrue(all(a < c for a, c in zip(fs, fs[1:])), f"{label} frames {fs}")
                self.assertTrue(all(start <= f < end for f in fs), f"{label} frames {fs}")
                for k in keys:
                    self.assertEqual(set(k), {"frame", "value", "interp", "tangent"}, label)
                    self.assertIs(type(k["frame"]), int, label)
                    self.assertIs(type(k["value"]), float, label)
                    self.assertTrue(math.isfinite(k["value"]), label)
                    self.assertIn(k["interp"], spec.INTERPOLATIONS, label)
                    self.assertIn(k["tangent"], spec.TANGENTS, label)
                tokens.add(label)
            for setting, value in b["settings"].items():
                self.assertIn(setting, spec.SETTINGS[b["kind"]])
                tokens.add(f"{b['role']}.{setting}=")
        claims = [c for component in plan["provenance"]["components"] for c in component["claims"]]
        self.assertEqual(len(claims), len(set(claims)), "a claim appears twice")
        self.assertEqual(set(claims), tokens)
        self.assertEqual(spec.canonical(json.loads(spec.canonical(plan))), spec.canonical(plan))


# --------------------------------------------------------------------------- brief and stage


class BriefValidationTests(unittest.TestCase):
    def test_measured_and_unmeasured_briefs_are_valid_and_returned(self):
        for measured in (True, False):
            b = brief(measured)
            self.assertIs(spec.validate_brief(b), b)

    def test_optional_brief_fields_may_be_absent(self):
        b = brief()
        for field in ("title_text", "references", "audio", "notes"):
            del b[field]
        spec.validate_brief(b)
        b["stage"].pop("sound")
        b["stage"].pop("build")
        spec.validate_brief(b)

    def test_invalid_briefs_are_refused_with_spec_errors(self):
        def edit(fn):
            b = brief()
            fn(b)
            return b

        cases = {
            "schema": (lambda b: b.update(schema="ue-llm-toolkit.treatment-brief.v0"), "brief schema"),
            "missing field": (lambda b: b.pop("intent"), "missing intent"),
            "unknown field": (lambda b: b.update(colour="red"), "unknown fields colour"),
            "shot identifier": (lambda b: b.update(shot="Thresh old"), "shot must be an identifier"),
            "blank intent": (lambda b: b.update(intent="   "), "intent must be nonempty"),
            "zero rate": (lambda b: b["display_rate"].update(numerator=0), "display_rate numerator"),
            "bool rate": (lambda b: b["display_rate"].update(denominator=True), "display_rate denominator"),
            "ticks not whole": (lambda b: b.update(tick_resolution={"numerator": 1000, "denominator": 1}),
                                "whole multiple"),
            "ticks coarser": (lambda b: b.update(tick_resolution={"numerator": 12, "denominator": 1}),
                              "whole multiple"),
            "one frame": (lambda b: b["frame_range"].update(end_frame_exclusive=1), "at least two frames"),
            "range field": (lambda b: b["frame_range"].update(end_frame=3), "unknown fields end_frame"),
            "no beats": (lambda b: b.update(beats={}), "at least one frame"),
            "beat named start": (lambda b: b["beats"].update(start=3), "other than start/end"),
            "beat named end": (lambda b: b["beats"].update(end=3), "other than start/end"),
            "beat name": (lambda b: b["beats"].update({"2nd": 3}), "Beat names"),
            "float beat": (lambda b: b["beats"].update(downbeat=96.0), "beat downbeat must be an integer"),
            "bool beat": (lambda b: b["beats"].update(downbeat=True), "beat downbeat must be an integer"),
            "beat at end": (lambda b: b["beats"].update(downbeat=192), "outside the frame range"),
            "beat before": (lambda b: b["beats"].update(downbeat=-1), "outside the frame range"),
            "protected kind": (lambda b: b["protected"].append({"id": "x", "kind": "pretty"}), "protected kind"),
            "protected id": (lambda b: b["protected"].append({"id": "hit", "kind": "note", "text": "again"}),
                             "unique identifiers"),
            "protected beat": (lambda b: b["protected"].append(
                {"id": "x", "kind": "legible_by", "beat": "chorus"}), "unknown beat 'chorus'"),
            "protected missing": (lambda b: b["protected"].append({"id": "x", "kind": "legible_by"}),
                                  "missing beat"),
            "protected extra": (lambda b: b["protected"].append(
                {"id": "x", "kind": "note", "text": "t", "beat": "downbeat"}), "unknown fields beat"),
            "negative tolerance": (lambda b: b["protected"][0].update(tolerance_frames=-1), "tolerance_frames"),
            "hold zero": (lambda b: b["protected"][2].update(min_frames=0), "min_frames"),
            "blank note": (lambda b: b["protected"][4].update(text=""), "text must be nonempty"),
            "too many protected": (lambda b: b.update(protected=[{"id": f"n{i}", "kind": "note", "text": "t"}
                                                                 for i in range(33)]), "at most 32"),
            "long title": (lambda b: b.update(title_text="T" * 65), "title_text"),
            "reference both": (lambda b: b["references"].append({"note": "n", "path": "a", "url": "b"}),
                               "one path or url"),
            "reference neither": (lambda b: b["references"].append({"note": "n"}), "one path or url"),
            "audio origin": (lambda b: b["audio"].update(origin_frame=0.5), "audio origin_frame"),
            "audio missing": (lambda b: b["audio"].pop("origin_frame"), "missing origin_frame"),
        }
        for name, (fn, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.validate_brief(edit(fn))

    def test_protected_beats_may_name_start_and_end(self):
        b = brief()
        b["protected"].append({"id": "tail", "kind": "peak_motion_near", "beat": "end"})
        b["protected"].append({"id": "head", "kind": "not_legible_before", "beat": "start"})
        spec.validate_brief(b)


class StageValidationTests(unittest.TestCase):
    def test_invalid_stages_are_refused(self):
        def edit(fn):
            s = stage()
            fn(s)
            return s

        cases = {
            "engine map": (lambda s: s.update(map="/Engine/Maps/Entry.Entry"), "stage map"),
            "package only": (lambda s: s.update(preset="/Game/Treatments/Stage/Review720"), "stage preset"),
            "content dot": (lambda s: s.update(content_path="/Game/Treatments/Threshold.Threshold"), "content_path"),
            "content root": (lambda s: s.update(content_path="/Game"), "content_path"),
            "bad sound": (lambda s: s.update(sound="ReferenceCue"), "stage sound"),
            "no camera": (lambda s: s["roles"].pop("camera"), "include a camera"),
            "camera kind": (lambda s: s["roles"]["camera"].update(kind="mesh"), "must be a camera"),
            "role kind": (lambda s: s["roles"]["flag"].update(kind="blueprint"), "kind must be one of"),
            "role name": (lambda s: s["roles"].update({"2flag": s["roles"].pop("flag")}), "Role names"),
            "aliased actor": (lambda s: s["roles"]["flag"].update(
                actor_label=s["roles"]["camera"].get("actor_label", "camera")), "share actor label"),
            "aliased glyph": (lambda s: s["roles"]["flag"].update(
                actor_label=s["roles"]["title"].get("actor_label", "title") + "_G00"), "uses glyph actor label"),
            "location size": (lambda s: s["roles"]["flag"].update(location=[0, 0]), "list of 3 numbers"),
            "location nan": (lambda s: s["roles"]["flag"].update(location=[0, float("nan"), 0]), "finite number"),
            "location inf": (lambda s: s["roles"]["flag"].update(rotation=[0, float("inf"), 0]), "finite number"),
            "scale bool": (lambda s: s["roles"]["flag"].update(scale=[True, 1, 1]), "finite number"),
            "role field": (lambda s: s["roles"]["flag"].update(colour="black"), "unknown fields colour"),
            "setting name": (lambda s: s["roles"]["key"]["settings"].update(Intensity=3.0), "snake_case"),
            "setting value": (lambda s: s["roles"]["key"]["settings"].update(curve={"a": 1}), "scalar or a list"),
            "stage field": (lambda s: s.update(lights=[]), "unknown fields lights"),
        }
        for name, (fn, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.validate_stage(edit(fn))

    def test_engine_sound_assets_are_refused(self):
        # The stage tools import and read the reference sound from project Content only.
        s = stage()
        s["sound"] = "/Engine/EngineSounds/Silence.Silence"
        with self.assertRaisesRegex(SpecError, "stage sound"):
            spec.validate_stage(s)


# --------------------------------------------------------------------------- time references


class TimeReferenceTests(unittest.TestCase):
    def setUp(self):
        self.beats = spec.beat_table(brief())

    def test_beat_table_adds_start_and_last_frame(self):
        self.assertEqual(self.beats, {"start": 0, "end": 191, "downbeat": 96})
        b = brief()
        b["frame_range"] = {"start_frame": -24, "end_frame_exclusive": 48}
        b["beats"] = {"downbeat": 0, "hit2": 30}
        self.assertEqual(spec.beat_table(b), {"start": -24, "end": 47, "downbeat": 0, "hit2": 30})

    def test_references_resolve_to_display_frames(self):
        cases = {96: 96, 0: 0, -5: -5, "downbeat": 96, "downbeat+4": 100, "downbeat-4": 92, "downbeat+0": 96,
                 " downbeat + 12 ": 108, "start": 0, "start+1": 1, "end": 191, "end-191": 0,
                 "downbeat+999999": 96 + 999999}
        for value, expected in cases.items():
            with self.subTest(value=value):
                result = spec.resolve_time(value, self.beats, "t")
                self.assertEqual(result, expected)
                self.assertIs(type(result), int)

    def test_beat_names_with_digits_and_underscores(self):
        beats = {"start": 0, "end": 99, "hit2": 30, "drop_b": 50}
        self.assertEqual(spec.resolve_time("hit2+3", beats, "t"), 33)
        self.assertEqual(spec.resolve_time("drop_b-10", beats, "t"), 40)

    def test_unknown_and_malformed_references_are_refused(self):
        cases = {"chorus": "unknown beat 'chorus'", "Downbeat": "unknown beat", "chorus+4": "unknown beat",
                 "downbeat+": "cannot parse", "+4": "cannot parse", "4": "cannot parse", "": "cannot parse",
                 "downbeat*2": "cannot parse", "downbeat+-3": "cannot parse", "downbeat+1234567": "cannot parse",
                 "downbeat+4.5": "cannot parse", "downbeat\t+4": "cannot parse",
                 96.0: "frame number or a beat", True: "frame number or a beat", None: "frame number or a beat",
                 ("downbeat",): "frame number or a beat"}
        for value, message in cases.items():
            with self.subTest(value=value), self.assertRaisesRegex(SpecError, message):
                spec.resolve_time(value, self.beats, "t")

    def test_relative_times_drive_component_keys(self):
        plan = compile_one(single("camera.punch", at="downbeat-8", decay=4))
        keys = binding(plan, "camera")["channels"]["focal_length"]
        self.assertEqual(frames(keys), [0, 87, 88, 92])
        self.assertEqual(plan["provenance"]["components"][0]["params"]["at"], 88)
        with self.assertRaisesRegex(SpecError, r"X\.0:camera\.punch\.at: unknown beat 'drop'"):
            compile_one(single("camera.punch", at="drop+2"))


# --------------------------------------------------------------------------- components


class ComponentVocabularyTests(unittest.TestCase, PlanAssertions):
    def test_vocabulary_is_described_and_defaults_resolve(self):
        self.assertLessEqual({"camera.punch", "camera.push", "camera.rack", "light.flag_sweep", "light.key_swell",
                              "type.converge", "type.rise"}, set(spec.COMPONENTS))
        beats = spec.beat_table(brief())
        for name, component in spec.COMPONENTS.items():
            with self.subTest(name):
                info = component.describe()
                json.dumps(info, allow_nan=False)
                self.assertTrue(info["summary"].strip())
                self.assertTrue(set(info["qualities"]) <= {"buildup", "landing"})
                self.assertIn("landing", info["qualities"])
                for role in info["roles"]:
                    self.assertIn(role, stage()["roles"])
                for pname, param in component.params.items():
                    self.assertIn(param.kind, ("time", "number", "int", "choice", "bool"))
                    resolved = param.resolve(param.default, beats, pname)
                    if param.kind in ("int", "number"):
                        self.assertTrue(param.minimum <= resolved <= param.maximum, pname)
                    if param.kind == "choice":
                        self.assertIn(param.default, param.choices)

    def test_every_component_compiles_with_defaults(self):
        for name in spec.COMPONENTS:
            with self.subTest(name):
                plan = compile_one(single(name))
                self.assert_plan_well_formed(plan)
                component = plan["provenance"]["components"][0]
                self.assertEqual(component["use"], name)
                self.assertEqual(set(component["params"]), set(spec.COMPONENTS[name].params))
                self.assertEqual(component["qualities"], spec.COMPONENTS[name].qualities)
                self.assertTrue(component["claims"], f"{name} with defaults wrote nothing")
                self.assertEqual(spec.digest(compile_one(single(name))), spec.digest(plan))

    def test_every_component_compiles_or_refuses_cleanly_at_parameter_edges(self):
        """Each documented extreme either compiles to valid keys or raises SpecError, never anything else."""
        compiled = refused = 0
        for name, component in spec.COMPONENTS.items():
            for pname, param in component.params.items():
                if param.kind in ("int", "number"):
                    edges = [param.minimum, param.maximum]
                    if param.kind == "int":
                        edges += [param.minimum + 1, param.maximum - 1]
                elif param.kind == "choice":
                    edges = list(param.choices)
                else:
                    edges = ["start", "start+1", "start+2", "downbeat-1", "downbeat+1", "end-1", "end"]
                for value in edges:
                    with self.subTest(component=name, param=pname, value=value):
                        try:
                            plan = compile_one(single(name, **{pname: value}))
                        except SpecError:
                            refused += 1
                            continue
                        compiled += 1
                        self.assert_plan_well_formed(plan)
                        self.assertEqual(spec.digest(compile_one(single(name, **{pname: value}))), spec.digest(plan))
        self.assertGreater(compiled, 100)
        self.assertGreater(refused, 0)

    def test_out_of_range_and_wrongly_typed_parameters_are_refused(self):
        cases = [("camera.push", {"distance": -1}, "distance must be >= 0"),
                 ("camera.push", {"distance": 20001}, "distance must be <= 20000"),
                 ("camera.push", {"distance": "far"}, "distance must be a finite number"),
                 ("camera.push", {"distance": float("nan")}, "finite number"),
                 ("camera.push", {"distance": True}, "finite number"),
                 ("camera.push", {"settle": 49}, "settle must be an integer"),
                 ("camera.push", {"settle": 2.0}, "settle must be an integer"),
                 ("camera.push", {"shape": "ease"}, "shape must be one of"),
                 ("camera.push", {"arrive": "chorus"}, "unknown beat"),
                 ("type.converge", {"order": "random"}, "order must be one of"),
                 ("light.flag_sweep", {"axis": "Rotation.Z"}, "axis must be one of"),
                 ("light.flag_sweep", {"direction": 0}, "direction must be one of"),
                 ("camera.rack", {"f_stop": 0.5}, "f_stop must be >= 0.7")]
        for name, params, message in cases:
            with self.subTest(name=name, params=params), self.assertRaisesRegex(SpecError, message):
                compile_one(single(name, **params))

    def test_unknown_parameters_are_refused_before_compiling(self):
        with self.assertRaisesRegex(SpecError, "unknown params speed for camera.push"):
            compile_one(single("camera.push", speed=3))


class ComponentBehaviourTests(unittest.TestCase, PlanAssertions):
    def test_camera_push_default_travels_along_x_into_rest(self):
        plan = compile_one(single("camera.push"))
        camera = binding(plan, "camera")
        self.assertEqual(list(camera["channels"]), ["Location.X"])
        self.assertEqual(camera["channels"]["Location.X"], [spec.flat(0, -900.0), spec.flat(96, 0.0)])

    def test_camera_push_matches_the_real_approach_take(self):
        plan = compile_one(pass_one_treatments()[0])
        channels = binding(plan, "camera")["channels"]
        self.assertEqual([(k["frame"], k["value"], k["tangent"]) for k in channels["Location.X"]],
                         [(0, -2600.0, "user"), (67, -1872.0, "auto"), (96, 0.0, "auto"), (99, 39.0, "auto"),
                          (106, 0.0, "user")])
        self.assertEqual(frames(channels["Location.Z"]), [0, 67, 96])
        self.assertAlmostEqual(channels["Location.Z"][1]["value"], 43.2)
        self.assertEqual(frames(binding(plan, "key")["channels"]["intensity"]), [0, 34, 94, 96])

    def test_camera_push_rise_and_drift_add_channels_that_end_at_rest(self):
        plan = compile_one(single("camera.push", rise=-40, drift=25, shape="out"))
        channels = binding(plan, "camera")["channels"]
        self.assertEqual(sorted(channels), ["Location.X", "Location.Y", "Location.Z"])
        self.assertEqual(channels["Location.Z"][0]["value"], -40.0)
        self.assertEqual(channels["Location.Y"][0]["value"], 25.0)
        for keys in channels.values():
            self.assertEqual(keys[-1]["frame"], 96)
            self.assertEqual(keys[-1]["value"], 0.0)

    def test_camera_push_must_arrive_after_it_starts(self):
        with self.assertRaisesRegex(SpecError, "arrive after it starts"):
            compile_one(single("camera.push", start="downbeat", arrive="downbeat"))

    def test_camera_push_every_documented_settle_compiles(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:689 (camera_push): settle=1 puts the overshoot key at
        # arrive + max(1, settle // 3) == arrive + 1 and the settle key at arrive + settle == arrive + 1,
        # so a documented value (settle in [0, 48]) fails with "key frames must strictly increase".
        for settle in range(0, 49):
            with self.subTest(settle=settle):
                self.assert_plan_well_formed(compile_one(single("camera.push", settle=settle)))

    def test_camera_push_travels_along_the_camera_view_axis(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:683 (camera_push): 'distance' is documented as "cm along its view axis"
        # but is always written to world Location.X; with a camera yawed 90 degrees (looking along +Y)
        # the take slides the camera sideways instead of backing it away from the title.
        b = brief()
        b["stage"]["roles"]["camera"]["rotation"] = [0.0, 0.0, 90.0]
        channels = binding(compile_one(single("camera.push", distance=900), b), "camera")["channels"]
        start = [channels.get(f"Location.{axis}", [{"value": 0.0}])[0]["value"] for axis in "XYZ"]
        for got, want in zip(start, [0.0, -900.0, 0.0]):
            self.assertAlmostEqual(got, want, places=3)

    def test_camera_punch_holds_then_kicks_on_the_beat(self):
        keys = binding(compile_one(single("camera.punch")), "camera")["channels"]["focal_length"]
        self.assert_keys_close(keys, [spec.flat(0, 1.0), spec.key(95, 1.0, "constant"), spec.key(96, 1.14),
                                      spec.flat(106, 1.0)])
        with self.assertRaisesRegex(SpecError, "one frame before the hit"):
            compile_one(single("camera.punch", at="start+1"))

    def test_camera_rack_focuses_on_the_measured_title_distance(self):
        plan = compile_one(single("camera.rack"))
        camera = binding(plan, "camera")
        # Focus returns exactly to the measured rest focus distance when the stage provides one.
        sharp = 1150.0005  # the measured rest focus distance in the stage receipt
        keys = camera["channels"]["focus_distance"]
        self.assertEqual(frames(keys), [0, 90, 96, 99])
        self.assertEqual(values(keys)[:2], [220.0, 220.0])
        self.assertAlmostEqual(keys[2]["value"], sharp)
        self.assertAlmostEqual(keys[3]["value"], sharp)
        self.assertEqual(camera["settings"], {"aperture": 1.4})
        self.assertIn("camera.aperture=", plan["provenance"]["components"][0]["claims"])

    def test_camera_rack_breathing_and_explicit_subject(self):
        keys = binding(compile_one(single("camera.rack", breathe=0.5, subject_cm=1000, pull=5)),
                       "camera")["channels"]["focus_distance"]
        # The pull takes exactly `pull` frames (91 -> 96), also when focus breathes beforehand.
        self.assertEqual(frames(keys), [0, 91, 96, 98])
        self.assertEqual(values(keys), [220.0, 610.0, 1000.0, 1000.0])

    def test_camera_rack_landing_on_the_last_frame_keeps_one_key_per_frame(self):
        plan = compile_one(single("camera.rack", land="end"))
        self.assert_plan_well_formed(plan)
        self.assertEqual(frames(binding(plan, "camera")["channels"]["focus_distance"]), [0, 185, 191])

    def test_type_converge_snaps_every_glyph_into_alignment(self):
        plan = compile_one(single("type.converge"))
        title = binding(plan, "title")
        self.assertEqual(sorted(title["channels"]), [spec.glyph_address(i, "Location.Y") for i in range(9)])
        lands = {}
        for i, y in enumerate(GLYPH_Y):
            keys = title["channels"][spec.glyph_address(i, "Location.Y")]
            self.assertAlmostEqual(keys[0]["value"], y * 1.6)
            self.assertEqual(keys[-1]["value"], 0.0)
            self.assertEqual(keys[-1]["tangent"], "user")
            overshoot = keys[-2]["value"]
            self.assertAlmostEqual(overshoot, -y * 1.6 * 0.06)
            lands[i] = keys[-1]["frame"] - 8
        self.assertEqual(max(lands.values()), 96)
        self.assertEqual(min(lands, key=lands.get), 4, "center_out lands the centre glyph first")

    def test_type_converge_orders(self):
        def lands(order):
            title = binding(compile_one(single("type.converge", order=order, lead=10)), "title")
            return [title["channels"][spec.glyph_address(i, "Location.Y")][-1]["frame"] - 8 for i in range(9)]

        self.assertEqual(lands("left_to_right"), [96 - 2 * (8 - i) for i in range(9)])
        self.assertEqual(lands("right_to_left"), [96 - 2 * i for i in range(9)])
        self.assertEqual(lands("together"), [96] * 9)
        outside = lands("outside_in")
        self.assertEqual(outside[0], outside[8])
        self.assertEqual(max(outside), outside[4])

    def test_type_converge_center_out_stagger_is_frames_between_landings(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:659/662 (order_rank): center_out and outside_in ranks step by 2
        # (round(abs(i - center) * 2)), so successive landing groups are 2 x stagger frames apart while
        # 'stagger' is documented as "Frames between letters landing". The real take 01-B (stagger 1)
        # lands its centre glyph at frame 88 rather than 92.
        title = binding(compile_one(single("type.converge", stagger=3, lead=10)), "title")
        lands = sorted({title["channels"][spec.glyph_address(i, "Location.Y")][-1]["frame"] - 8 for i in range(9)})
        self.assertEqual(lands, [84, 87, 90, 93, 96])

    def test_type_converge_depth_drift_and_determinism(self):
        params = dict(depth=180, drift=0.3, lead=14, stagger=1, spread=3.4, overshoot=0.05)
        plan = compile_one(single("type.converge", **params))
        title = binding(plan, "title")
        self.assertEqual(len(title["channels"]), 18)
        g00 = title["channels"]["g00.Location.Y"]
        self.assertEqual(g00[0]["frame"], 0)
        self.assertAlmostEqual(g00[1]["value"], g00[0]["value"] * 0.7)
        depths = [title["channels"][spec.glyph_address(i, "Location.X")][0]["value"] for i in range(9)]
        self.assertEqual([d > 0 for d in depths], [i % 2 == 1 for i in range(9)])
        self.assertEqual(spec.digest(compile_one(single("type.converge", **params))), spec.digest(plan))

    def test_type_converge_without_spread_or_depth_writes_no_channels(self):
        plan = compile_one(single("type.converge", spread=1, depth=0))
        self.assertEqual([b["role"] for b in plan["bindings"]], ["camera"])
        self.assertEqual(plan["provenance"]["components"][0]["claims"], [])

    def test_glyph_components_require_a_measured_stage(self):
        for name in ("type.converge", "type.rise"):
            with self.subTest(name), self.assertRaisesRegex(SpecError, "glyph_offsets from the stage receipt"):
                compile_one(single(name), brief(measured=False))

    def test_glyph_components_refuse_a_lead_before_the_shot(self):
        with self.assertRaisesRegex(SpecError, "reduce lead or stagger"):
            compile_one(single("type.converge", lead=90))
        with self.assertRaisesRegex(SpecError, "type.rise lead starts before the shot"):
            compile_one(single("type.rise", land="start+5"))

    def test_type_rise_sets_letters_left_to_right(self):
        title = binding(compile_one(single("type.rise")), "title")
        self.assertEqual(sorted(title["channels"]), [spec.glyph_address(i, "Location.Z") for i in range(9)])
        last = title["channels"]["g08.Location.Z"]
        self.assertEqual(frames(last), [86, 93, 96, 98, 102])
        self.assertEqual(last[0]["value"], -60.0)
        self.assertAlmostEqual(last[3]["value"], 7.2)
        self.assertEqual(title["channels"]["g00.Location.Z"][2]["frame"], 80)

    def test_flag_sweep_creeps_then_clears_to_rest(self):
        keys = binding(compile_one(single("light.flag_sweep")), "flag")["channels"]["Location.Y"]
        self.assertEqual(keys, [spec.flat(0, 700.0), spec.key(92, 574.0), spec.flat(96, 0.0)])
        plan = compile_one(single("light.flag_sweep", creep=0, direction=-1, axis="Location.Z"))
        self.assertEqual(binding(plan, "flag")["channels"],
                         {"Location.Z": [spec.flat(0, -700.0), spec.flat(96, 0.0)]})

    def test_camera_orbit_keeps_radius_and_faces_the_title(self):
        if "camera.orbit" not in spec.COMPONENTS:
            self.skipTest("camera.orbit is not in this vocabulary")
        for angle, shape in ((35.0, "in_out"), (-120.0, "out"), (170.0, "linear")):
            with self.subTest(angle=angle, shape=shape):
                plan = compile_one(single("camera.orbit", angle=angle, shape=shape, samples=8))
                channels = binding(plan, "camera")["channels"]
                self.assertEqual(sorted(channels), ["Location.X", "Location.Y", "Rotation.Z"])
                radius = math.hypot(CAMERA[0] - TITLE[0], CAMERA[1] - TITLE[1])
                for kx, ky, kz in zip(channels["Location.X"], channels["Location.Y"], channels["Rotation.Z"]):
                    self.assertEqual(kx["frame"], ky["frame"])
                    x, y = CAMERA[0] + kx["value"], CAMERA[1] + ky["value"]
                    self.assertAlmostEqual(math.hypot(x - TITLE[0], y - TITLE[1]), radius, places=6)
                    yaw = math.degrees(math.atan2(TITLE[1] - y, TITLE[0] - x))
                    self.assertAlmostEqual((yaw - kz["value"] + 180) % 360 - 180, 0.0, places=6)
                self.assertAlmostEqual(channels["Rotation.Z"][0]["value"], angle)
                for keys in channels.values():
                    self.assertEqual((keys[0]["frame"], keys[0]["tangent"]), (0, "user"))
                    self.assertEqual((keys[-1]["frame"], keys[-1]["tangent"]), (96, "user"))
                    self.assertAlmostEqual(keys[-1]["value"], 0.0, places=9)
        with self.assertRaisesRegex(SpecError, "arrive after it starts"):
            compile_one(single("camera.orbit", start="downbeat", arrive="downbeat"))
        b = brief()
        b["stage"]["roles"]["camera"]["location"] = [0.0, 0.5, 300.0]
        with self.assertRaisesRegex(SpecError, "camera away from the title"):
            compile_one(single("camera.orbit"), b)

    def test_camera_orbit_starts_at_its_start_angle_when_samples_exceed_the_span(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:883-893 (camera_orbit): sample frames are rounded, so with more samples
        # than frames (samples=6 over 2 frames) several samples share a frame and dedupe() keeps the LAST
        # one. The flat start key is replaced by the u=1/6 sample: the take starts at 32.4 deg with an auto
        # tangent instead of the documented 35 deg. Suggested fix: n = min(samples, arrive - start), or
        # refuse samples > arrive - start, or keep the first key on the start frame.
        if "camera.orbit" not in spec.COMPONENTS:
            self.skipTest("camera.orbit is not in this vocabulary")
        keys = binding(compile_one(single("camera.orbit", start="downbeat-2", samples=6)),
                       "camera")["channels"]["Rotation.Z"]
        self.assertEqual((keys[0]["frame"], keys[0]["tangent"]), (94, "user"))
        self.assertAlmostEqual(keys[0]["value"], 35.0)

    def test_type_stand_raises_every_letter_to_upright(self):
        if "type.stand" not in spec.COMPONENTS:
            self.skipTest("type.stand is not in this vocabulary")
        title = binding(compile_one(single("type.stand")), "title")
        self.assertEqual(sorted(title["channels"]), [spec.glyph_address(i, "Rotation.Y") for i in range(9)])
        for i in range(9):
            keys = title["channels"][spec.glyph_address(i, "Rotation.Y")]
            land = 96 - 2 * (8 - i)
            self.assertEqual(keys[0], spec.flat(0, -88.0))
            self.assertEqual(keys[-1], spec.flat(land + 6, 0.0))
            self.assertIn(land, frames(keys))
        last = title["channels"]["g08.Rotation.Y"]
        self.assertEqual(frames(last), [0, 88, 94, 96, 98, 102])
        self.assertAlmostEqual(last[4]["value"], 88.0 * 0.08)
        with self.assertRaisesRegex(SpecError, "type.stand lead starts before the shot"):
            compile_one(single("type.stand", land="start+3"))

    def test_key_swell_ramps_from_floor(self):
        keys = binding(compile_one(single("light.key_swell")), "key")["channels"]["intensity"]
        self.assertEqual(frames(keys), [0, 46, 94, 96])
        self.assertEqual(values(keys), [0.08, 0.08, 0.25, 1.0])
        keys = binding(compile_one(single("light.key_swell", ramp=0)), "key")["channels"]["intensity"]
        self.assertEqual(frames(keys), [0, 94, 96])
        keys = binding(compile_one(single("light.key_swell", at="start+2")), "key")["channels"]["intensity"]
        self.assertEqual(keys, [spec.flat(0, 0.25), spec.flat(2, 1.0)])
        if "light" in spec.COMPONENTS["light.key_swell"].params:
            plan = compile_one(single("light.key_swell", light="rim"))
            self.assertEqual([b["role"] for b in plan["bindings"]], ["camera", "rim"])
            self.assertEqual(plan["provenance"]["components"][0]["claims"], ["rim.intensity"])
            with self.assertRaisesRegex(SpecError, "no 'fill' role"):
                compile_one(single("light.key_swell", light="fill"))

    def test_key_swell_without_room_is_refused(self):
        with self.assertRaisesRegex(SpecError, "outside the range"):
            compile_one(single("light.key_swell", at="start+1"))

    def test_keys_after_the_range_are_refused(self):
        with self.assertRaisesRegex(SpecError, r"key at frame 192 is outside the range"):
            compile_one(single("camera.punch", decay=96))

    def test_choice_parameters_refuse_booleans(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:297 (Param.resolve, kind 'choice'): `value in self.choices` uses ==, so
        # light.flag_sweep accepts direction=true (True == 1) and records `true` in the plan provenance.
        with self.assertRaises(SpecError):
            compile_one(single("light.flag_sweep", direction=True))

    def test_ease_and_snap_shapes(self):
        self.assertEqual(spec.ease_keys(0, 0.0, 10, 1.0, "linear"),
                         [spec.key(0, 0.0, "linear"), spec.key(10, 1.0, "linear")])
        self.assertEqual(frames(spec.ease_keys(0, 0.0, 10, 1.0, "out")), [0, 3, 10])
        self.assertEqual(frames(spec.ease_keys(0, 0.0, 1, 1.0, "out")), [0, 1])
        self.assertEqual(frames(spec.ease_keys(0, 0.0, 10, 1.0, "in")), [0, 7, 10])
        with self.assertRaisesRegex(SpecError, "end after its start"):
            spec.ease_keys(5, 0.0, 5, 1.0, "in_out")
        with self.assertRaisesRegex(SpecError, "Unknown ease shape"):
            spec.ease_keys(0, 0.0, 5, 1.0, "bounce")
        with self.assertRaisesRegex(SpecError, "two frames of lead and settle"):
            spec.snap_keys(10, 1.0, 0.0, 1, 0.1, 4)
        self.assertEqual(spec.snap_keys(10, 1.0, 0.0, 4, 0, 4)[-1], spec.flat(10, 0.0))
        self.assertEqual(frames(spec.snap_keys(10, 1.0, 0.0, 4, 0.1, 2)), [6, 9, 10, 11, 12])
        self.assertEqual(spec.dedupe([spec.key(3, 1.0), spec.key(1, 2.0), spec.key(3, 4.0)]),
                         [spec.key(1, 2.0), spec.key(3, 4.0)])


# --------------------------------------------------------------------------- treatments, origins, passes


class TreatmentValidationTests(unittest.TestCase):
    def test_valid_treatments(self):
        for t in pass_one_treatments():
            spec.validate_treatment(t)
        spec.validate_treatment(treatment("Hyb1", use("camera.push"), {"use": "camera.punch"}))
        spec.validate_treatment(treatment("Z", {"use": "camera.punch", "why": "Lens hit."}))
        spec.validate_treatment(treatment("Abcdefghijklmnop", use("camera.push")))

    def test_invalid_treatments_are_refused(self):
        def edit(fn):
            t = treatment("A", use("camera.push"))
            fn(t)
            return t

        cases = {
            "lowercase id": (lambda t: t.update(id="a"), "start with a capital"),
            "long id": (lambda t: t.update(id="A" * 17), "start with a capital"),
            "id type": (lambda t: t.update(id=1), "start with a capital"),
            "long name": (lambda t: t.update(name="N" * 81), "name must be nonempty"),
            "blank intent": (lambda t: t.update(intent=""), "intent must be nonempty"),
            "long mechanism": (lambda t: t.update(mechanism="m" * 601), "mechanism"),
            "unknown field": (lambda t: t.update(score=3), "unknown fields score"),
            "no components": (lambda t: t.update(components=[]), "1 to 12 components"),
            "many components": (lambda t: t.update(components=[use("camera.punch")] * 13), "1 to 12 components"),
            "components type": (lambda t: t.update(components={"use": "camera.push"}), "1 to 12 components"),
            "unknown component": (lambda t: t.update(components=[{"use": "camera.teleport"}]),
                                  r"unknown component 'camera.teleport'\. Known: .*camera\.punch"),
            "component field": (lambda t: t.update(components=[{"use": "camera.push", "weight": 1}]),
                                "unknown fields weight"),
            "params type": (lambda t: t.update(components=[{"use": "camera.push", "params": [1]}]),
                            "params must be an object"),
            "from take": (lambda t: t.update(components=[use("camera.push", from_=("1-A", 0))]),
                          "from.take must be a take id"),
            "from component": (lambda t: t.update(components=[use("camera.push", from_=("01-A", 12))]),
                               "from.component"),
            "from field": (lambda t: t.update(components=[{"use": "camera.push",
                                                           "from": {"take": "01-A", "component": 0, "x": 1}}]),
                           "unknown fields x"),
            "blank why": (lambda t: t.update(components=[{"use": "camera.push", "why": " "}]), "why"),
        }
        for name, (fn, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.validate_treatment(edit(fn))

    def test_unhashable_component_names_are_spec_errors(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:408 (validate_component_use): `use["use"] in COMPONENTS` raises
        # TypeError (unhashable list) instead of SpecError for {"use": ["camera.push"]}.
        with self.assertRaises(SpecError):
            spec.validate_component_use({"use": ["camera.push"]}, "c")

    def test_non_string_take_references_are_spec_errors(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:415 (validate_component_use): TAKE_ID.fullmatch(5) raises TypeError
        # instead of SpecError when from.take is not a string (same pattern at :568 in validate_plan).
        with self.assertRaises(SpecError):
            spec.validate_component_use({"use": "camera.push", "from": {"take": 5, "component": 0}}, "c")

    def test_unhashable_protected_kinds_are_spec_errors(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:111 (validate_protected): `item.get("kind") in PROTECTED_KINDS` raises
        # TypeError for a list kind (and :119 does the same for a list beat) instead of SpecError.
        b = brief()
        b["protected"].append({"id": "x", "kind": ["note"], "text": "t"})
        with self.assertRaises(SpecError):
            spec.validate_brief(b)


class OriginTests(unittest.TestCase):
    def hybrid(self, parents=("01-B", "01-C"), sources=("01-B", "01-C"), **origin):
        components = [use("type.converge", from_=(sources[0], 0))]
        components += [use("light.flag_sweep", from_=(take, 0)) for take in sources[1:]]
        return treatment("H", *components, origin={"kind": "hybrid", "by": "director", "parents": list(parents),
                                                   "reason": "Converge the letters inside the eclipse.", **origin})

    def test_valid_origins(self):
        spec.validate_treatment(treatment("A", use("camera.push"), origin={"kind": "proposal", "by": "artist",
                                                                           "note": "From the brief."}))
        varied = use("camera.push", distance=1200)
        varied["from"] = {"take": "01-A", "component": 0}
        spec.validate_treatment(treatment("V", varied, origin={
            "kind": "variation", "by": "agent", "parents": ["01-A"], "reason": "Longer travel.",
            "direction": "notes/pass-01.json#01-A"}))
        spec.validate_treatment(self.hybrid())
        spec.validate_treatment(self.hybrid(parents=("01-B", "01-C", "01-D")))

    def test_a_variation_must_reuse_its_parent(self):
        with self.assertRaisesRegex(SpecError, "must reuse at least one component of its parent"):
            spec.validate_treatment(treatment("V", use("camera.punch"), origin={
                "kind": "variation", "by": "agent", "parents": ["02-V1"], "reason": "A new accent."}))

    def test_invalid_origins_are_refused(self):
        variation = {"kind": "variation", "by": "agent", "parents": ["01-A"], "reason": "r"}
        cases = {
            "kind": ({"kind": "remix", "by": "agent"}, "origin kind must be one of"),
            "author": ({"kind": "proposal", "by": "robot"}, "origin.by must be one of"),
            "proposal parents": ({"kind": "proposal", "by": "agent", "parents": ["01-A"]}, "unknown fields parents"),
            "variation reason": ({**variation, "reason": ""}, "reason must be nonempty"),
            "variation two": ({**variation, "parents": ["01-A", "01-B"]}, "a variation has one parent"),
            "no parents": ({**variation, "parents": []}, "distinct take ids"),
            "duplicate": ({**variation, "parents": ["01-A", "01-A"]}, "distinct take ids"),
            "bad id": ({**variation, "parents": ["1-A"]}, "distinct take ids"),
            "lower id": ({**variation, "parents": ["01-a"]}, "distinct take ids"),
            "long direction": ({**variation, "direction": "d" * 301}, "direction reference"),
            "missing reason": ({"kind": "variation", "by": "agent", "parents": ["01-A"]}, "missing reason"),
            "not object": ("proposal", "origin kind must be one of"),
        }
        for name, (origin, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.validate_treatment(treatment("A", use("camera.push"), origin=origin))

    def test_hybrid_needs_two_parents(self):
        with self.assertRaisesRegex(SpecError, "a hybrid needs two or more parents"):
            spec.validate_treatment(self.hybrid(parents=("01-B",), sources=("01-B",)))

    def test_hybrid_must_draw_components_from_two_declared_parents(self):
        with self.assertRaisesRegex(SpecError, "draw components from at least two of its declared parents"):
            spec.validate_treatment(self.hybrid(sources=("01-B",)))
        with self.assertRaisesRegex(SpecError, "draw components from at least two"):
            spec.validate_treatment(self.hybrid(sources=("01-B", "01-D")))
        lineage_free = self.hybrid()
        for component in lineage_free["components"]:
            component.pop("from")
        with self.assertRaisesRegex(SpecError, "draw components from at least two"):
            spec.validate_treatment(lineage_free)

    def test_hybrid_compiles_with_lineage_in_provenance(self):
        h = self.hybrid()
        plan = compile_one(h, take_number=5)
        provenance = plan["provenance"]
        self.assertEqual(provenance["origin"], h["origin"])
        self.assertEqual([c.get("from") for c in provenance["components"]],
                         [{"take": "01-B", "component": 0}, {"take": "01-C", "component": 0}])
        self.assertEqual(plan["sequence"], "/Game/Treatments/Threshold/Threshold_005.Threshold_005")
        self.assertEqual(sorted(b["role"] for b in plan["bindings"]), ["camera", "flag", "title"])


class PassTests(unittest.TestCase):
    def test_pass_one_is_valid_and_returned(self):
        plan = pass_plan(divergence="enforced", notes="n", brief_sha256="a" * 64)
        self.assertIs(spec.validate_pass(plan), plan)
        spec.validate_pass(plan, brief_sha256="a" * 64)
        self.assertEqual(spec.take_id(1, "A"), "01-A")
        self.assertEqual(spec.take_id(12, "Hyb1"), "12-Hyb1")
        self.assertRegex(spec.take_id(99, "Z"), spec.TAKE_ID)

    def test_invalid_passes_are_refused(self):
        cases = {
            "schema": (dict(schema="ue-llm-toolkit.treatment-pass.v0"), "pass schema"),
            "zero": ({"pass": 0}, "pass number"),
            "hundred": ({"pass": 100}, "pass number"),
            "question": (dict(question=""), "pass question"),
            "empty": (dict(treatments=[]), "1 to 8 treatments"),
            "nine": (dict(treatments=[treatment(chr(65 + i), use("camera.punch")) for i in range(9)]),
                     "1 to 8 treatments"),
            "duplicate": (dict(treatments=[treatment("A", use("camera.push")), treatment("A", use("camera.rack"))]),
                          "unique within a pass"),
            "divergence": (dict(divergence="maybe"), "enforced or waived"),
            "unknown": (dict(budget=3), "unknown fields budget"),
            "bad treatment": (dict(treatments=[treatment("A", {"use": "camera.zoom"})]), "unknown component"),
        }
        for name, (changes, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.validate_pass({**pass_plan(), **changes})

    def test_pass_must_match_the_brief_it_was_planned_against(self):
        with self.assertRaisesRegex(SpecError, "different brief"):
            spec.validate_pass(pass_plan(brief_sha256="a" * 64), brief_sha256="b" * 64)
        with self.assertRaisesRegex(SpecError, "different brief"):
            spec.validate_pass(pass_plan(), brief_sha256="b" * 64)


class DivergenceTests(unittest.TestCase):
    def test_pass_one_treatments_share_nothing(self):
        rows = spec.enforce_divergence(pass_plan(divergence="enforced"))
        self.assertEqual([r["pair"] for r in rows],
                         [["A", "B"], ["A", "C"], ["A", "D"], ["B", "C"], ["B", "D"], ["C", "D"]])
        for row in rows:
            self.assertEqual((row["component_overlap"], row["shared_buildup"], row["shared_landing"],
                              row["variation"]), (0.0, [], [], False))

    def test_overlap_and_shared_qualities(self):
        plan = pass_plan([treatment("A", use("camera.push"), use("light.key_swell")),
                          treatment("B", use("camera.push"), use("camera.punch")),
                          treatment("C", use("camera.rack"))])
        rows = {tuple(r["pair"]): r for r in spec.divergence(plan)}
        self.assertEqual(rows[("A", "B")]["component_overlap"], round(1 / 3, 3))
        self.assertEqual(rows[("A", "B")]["shared_buildup"], ["approach"])
        self.assertEqual(rows[("A", "B")]["shared_landing"], ["camera arrival"])
        self.assertEqual(rows[("A", "C")]["component_overlap"], 0.0)
        self.assertFalse(any(r["variation"] for r in rows.values()))

    def test_identical_mechanisms_are_refused_unless_labelled(self):
        same = [treatment("A", use("camera.push", distance=900)), treatment("B", use("camera.push", distance=2600))]
        for divergence in ({}, {"divergence": "enforced"}):
            with self.subTest(divergence), self.assertRaisesRegex(SpecError, "Treatments A and B use the same"):
                spec.enforce_divergence(pass_plan(copy.deepcopy(same), **divergence))
        rows = spec.enforce_divergence(pass_plan(copy.deepcopy(same), divergence="waived"))
        self.assertTrue(rows[0]["variation"])
        labelled = copy.deepcopy(same)
        labelled[1]["origin"] = {"kind": "variation", "by": "director", "parents": ["01-A"], "reason": "Farther."}
        self.assertTrue(spec.enforce_divergence(pass_plan(labelled))[0]["variation"])

    def test_component_order_and_duplicates_do_not_hide_a_variation(self):
        plan = pass_plan([treatment("A", use("camera.push"), use("camera.punch")),
                          treatment("B", use("camera.punch"), use("camera.push", distance=10))])
        with self.assertRaisesRegex(SpecError, "same components"):
            spec.enforce_divergence(plan)


# --------------------------------------------------------------------------- compile


class CompileTests(unittest.TestCase, PlanAssertions):
    def test_pass_one_compiles_to_native_takes(self):
        b = brief()
        for number, t in enumerate(pass_one_treatments(), 1):
            with self.subTest(t["id"]):
                plan = spec.compile_treatment(t, b, 1, number)
                self.assert_plan_well_formed(plan)
                self.assertEqual(plan["take"], f"01-{t['id']}")
                self.assertEqual(plan["take_number"], number)
                self.assertEqual(plan["sequence"], f"/Game/Treatments/Threshold/Threshold_{number:03d}."
                                                   f"Threshold_{number:03d}")
                self.assertEqual(plan["map"], b["stage"]["map"])
                self.assertEqual(plan["sound"], b["stage"]["sound"])
                self.assertEqual(plan["audio_origin_frame"], 0)
                self.assertEqual(plan["camera_role"], "camera")
                roles = [x["role"] for x in plan["bindings"]]
                self.assertEqual(roles, sorted(roles))
                self.assertIn("camera", roles)
                self.assertEqual(plan["provenance"]["treatment_sha256"], spec.digest(t))
                self.assertEqual(plan["provenance"]["beats"], {"start": 0, "end": 191, "downbeat": 96})
                for x in plan["bindings"]:
                    self.assertEqual(x["actor_label"], b["stage"]["roles"][x["role"]]["actor_label"])

    def test_title_only_take_still_binds_the_camera(self):
        plan = compile_one(pass_one_treatments()[1])
        self.assertEqual([(x["role"], x["channels"], x["settings"]) for x in plan["bindings"]][0],
                         ("camera", {}, {}))
        self.assertEqual(len(binding(plan, "title")["channels"]), 18)

    def test_compile_is_deterministic_and_does_not_mutate_inputs(self):
        b, treatments = brief(), pass_one_treatments()
        before = spec.digest([b, treatments])
        first = [spec.digest(spec.compile_treatment(t, b, 1, n)) for n, t in enumerate(treatments, 1)]
        self.assertEqual(spec.digest([b, treatments]), before)
        reordered_brief = json.loads(json.dumps(b, sort_keys=True))
        reordered = [json.loads(json.dumps(t, sort_keys=True)) for t in reversed(treatments)][::-1]
        second = [spec.digest(spec.compile_treatment(t, reordered_brief, 1, n)) for n, t in enumerate(reordered, 1)]
        self.assertEqual(first, second)
        self.assertEqual(len(set(first)), 4)

    def test_take_number_and_pass_change_identity_only(self):
        t = pass_one_treatments()[0]
        a = spec.compile_treatment(t, brief(), 1, 1)
        b = spec.compile_treatment(t, brief(), 3, 7)
        self.assertEqual((b["take"], b["take_number"]), ("03-A", 7))
        self.assertEqual(b["sequence"], "/Game/Treatments/Threshold/Threshold_007.Threshold_007")
        self.assertEqual(a["bindings"], b["bindings"])
        for bad in (0, 1000, True, 1.0):
            with self.subTest(take_number=bad), self.assertRaisesRegex(SpecError, "take number"):
                spec.compile_treatment(t, brief(), 1, bad)

    def test_components_compose_on_distinct_channels(self):
        plan = compile_one(treatment("M", use("camera.push", rise=30), use("camera.rack"), use("camera.punch"),
                                     use("type.converge"), use("type.rise"), use("light.flag_sweep"),
                                     use("light.key_swell")))
        self.assert_plan_well_formed(plan)
        camera = binding(plan, "camera")
        self.assertEqual(sorted(camera["channels"]), ["Location.X", "Location.Z", "focal_length", "focus_distance"])
        self.assertEqual(camera["settings"], {"aperture": 1.4})
        self.assertEqual(len(binding(plan, "title")["channels"]), 18)

    def test_conflicting_components_are_refused(self):
        cases = [((use("camera.push"), use("camera.push", distance=10)), "both animate camera.Location.X"),
                 ((use("camera.rack"), use("camera.rack")), "both animate camera.focus_distance"),
                 ((use("camera.punch"), use("camera.punch", at="downbeat+4")), "both animate camera.focal_length"),
                 ((use("type.rise"), use("type.rise", drop=10)), "both animate title.g00.Location.Z"),
                 ((use("type.converge", depth=10), use("type.converge")), "both animate title.g00.Location.Y")]
        for components, message in cases:
            pattern = r"(M\.0:\S+ and M\.1:\S+|M\.1:\S+ and M\.0:\S+) " + message
            with self.subTest(message), self.assertRaisesRegex(SpecError, pattern):
                compile_one(treatment("M", *components))

    def register(self, name, build, roles=("camera",)):
        spec.component(name, f"Test component {name}.", roles=list(roles), qualities={"landing": "test"},
                       params=[spec.Param("v", "number", 2.0, "value", minimum=0, maximum=10)])(build)
        self.addCleanup(spec.COMPONENTS.pop, name)

    def test_setting_conflicts_are_refused(self):
        self.register("test.aperture", lambda p, ctx, out: out.set("camera", "aperture", p["v"]))
        self.register("test.aperture_keys", lambda p, ctx, out: out.animate("camera", "aperture",
                                                                            [spec.flat(0, p["v"])]))
        with self.assertRaisesRegex(SpecError, "both set camera.aperture"):
            compile_one(treatment("M", use("test.aperture"), use("test.aperture", v=3)))
        with self.assertRaisesRegex(SpecError, "both set camera.aperture"):
            compile_one(treatment("M", use("camera.rack"), use("test.aperture")))
        with self.assertRaisesRegex(SpecError, "both set camera.aperture"):
            compile_one(treatment("M", use("test.aperture_keys"), use("test.aperture")))
        with self.assertRaisesRegex(SpecError, "both animate camera.aperture"):
            compile_one(treatment("M", use("test.aperture"), use("test.aperture_keys")))
        with self.assertRaisesRegex(SpecError, "Duplicate component"):
            spec.component("test.aperture", "again", roles=[], qualities={}, params=[])(lambda p, c, o: None)

    def test_component_output_is_checked(self):
        self.register("test.twice", lambda p, ctx, out: [out.animate("camera", "aperture", [spec.flat(0, 1.0)]),
                                                         out.animate("camera", "aperture", [spec.flat(1, 1.0)])])
        self.register("test.backwards", lambda p, ctx, out: out.animate(
            "camera", "aperture", [spec.flat(5, 1.0), spec.flat(4, 1.0)]))
        self.register("test.many", lambda p, ctx, out: out.animate(
            "camera", "aperture", [spec.flat(i, 1.0) for i in range(65)]))
        self.register("test.nan", lambda p, ctx, out: out.animate("camera", "aperture", [spec.flat(0, math.nan)]))
        self.register("test.interp", lambda p, ctx, out: out.animate(
            "camera", "aperture", [spec.key(0, 1.0, "bezier")]))
        self.register("test.address", lambda p, ctx, out: out.animate("camera", "zoom", [spec.flat(0, 1.0)]))
        self.register("test.role", lambda p, ctx, out: None, roles=("dolly",))
        cases = {"test.twice": "wrote camera.aperture twice", "test.backwards": "strictly increase",
                 "test.many": "1 to 64 keys", "test.nan": "finite number", "test.interp": "invalid interpolation",
                 "test.address": "camera has no native channel 'zoom'", "test.role": "no 'dolly' role"}
        for name, message in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                compile_one(treatment("M", use(name)))

    def test_component_roles_must_exist_and_have_the_right_kind(self):
        b = brief()
        b["stage"]["roles"].pop("flag")
        with self.assertRaisesRegex(SpecError, "The stage has no 'flag' role"):
            compile_one(single("light.flag_sweep"), b)
        b = brief()
        b["stage"]["roles"]["key"]["kind"] = "mesh"
        with self.assertRaisesRegex(SpecError, "Role 'key' must be a|mesh has no native channel 'intensity'"):
            compile_one(single("light.key_swell"), b)
        b = brief()
        b["stage"]["roles"]["title"]["kind"] = "text3d"
        with self.assertRaisesRegex(SpecError, "Role 'title' must be a text3d_glyphs"):
            compile_one(single("type.rise"), b)


class ValidatePlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = compile_one(pass_one_treatments()[3])

    def test_compiled_plan_is_valid(self):
        self.assertIs(spec.validate_plan(self.plan), self.plan)
        self.assertEqual(spec.plan_ticks(self.plan), 1000)

    def test_invalid_plans_are_refused(self):
        def camera(p):
            return binding(p, "camera")

        cases = {
            "missing": (lambda p: p.pop("provenance"), "missing provenance"),
            "extra": (lambda p: p.update(extra=1), "unknown fields extra"),
            "schema": (lambda p: p.update(schema="x"), "plan schema"),
            "take": (lambda p: p.update(take="1-A"), "take id"),
            "take number": (lambda p: p.update(take_number=0), "take number"),
            "engine sequence": (lambda p: p.update(sequence="/Engine/Seq.Seq"), "plan sequence"),
            "package sequence": (lambda p: p.update(sequence="/Game/Treatments/Threshold_001"), "plan sequence"),
            "map": (lambda p: p.update(map="ThresholdStage"), "plan map"),
            "ticks": (lambda p: p.update(tick_resolution={"numerator": 1000, "denominator": 1}), "whole multiple"),
            "sound": (lambda p: p.update(sound="cue.wav"), "plan sound"),
            "origin": (lambda p: p.update(audio_origin_frame=0.0), "audio_origin_frame"),
            "duplicate role": (lambda p: p["bindings"].append(copy.deepcopy(camera(p))), "unique and include"),
            "camera role": (lambda p: p.update(camera_role="dolly"), "unique and include the camera"),
            "binding field": (lambda p: camera(p).update(extra=1), "unknown fields extra"),
            "binding kind": (lambda p: camera(p).update(kind="crane"), "unknown kind"),
            "channel": (lambda p: camera(p)["channels"].update({"Location.W": []}), "no native channel 'Location.W'"),
            "setting": (lambda p: camera(p)["settings"].update(intensity=2.0), "no take setting 'intensity'"),
            "glyph 64": (lambda p: p["bindings"].append({"role": "title", "kind": "text3d_glyphs",
                                                         "actor_label": "Title", "settings": {},
                                                         "channels": {"g64.Location.Y": []}}),
                         "no native channel 'g64.Location.Y'"),
        }
        for name, (fn, message) in cases.items():
            plan = copy.deepcopy(self.plan)
            fn(plan)
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.validate_plan(plan)

    def test_plan_keys_are_validated(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:562-585 (validate_plan): the plan gate used by treatment_author never
        # checks key lists, frame_range or settings values, so a hand-edited plans.json with keys out of
        # order, outside the frame range, with unknown interpolation or a non-numeric frame is accepted
        # and only fails (or silently authors) inside Unreal. Suggested fix: run validate_keys against
        # plan["frame_range"] for every channel and validate frame_range/settings in validate_plan.
        broken = {
            "unordered": [spec.flat(10, 1.0), spec.flat(5, 1.0)],
            "outside": [spec.flat(500, 1.0)],
            "interp": [{"frame": 0, "value": 1.0, "interp": "bezier", "tangent": "auto"}],
            "frame type": [{"frame": "0", "value": 1.0, "interp": "cubic", "tangent": "auto"}],
            "empty": [],
        }
        for name, keys in broken.items():
            plan = copy.deepcopy(self.plan)
            binding(plan, "camera")["channels"]["focal_length"] = keys
            with self.subTest(name), self.assertRaises(SpecError):
                spec.validate_plan(plan)

    def test_malformed_bindings_are_spec_errors(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:576 (validate_plan): bindings are indexed before they are checked, so a
        # binding without "role" raises KeyError and a non-list bindings raises TypeError, not SpecError.
        for bindings in ([{"kind": "camera"}], {"camera": {}}, ["camera"]):
            plan = copy.deepcopy(self.plan)
            plan["bindings"] = bindings
            with self.subTest(bindings=bindings), self.assertRaises(SpecError):
                spec.validate_plan(plan)


# --------------------------------------------------------------------------- stage receipt


class StageReceiptTests(unittest.TestCase):
    def test_receipt_supplies_the_measured_rest_pose(self):
        source = brief(measured=False)
        frozen = spec.digest(source)
        measured = spec.apply_stage_receipt(source, stage_receipt(source))
        self.assertEqual(spec.digest(source), frozen, "the source brief must not be mutated")
        roles = measured["stage"]["roles"]
        self.assertEqual(roles["title"]["settings"]["glyph_offsets"], [[0.0, y, 0.0] for y in GLYPH_Y])
        self.assertEqual(roles["title"]["settings"]["glyph_labels"], [f"Title_G{i:02d}" for i in range(9)])
        self.assertEqual(roles["title"]["location"], TITLE, "a glyph role keeps its anchor")
        self.assertEqual(roles["camera"]["location"], [-1150.0, 0.0, 104.0])
        self.assertEqual(roles["camera"]["settings"]["rest_aperture"], 5.6)
        self.assertEqual(roles["camera"]["settings"]["rest_focus_distance"], 1150.0005)
        self.assertEqual(roles["key"]["settings"]["rest_intensity"], 1400.0)
        self.assertNotIn("rest_intensity", roles["flag"]["settings"])
        self.assertEqual(spec.digest(spec.apply_stage_receipt(measured, stage_receipt(source))), spec.digest(measured))
        compile_one(pass_one_treatments()[1], measured)

    def test_receipt_rotations_replace_the_brief(self):
        source = brief(measured=False)
        receipt = stage_receipt(source)
        receipt["roles"]["key"]["rotation"] = [1.84e-07, -26.953281402587876, 52.4314079284668]
        measured = spec.apply_stage_receipt(source, receipt)
        self.assertEqual(measured["stage"]["roles"]["key"]["rotation"], [0.0, -26.9533, 52.4314])

    def test_unusable_receipts_are_refused(self):
        source = brief(measured=False)
        cases = {
            "failed": (stage_receipt(source, status="failed"), "successful treatment stage receipt"),
            "schema": (stage_receipt(source, schema="ue-llm-toolkit.treatment-author.v1"), "stage receipt"),
        }
        missing = stage_receipt(source)
        missing["roles"].pop("rim")
        cases["missing role"] = (missing, "no 'rim' role")
        changed = stage_receipt(source)
        changed["roles"]["flag"]["kind"] = "spot_light"
        cases["kind"] = (changed, "Stage role flag changed kind")
        for name, (receipt, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(SpecError, message):
                spec.apply_stage_receipt(source, receipt)

    def test_unverified_receipts_are_refused(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:948 (apply_stage_receipt): only schema and status are checked. A receipt
        # the launcher never verified (launcher_completion "pending": the editor crashed or exited non-zero
        # after writing it, see editor_job.run_job) is accepted as the rest-pose authority.
        source = brief(measured=False)
        with self.assertRaises(SpecError):
            spec.apply_stage_receipt(source, stage_receipt(source, launcher_completion="pending"))

    def test_receipts_for_another_stage_map_are_refused(self):
        # Regression for a defect found in review and fixed: treatment_spec.py:942 (apply_stage_receipt): the receipt's packages.map.object_path (and
        # brief_stage_sha256) are never compared with the brief, so a receipt measured on a different stage
        # map with the same role names silently becomes this brief's rest pose.
        source = brief(measured=False)
        receipt = stage_receipt(source)
        receipt["packages"]["map"]["object_path"] = "/Game/Other/Stage.Stage"
        with self.assertRaises(SpecError):
            spec.apply_stage_receipt(source, receipt)


# --------------------------------------------------------------------------- real workspace


@unittest.skipUnless(EXPLORE is not None and (EXPLORE / "passes/01/plans.json").is_file(),
                     "Set UE_TREATMENT_EXPLORE_DIR to a workspace with compiled take plans")
class RealWorkspaceTests(unittest.TestCase, PlanAssertions):
    @staticmethod
    def load(relative):
        return json.loads((EXPLORE / relative).read_text(encoding="utf-8"))

    def test_stage_receipt_reproduces_the_measured_brief(self):
        identity = EXPLORE / "exploration.json"
        receipt_path = self.load("exploration.json")["stage_receipt"]["path"] if identity.is_file() \
            else "stage/stage-build.json"
        measured = spec.apply_stage_receipt(self.load("brief.json"), self.load(receipt_path))
        self.assertEqual(measured, self.load("stage/brief.measured.json"))

    def test_pass_recompiles_to_the_authored_plans(self):
        measured = spec.validate_brief(self.load("stage/brief.measured.json"))
        plan = spec.validate_pass(self.load("passes/01/plan.json"))
        rows = spec.enforce_divergence(plan)
        self.assertEqual(len(rows), 6)
        authored = self.load("passes/01/plans.json")
        author = self.load("passes/01/author.json")
        compiled = [spec.compile_treatment(t, measured, plan["pass"], n) for n, t in enumerate(plan["treatments"], 1)]
        self.assertEqual([p["take"] for p in compiled], ["01-A", "01-B", "01-C", "01-D"])
        for mine, theirs, take in zip(compiled, authored, author["takes"]):
            with self.subTest(mine["take"]):
                self.assert_plan_well_formed(mine)
                self.assertEqual(mine["sequence"], take["sequence"])
                self.assertEqual(theirs["sequence"], take["sequence"])
                self.assertEqual(spec.digest(theirs), take["plan_sha256"])
                # Native content must reproduce exactly. Provenance params may gain defaulted parameters
                # when the vocabulary grows (which changes the plan digest, not the authored keys).
                if "vocabulary_version" not in theirs["provenance"] and take["take"] in ("01-B", "01-D"):
                    # Vocabulary v2 fixed centre-out stagger (B) and the rack pull length and rest focus (D);
                    # these authored v1 takes keep their recorded keys and are not recompiled.
                    continue
                self.assertEqual({k: v for k, v in mine.items() if k != "provenance"},
                                 {k: v for k, v in theirs.items() if k != "provenance"})
                for new, old in zip(mine["provenance"]["components"], theirs["provenance"]["components"]):
                    self.assertEqual((new["use"], new["claims"]), (old["use"], old["claims"]))
                    self.assertEqual({k: new["params"][k] for k in old["params"]}, old["params"])


if __name__ == "__main__":
    unittest.main()
