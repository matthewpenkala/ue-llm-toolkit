"""Build or inspect the shared stage that every treatment take animates.

Run inside a full editor process (UnrealEditor-Cmd <project> -ExecutePythonScript=<this file>
-RenderOffscreen ...) via run_treatments.py. A real RHI is required: a -NullRHI full editor
crashed while saving in earlier toolkit fixtures.

The stage map holds the *rest pose*: the approved end frame of the shot (title, camera,
lights and flag where they finish). Treatments never edit the map; each take binds the
stage actors as possessables and keys journeys into that rest pose.

operation "inspect_stage": read the named role actors in an existing map and write their
rest values (transform, lens, focus, light intensity, glyph layout) to a stage receipt.
operation "build_stage": create a new stage map from the brief's roles and build settings
(Text3D glyph title, cine camera, key/rim lights, flag, cyc, fog, fixed exposure), a review
Movie Render Queue preset and an imported reference SoundWave, then inspect it.
"""

import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path

REQUEST_ENV = "UE_TOOLKIT_STAGE_REQUEST"
RECEIPT_SCHEMA = "ue-llm-toolkit.treatment-stage.v1"
OBJECT = re.compile(r"(/Game(?:/[\w-]+)+)\.([\w-]+)")


def file_sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def package_file(content_dir, object_path, suffix):
    match = OBJECT.fullmatch(object_path)
    if not match:
        raise ValueError(f"Expected a /Game object path: {object_path}")
    relative = match.group(1).removeprefix("/Game/")
    return (content_dir / relative).with_suffix(suffix)


def package_name(object_path):
    match = OBJECT.fullmatch(object_path) if isinstance(object_path, str) else None
    if not match:
        raise ValueError(f"Expected a /Game object path: {object_path!r}")
    return match.group(1)


def canonical_digest(value):
    """Same canonical JSON digest as treatment_spec.digest (kept local: this file runs inside Unreal)."""
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def write_json_atomic(path, payload):
    path = Path(path)
    stream = tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8")
    try:
        with stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


class Stage:
    def __init__(self, ue, request):
        self.ue = ue
        self.request = request
        self.brief = request["brief"]
        self.stage_spec_sha256 = canonical_digest(self.brief["stage"])
        # Work on a copy: resolved aim rotations must not leak back into the brief or its digest.
        self.stage = json.loads(json.dumps(self.brief["stage"]))
        self.build = self.stage.get("build", {})
        self.levels = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
        self.actors = ue.get_editor_subsystem(ue.EditorActorSubsystem)
        self.assets = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
        self.tools = ue.AssetToolsHelpers.get_asset_tools()
        self.content = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_content_dir())).resolve()
        self.folder = package_name(self.stage["map"]).rsplit("/", 1)[0]
        self.log = []

    # ------------------------------------------------------------------ helpers
    def note(self, message):
        self.log.append(message)
        self.ue.log(f"TreatmentStage: {message}")

    def vec(self, values):
        return self.ue.Vector(*map(float, values))

    def rot(self, values):
        roll, pitch, yaw = map(float, values)
        return self.ue.Rotator(roll=roll, pitch=pitch, yaw=yaw)

    def spawn(self, cls, label, location, rotation=(0, 0, 0), scale=None):
        actor = self.actors.spawn_actor_from_class(cls, self.vec(location), self.rot(rotation))
        if actor is None:
            raise RuntimeError(f"Could not spawn {label}")
        actor.set_actor_label(label)
        if scale is not None:
            actor.set_actor_scale3d(self.vec(scale))
        return actor

    def material(self, name, color, roughness=0.5, metallic=0.0, specular=0.5, emissive=None):
        path = f"{self.folder}/{name}"
        if self.assets.does_asset_exist(path):
            return self.ue.load_asset(path)
        ue = self.ue
        graph = ue.MaterialEditingLibrary
        material = self.tools.create_asset(name, self.folder, ue.Material, ue.MaterialFactoryNew())

        def constant3(value, prop, y):
            expr = graph.create_material_expression(material, ue.MaterialExpressionConstant3Vector, -400, y)
            expr.set_editor_property("constant", ue.LinearColor(*value, 1.0))
            graph.connect_material_property(expr, "", prop)

        def constant(value, prop, y):
            expr = graph.create_material_expression(material, ue.MaterialExpressionConstant, -400, y)
            expr.set_editor_property("r", float(value))
            graph.connect_material_property(expr, "", prop)

        constant3(color, ue.MaterialProperty.MP_BASE_COLOR, 0)
        constant(roughness, ue.MaterialProperty.MP_ROUGHNESS, 120)
        constant(metallic, ue.MaterialProperty.MP_METALLIC, 240)
        constant(specular, ue.MaterialProperty.MP_SPECULAR, 360)
        if emissive is not None:
            constant3(emissive, ue.MaterialProperty.MP_EMISSIVE_COLOR, 480)
        graph.recompile_material(material)
        if not self.assets.save_loaded_asset(material, False):
            raise RuntimeError(f"Could not save material {name}")
        return material

    def mesh_actor(self, label, mesh, location, rotation, scale, material=None):
        ue = self.ue
        actor = self.spawn(ue.StaticMeshActor, label, location, rotation, scale)
        component = actor.get_editor_property("static_mesh_component")
        component.set_mobility(ue.ComponentMobility.MOVABLE)
        if not component.set_static_mesh(ue.load_asset(mesh)):
            raise RuntimeError(f"Could not assign {mesh} to {label}")
        if material is not None:
            component.set_material(0, material)
        return actor

    def set_props(self, obj, values, label):
        """Set look properties; a missing optional property is recorded, not fatal."""
        for name, value in values.items():
            try:
                obj.set_editor_property(name, value)
            except Exception as error:
                self.note(f"{label}: could not set {name}: {error}")

    # ------------------------------------------------------------------ build
    def build_stage(self):
        map_package = package_name(self.stage["map"])
        if self.assets.does_asset_exist(map_package):
            raise FileExistsError(f"The stage map already exists: {map_package}. Inspect it instead of rebuilding.")
        if not self.levels.new_level(map_package):
            raise RuntimeError(f"Could not create {map_package}")
        b = self.build
        roles = self.stage["roles"]
        mats = {
            "face": self.material("M_TitleFace", b.get("title_color", [0.82, 0.78, 0.70]),
                                  b.get("title_roughness", 0.38), specular=0.6),
            "side": self.material("M_TitleSide", b.get("title_side_color", [0.30, 0.27, 0.23]),
                                  b.get("title_roughness", 0.38) + 0.1, specular=0.5),
            "cyc": self.material("M_Cyc", b.get("cyc_color", [0.050, 0.046, 0.042]), 0.85, specular=0.25),
            "flag": self.material("M_Flag", [0.0, 0.0, 0.0], 1.0, specular=0.0),
        }
        # Cyc: floor and a backdrop wall far behind the title.
        floor_z = float(b.get("floor_z", 0.0))
        wall_x = float(b.get("wall_x", 900.0))
        self.mesh_actor("Stage_Floor", "/Engine/BasicShapes/Plane.Plane", [0, 0, floor_z], [0, 0, 0], [120, 120, 1], mats["cyc"])
        self.mesh_actor("Stage_Wall", "/Engine/BasicShapes/Plane.Plane", [wall_x, 0, floor_z + 3000],
                        [0, 90, 0], [60, 120, 1], mats["cyc"])
        for name, role in roles.items():
            kind = role["kind"]
            if kind == "camera":
                self.build_camera(name, role)
            elif kind == "text3d_glyphs":
                self.build_glyphs(name, role, mats)
            elif kind in ("spot_light", "rect_light", "directional_light"):
                self.build_light(name, role)
            elif kind == "mesh":
                self.build_flag(name, role, mats)
            else:
                raise ValueError(f"build_stage does not build role kind {kind}")
        self.build_atmosphere()
        if not self.levels.save_current_level():
            raise RuntimeError("Could not save the stage map")
        self.build_preset()
        if self.request.get("wav"):
            self.import_sound(self.request["wav"])

    def build_camera(self, name, role):
        ue = self.ue
        s = role.get("settings", {})
        camera = self.spawn(ue.CineCameraActor, role.get("actor_label", name), role["location"], role["rotation"])
        component = camera.get_cine_camera_component()
        component.set_editor_property("current_focal_length", float(s.get("focal_length", 50.0)))
        component.set_editor_property("current_aperture", float(s.get("aperture", 5.6)))
        focus = component.get_editor_property("focus_settings")
        focus.set_editor_property("focus_method", ue.CameraFocusMethod.MANUAL)
        target = roles_target(self.stage["roles"], s.get("focus_role", "title"))
        distance = float(s.get("focus_distance", math.dist(role["location"], target)))
        focus.set_editor_property("manual_focus_distance", distance)
        component.set_editor_property("focus_settings", focus)
        pp = component.get_editor_property("post_process_settings")
        for prop, value in {
            "override_auto_exposure_method": True, "auto_exposure_method": ue.AutoExposureMethod.AEM_MANUAL,
            "override_auto_exposure_apply_physical_camera_exposure": True,
            "auto_exposure_apply_physical_camera_exposure": False,
            "override_auto_exposure_bias": True, "auto_exposure_bias": float(s.get("exposure_bias", 0.0)),
            "override_motion_blur_amount": True, "motion_blur_amount": float(s.get("motion_blur", 0.5)),
            "override_vignette_intensity": True, "vignette_intensity": float(s.get("vignette", 0.35)),
            "override_bloom_intensity": True, "bloom_intensity": float(s.get("bloom", 0.35)),
        }.items():
            pp.set_editor_property(prop, value)
        component.set_editor_property("post_process_settings", pp)
        component.set_editor_property("post_process_blend_weight", 1.0)
        self.note(f"camera {name} focus {distance:.1f} cm")

    def build_glyphs(self, name, role, mats):
        ue = self.ue
        s = role.get("settings", {})
        text = s.get("text") or self.brief.get("title_text")
        if not text:
            raise ValueError("A text3d_glyphs role needs settings.text or the brief's title_text")
        prefix = role.get("actor_label", name)

        def make(label, string, location):
            actor = self.spawn(ue.Text3DActor, label, location, role["rotation"])
            comp = actor.get_editor_property("text3d_component")
            comp.set_editor_property("text", ue.Text(string))
            comp.set_font_size(float(s.get("font_size", 48.0)))
            comp.set_extrude(float(s.get("extrude", 10.0)))
            comp.set_bevel(float(s.get("bevel", 1.2)))
            # UE 5.7 Text3D defaults to an unlit 'Solid' material style, which no light or
            # shadow can affect. Use the Custom style with lit materials so the title can be
            # lit, shadowed, flagged and graded like any other object on the stage.
            ext = comp.get_material_extension(ue.Text3DDefaultMaterialExtension)
            ext.set_style(ue.Text3DMaterialStyle.CUSTOM)
            ext.set_front_material(mats["face"])
            ext.set_bevel_material(mats["face"])
            ext.set_extrude_material(mats["side"])
            ext.set_back_material(mats["side"])
            comp.set_cast_shadow(True)
            if s.get("typeface"):
                try:
                    comp.set_editor_property("typeface", s["typeface"])
                except Exception as error:  # Unknown typefaces keep the font default
                    self.note(f"typeface {s['typeface']!r} unavailable: {error}")
            return actor, comp

        def ink(comp):
            origin, extent = comp.get_bounds()
            return origin.y - extent.y, origin.y + extent.y, origin.z - extent.z, origin.z + extent.z

        # Measure prefixes at the world origin with the role rotation applied, so the
        # glyph actors reproduce the word's own kerning exactly.
        far = [0.0, 0.0, -100000.0]
        word_actor, word_comp = make(f"{prefix}_Measure", text, far)
        word_left, word_right, word_bottom, word_top = ink(word_comp)
        rights = []
        for i in range(1, len(text) + 1):
            actor, comp = make(f"{prefix}_Prefix{i}", text[:i], far)
            rights.append(ink(comp)[1])
            self.actors.destroy_actor(actor)
        self.actors.destroy_actor(word_actor)
        centre_y = (word_left + word_right) / 2
        anchor = [float(v) for v in role["location"]]
        offsets, labels = [], []
        for i, char in enumerate(text):
            if char.isspace():
                continue
            label = f"{prefix}_G{len(labels):02d}"
            actor, comp = make(label, char, far)
            left, right, _, _ = ink(comp)
            width = right - left
            target_left = rights[i] - width
            dy = target_left - left - centre_y
            location = [anchor[0], anchor[1] + dy, anchor[2]]
            actor.set_actor_location(self.vec(location), False, True)
            offsets.append([0.0, round(dy, 4), 0.0])
            labels.append(label)
        self.note(f"title {text!r}: {len(labels)} glyphs, ink width {word_right - word_left:.1f} cm, "
                  f"height {word_top - word_bottom:.1f} cm")
        self.glyph_layout = {"text": text, "labels": labels, "offsets": offsets,
                             "ink_width": word_right - word_left, "ink_height": word_top - word_bottom}

    def build_light(self, name, role):
        ue = self.ue
        s = role.get("settings", {})
        cls = {"spot_light": ue.SpotLight, "rect_light": ue.RectLight, "directional_light": ue.DirectionalLight}[role["kind"]]
        rotation = role["rotation"]
        if s.get("aim_role"):
            target = roles_target(self.stage["roles"], s["aim_role"])
            look = ue.MathLibrary.find_look_at_rotation(self.vec(role["location"]), self.vec(target))
            rotation = [look.roll, look.pitch, look.yaw]
            role["rotation"] = [round(v, 4) for v in rotation]
        actor = self.spawn(cls, role.get("actor_label", name), role["location"], rotation)
        light = actor.get_editor_property("light_component")
        light.set_mobility(ue.ComponentMobility.MOVABLE)
        if role["kind"] != "directional_light":
            # Fix the unit so an intensity in the brief means the same thing in every project.
            light.set_editor_property("intensity_units", ue.LightUnits.CANDELAS)
        light.set_intensity(float(s.get("intensity", 8.0)))
        if "color" in s:
            light.set_light_color(ue.LinearColor(*s["color"], 1.0))
        for prop in ("source_radius", "soft_source_radius", "source_width", "source_height",
                     "attenuation_radius", "volumetric_scattering_intensity"):
            if prop in s:
                light.set_editor_property(prop, float(s[prop]))
        if role["kind"] == "spot_light":
            light.set_editor_property("outer_cone_angle", float(s.get("outer_cone", 28.0)))
            light.set_editor_property("inner_cone_angle", float(s.get("inner_cone", 18.0)))
        light.set_editor_property("cast_shadows", True)

    def build_flag(self, name, role, mats):
        s = role.get("settings", {})
        actor = self.mesh_actor(role.get("actor_label", name), "/Engine/BasicShapes/Cube.Cube", role["location"],
                                role["rotation"], role.get("scale", [0.02, 6.0, 6.0]), mats["flag"])
        component = actor.get_editor_property("static_mesh_component")
        if s.get("hidden_in_camera", True):
            # Invisible to the camera, still casting its shadow: a flag, not set dressing.
            component.set_editor_property("cast_hidden_shadow", True)
            actor.set_actor_hidden_in_game(True)

    def build_atmosphere(self):
        ue = self.ue
        b = self.build
        fog = self.spawn(ue.ExponentialHeightFog, "Stage_Fog", [0, 0, 0])
        comp = fog.get_editor_property("component")
        self.set_props(comp, {
            "fog_density": float(b.get("fog_density", 0.012)),
            "fog_height_falloff": float(b.get("fog_falloff", 0.6)),
            "enable_volumetric_fog": bool(b.get("volumetric_fog", True)),
            "volumetric_fog_extinction_scale": float(b.get("volumetric_extinction", 1.0)),
            "fog_inscattering_luminance": ue.LinearColor(0.0, 0.0, 0.0, 1.0),
        }, "fog")
        volume = self.spawn(ue.PostProcessVolume, "Stage_PostProcess", [0, 0, 0])
        volume.set_editor_property("unbound", True)
        settings = volume.get_editor_property("settings")
        for prop, value in {
            "override_auto_exposure_method": True, "auto_exposure_method": ue.AutoExposureMethod.AEM_MANUAL,
            "override_auto_exposure_apply_physical_camera_exposure": True,
            "auto_exposure_apply_physical_camera_exposure": False,
            "override_auto_exposure_bias": True, "auto_exposure_bias": float(b.get("exposure_bias", 0.0)),
        }.items():
            settings.set_editor_property(prop, value)
        volume.set_editor_property("settings", settings)

    def build_preset(self):
        ue = self.ue
        path = self.stage["preset"]
        if self.assets.does_asset_exist(package_name(path)):
            raise FileExistsError(f"The review preset already exists: {path}")
        name = package_name(path).rsplit("/", 1)[1]
        preset = self.tools.create_asset(name, self.folder, ue.MoviePipelinePrimaryConfig,
                                         ue.MoviePipelinePrimaryConfigFactory())
        preset.find_or_add_setting_by_class(ue.MoviePipelineDeferredPassBase)
        preset.find_or_add_setting_by_class(ue.MoviePipelineImageSequenceOutput_PNG)
        output = preset.find_or_add_setting_by_class(ue.MoviePipelineOutputSetting)
        width, height = self.build.get("review_resolution", [1280, 720])
        output.set_editor_property("output_resolution", ue.IntPoint(int(width), int(height)))
        aa = preset.find_or_add_setting_by_class(ue.MoviePipelineAntiAliasingSetting)
        aa.set_editor_property("spatial_sample_count", int(self.build.get("spatial_samples", 1)))
        aa.set_editor_property("temporal_sample_count", int(self.build.get("temporal_samples", 2)))
        aa.set_editor_property("engine_warm_up_count", int(self.build.get("engine_warm_up", 24)))
        aa.set_editor_property("render_warm_up_count", int(self.build.get("render_warm_up", 32)))
        if not self.assets.save_loaded_asset(preset, False):
            raise RuntimeError("Could not save the review preset")

    def import_sound(self, wav):
        ue = self.ue
        sound_path = self.stage.get("sound")
        if not sound_path:
            raise ValueError("The brief stage names no sound asset for the reference WAV")
        package = package_name(sound_path)
        if self.assets.does_asset_exist(package):
            raise FileExistsError(f"The sound asset already exists: {sound_path}")
        task = ue.AssetImportTask()
        task.set_editor_property("filename", str(Path(wav).resolve(strict=True)))
        task.set_editor_property("destination_path", package.rsplit("/", 1)[0])
        task.set_editor_property("destination_name", package.rsplit("/", 1)[1])
        task.set_editor_property("automated", True)
        task.set_editor_property("save", True)
        self.tools.import_asset_tasks([task])
        sound = ue.load_asset(sound_path)
        if not isinstance(sound, ue.SoundWave):
            raise RuntimeError(f"WAV import did not produce {sound_path}")

    # ------------------------------------------------------------------ inspect
    def inspect(self):
        if not self.levels.load_level(package_name(self.stage["map"])):
            raise RuntimeError(f"Could not load {self.stage['map']}")
        by_label = {}
        for actor in self.actors.get_all_level_actors():
            by_label.setdefault(actor.get_actor_label(), []).append(actor)

        def one(label):
            found = by_label.get(label, [])
            if len(found) != 1:
                raise ValueError(f"Expected exactly one actor labelled {label!r}, found {len(found)}")
            return found[0]

        roles = {}
        for name, role in self.stage["roles"].items():
            label = role.get("actor_label", name)
            if role["kind"] == "text3d_glyphs":
                members = sorted(m for m in by_label if re.fullmatch(re.escape(label) + r"_G\d{2}", m))
                if not members:
                    raise ValueError(f"No glyph actors labelled {label}_G00.. for role {name}")
                actors = [one(m) for m in members]
                anchor = [float(v) for v in role["location"]]
                record = {"kind": role["kind"], "actor_label": label, "members": [], "glyph_offsets": []}
                for member, actor in zip(members, actors):
                    rest = transform_record(actor)
                    record["members"].append({"actor_label": member, **rest})
                    loc = rest["location"]
                    record["glyph_offsets"].append([round(loc[0] - anchor[0], 4), round(loc[1] - anchor[1], 4),
                                                    round(loc[2] - anchor[2], 4)])
                roles[name] = record
                continue
            actor = one(label)
            record = {"kind": role["kind"], "actor_label": label, **transform_record(actor)}
            if role["kind"] == "camera":
                comp = actor.get_cine_camera_component()
                focus = comp.get_editor_property("focus_settings")
                record.update(focal_length=comp.get_editor_property("current_focal_length"),
                              aperture=comp.get_editor_property("current_aperture"),
                              focus_distance=focus.get_editor_property("manual_focus_distance"),
                              focus_method=str(focus.get_editor_property("focus_method")))
            elif role["kind"] in ("spot_light", "rect_light", "directional_light"):
                record["intensity"] = actor.get_editor_property("light_component").get_editor_property("intensity")
            roles[name] = record
        packages = {}
        for field, suffix in (("map", ".umap"), ("preset", ".uasset"), ("sound", ".uasset")):
            if self.stage.get(field):
                path = package_file(self.content, self.stage[field], suffix)
                packages[field] = {"object_path": self.stage[field], "sha256": file_sha256(path) if path.is_file() else None}
        return {"roles": roles, "packages": packages}


def require_unattached_actor(actor):
    # Compilation measures world-space rest poses, but Sequencer writes parent-relative channels.
    parent = actor.get_attach_parent_actor()
    if parent is not None:
        raise ValueError(f"Stage actor {actor.get_actor_label()!r} is attached to {parent.get_actor_label()!r}. "
                         "Treatment transforms require unparented role actors. "
                         "Assign an unparented actor in the stage copy.")


def transform_record(actor):
    require_unattached_actor(actor)
    loc, rot, scale = actor.get_actor_location(), actor.get_actor_rotation(), actor.get_actor_scale3d()
    return {"location": [loc.x, loc.y, loc.z], "rotation": [rot.roll, rot.pitch, rot.yaw],
            "scale": [scale.x, scale.y, scale.z]}


def roles_target(roles, name):
    if name not in roles:
        raise ValueError(f"Unknown aim/focus role {name!r}")
    role = roles[name]
    location = [float(v) for v in role["location"]]
    lift = role.get("settings", {}).get("aim_height", 0.0)
    return [location[0], location[1], location[2] + float(lift)]


def main():
    import unreal as ue

    request_path = os.environ.get(REQUEST_ENV)
    if not request_path or not Path(request_path).is_absolute():
        raise ValueError(f"{REQUEST_ENV} must name an absolute request JSON")
    request = json.loads(Path(request_path).read_text(encoding="utf-8-sig"))
    receipt_path = Path(request["receipt"])
    result = {"schema": RECEIPT_SCHEMA, "status": "failed", "operation": request.get("operation"),
              "editor_pid": os.getpid()}
    try:
        project = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.get_project_file_path())).resolve(strict=True)
        if not project.samefile(request["project_file"]):
            raise ValueError(f"Unreal is running a different project: {project}")
        stage = Stage(ue, request)
        if request["operation"] == "build_stage":
            stage.build_stage()
        elif request["operation"] != "inspect_stage":
            raise ValueError("operation must be build_stage or inspect_stage")
        inspected = stage.inspect()
        result.update(status="succeeded", launcher_completion="pending", project_file=str(project),
                      engine_version=ue.SystemLibrary.get_engine_version(), **inspected,
                      stage_spec_sha256=stage.stage_spec_sha256,
                      resolved_rotations={n: r["rotation"] for n, r in stage.stage["roles"].items()},
                      log=stage.log)
        if getattr(stage, "glyph_layout", None):
            result["glyph_layout"] = stage.glyph_layout
    except Exception as error:  # Record every failure in the receipt for the launcher
        import traceback
        result["error"] = f"{type(error).__name__}: {error}"
        result["traceback"] = traceback.format_exc()[-4000:]
        ue.log_error(f"TreatmentStage failed: {error}")
    write_json_atomic(receipt_path, result)
    ue.log(f"TreatmentStage receipt: {receipt_path}")


if __name__ == "__main__":
    main()
