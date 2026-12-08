"""Author compiled treatment plans as new, separately saved Level Sequence takes.

Run in a full editor process (via run_treatments.py / editor_job.py) so the stage map can be
loaded and its actors bound as possessables. For every native plan this script:

1. refuses an existing destination and reserves it,
2. creates a Level Sequence at the plan's display rate, range and tick resolution,
3. binds each stage role's actor (and, for lens/focus/light values, its component) as a
   possessable, writes transform and property tracks whose keys are resolved against the
   actor's saved rest values in the map, adds the camera cut and the reference audio,
4. registers the take natively (UTakeMetaData slate + take number) when the Takes plugin
   is enabled, so the director can switch treatments on a shot track in Sequencer,
5. saves, reloads the package from disk and re-inspects every planned key.

The stage map and every other take are never modified. A receipt lists each take's package
SHA-256, binding identities, resolved rest values, and the full native inventory read back.
"""

import hashlib
import json
import math
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from shot_revision import Inspector, digest  # noqa: E402
from treatment_spec import NATIVE, split_glyph, validate_plan  # noqa: E402
from treatment_stage import require_unattached_actor  # noqa: E402

REQUEST_ENV = "UE_TOOLKIT_AUTHOR_REQUEST"
RECEIPT_SCHEMA = "ue-llm-toolkit.treatment-author.v1"
INTERP = {("cubic", "auto"): "AUTO", ("cubic", "smart_auto"): "SMART_AUTO", ("cubic", "user"): "USER",
          ("cubic", "break"): "BREAK", ("linear", None): "LINEAR", ("constant", None): "CONSTANT"}
EXPECT = {"AUTO": ("RCIM_CUBIC", "RCTM_AUTO"), "SMART_AUTO": ("RCIM_CUBIC", "RCTM_SMART_AUTO"),
          "USER": ("RCIM_CUBIC", "RCTM_USER"), "BREAK": ("RCIM_CUBIC", "RCTM_BREAK"),
          "LINEAR": ("RCIM_LINEAR", None), "CONSTANT": ("RCIM_CONSTANT", None)}
TRANSFORM_ORDER = [f"{g}.{a}" for g in ("Location", "Rotation", "Scale") for a in "XYZ"]


def file_sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def interp_name(k):
    kind = k["interp"]
    return INTERP[(kind, k["tangent"] if kind == "cubic" else None)]


def resolve(mode, rest, value):
    if mode == "offset":
        return rest + value
    if mode == "scale":
        return rest * value
    if mode == "absolute":
        return value
    raise ValueError(f"Unknown native value mode {mode!r}")


def rest_transform(actor):
    loc, rot, scale = actor.get_actor_location(), actor.get_actor_rotation(), actor.get_actor_scale3d()
    return dict(zip(TRANSFORM_ORDER, [loc.x, loc.y, loc.z, rot.roll, rot.pitch, rot.yaw, scale.x, scale.y, scale.z]))


@contextmanager
def reserve(path):
    lock = path.with_name(path.name + ".take-lock")
    with lock.open("x", encoding="ascii") as stream:
        stream.write(str(os.getpid()))
    try:
        if path.exists():
            raise FileExistsError(f"Destination already exists: {path}")
        yield
    finally:
        lock.unlink(missing_ok=True)


class Author:
    def __init__(self, ue, request):
        self.ue = ue
        self.request = request
        self.assets = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
        self.levels = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
        self.actors = ue.get_editor_subsystem(ue.EditorActorSubsystem)
        self.tools = ue.AssetToolsHelpers.get_asset_tools()
        self.content = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_content_dir())).resolve()
        self.notes = []

    def note(self, message):
        self.notes.append(message)
        self.ue.log(f"TreatmentAuthor: {message}")

    def package_path(self, object_path, suffix=".uasset"):
        relative = object_path.split(".", 1)[0].removeprefix("/Game/")
        path = (self.content / relative).with_suffix(suffix).resolve()
        if not path.is_relative_to(self.content):
            raise ValueError("Resolved package lies outside project Content")
        return path

    def load_stage(self, map_path):
        package = map_path.split(".", 1)[0]
        if not self.levels.load_level(package):
            raise RuntimeError(f"Could not load the stage map {package}")
        self.map_sha256 = file_sha256(self.package_path(map_path, ".umap"))
        self.by_label = {}
        for actor in self.actors.get_all_level_actors():
            self.by_label.setdefault(actor.get_actor_label(), []).append(actor)

    def actor(self, label):
        found = self.by_label.get(label, [])
        if len(found) != 1:
            raise ValueError(f"Expected exactly one stage actor labelled {label!r}, found {len(found)}")
        actor, = found
        require_unattached_actor(actor)
        return actor

    def resolve_bindings(self, plan):
        """Resolve and validate stage actors before any destination take is created."""
        validate_plan(plan)
        resolved = []
        for binding in plan["bindings"]:
            role = binding["role"]
            label = binding["actor_label"]
            if binding["kind"] != "text3d_glyphs":
                resolved.append((role, binding, self.actor(label)))
                continue
            members = sorted({split_glyph(a)[0] for a in (*binding["channels"], *binding["settings"])})
            for member in members:
                sub = {"role": role, "kind": binding["kind"],
                       "channels": {a: k for a, k in binding["channels"].items() if split_glyph(a)[0] == member},
                       "settings": {a: v for a, v in binding["settings"].items() if split_glyph(a)[0] == member}}
                resolved.append((f"{role}/g{member:02d}", sub, self.actor(f"{label}_G{member:02d}")))
        return resolved

    def component(self, actor, which):
        if which == "camera":
            return actor.get_cine_camera_component()
        if which == "light":
            return actor.get_editor_property("light_component")
        raise ValueError(f"Unknown component {which}")

    def rest_property(self, component, spec):
        if spec["path"] == "FocusSettings.ManualFocusDistance":
            return component.get_editor_property("focus_settings").get_editor_property("manual_focus_distance")
        name = {"CurrentFocalLength": "current_focal_length", "CurrentAperture": "current_aperture",
                "Intensity": "intensity"}[spec["property"]]
        return component.get_editor_property(name)

    # ---------------------------------------------------------------- authoring
    def unbounded_section(self, track):
        section = track.add_section()
        section.set_start_frame_bounded(False)
        section.set_end_frame_bounded(False)
        return section

    def add_keys(self, channel, keys, mode, rest, ticks):
        ue = self.ue
        written = []
        for k in keys:
            value = resolve(mode, rest, k["value"])
            name = interp_name(k)
            native = channel.add_key(ue.FrameNumber(k["frame"]), value, 0.0, ue.MovieSceneTimeUnit.DISPLAY_RATE,
                                     getattr(ue.MovieSceneKeyInterpolation, name))
            if name in ("USER", "BREAK"):
                native.set_arrive_tangent(0.0)
                native.set_leave_tangent(0.0)
            written.append({"tick": k["frame"] * ticks, "value": value, "interpolation": name})
        return written

    def author_binding(self, sequence, binding, actor, ticks, record):
        ue = self.ue
        transform = {a: c for a, c in binding["channels"].items() if NATIVE_SPEC(binding, a)["track"] == "transform"}
        transform_settings = {a: v for a, v in binding["settings"].items()
                              if NATIVE_SPEC(binding, a)["track"] == "transform"}
        floats = {a: c for a, c in binding["channels"].items() if NATIVE_SPEC(binding, a)["track"] == "float"}
        float_settings = {a: v for a, v in binding["settings"].items() if NATIVE_SPEC(binding, a)["track"] == "float"}
        actor_binding = sequence.add_possessable(actor)
        if not actor_binding.is_valid():
            raise RuntimeError(f"Could not bind {actor.get_actor_label()}")
        record["binding_id"] = actor_binding.get_id().export_text()
        rest = rest_transform(actor)
        record["rest"] = rest
        record["tracks"] = {}
        if transform or transform_settings:
            track = actor_binding.add_track(ue.MovieScene3DTransformTrack)
            section = self.unbounded_section(track)
            channels = {str(c.channel_name): c for c in section.get_all_channels()}
            defaults = dict(rest)
            for address, value in transform_settings.items():
                spec = NATIVE_SPEC(binding, address)
                defaults[spec["channel"]] = resolve(spec["mode"], rest[spec["channel"]], value)
            for name in TRANSFORM_ORDER:
                channels[name].set_default(defaults[name])
            record["defaults"] = {name: defaults[name] for name in TRANSFORM_ORDER}
            for address, keys in transform.items():
                spec = NATIVE_SPEC(binding, address)
                record["tracks"][spec["channel"]] = self.add_keys(channels[spec["channel"]], keys, spec["mode"],
                                                                  rest[spec["channel"]], ticks)
        groups = {}
        for address in list(floats) + list(float_settings):
            groups.setdefault(NATIVE_SPEC(binding, address)["component"], []).append(address)
        for which, addresses in groups.items():
            component = self.component(actor, which)
            component_binding = sequence.add_possessable(component)
            component_binding.set_parent(actor_binding)
            record.setdefault("component_bindings", {})[which] = component_binding.get_id().export_text()
            for address in addresses:
                spec = NATIVE_SPEC(binding, address)
                rest_value = float(self.rest_property(component, spec))
                record["rest"][address] = rest_value
                track = component_binding.add_track(ue.MovieSceneFloatTrack)
                track.set_property_name_and_path(spec["property"], spec["path"])
                section = self.unbounded_section(track)
                channel, = section.get_all_channels()
                default = (resolve(spec["mode"], rest_value, float_settings[address])
                           if address in float_settings else rest_value)
                channel.set_default(default)
                record.setdefault("defaults", {})[address] = default
                if address in floats:
                    record["tracks"][address] = self.add_keys(channel, floats[address], spec["mode"], rest_value, ticks)
        return actor_binding

    def author_take(self, entry, *, resolved_bindings=None):
        ue = self.ue
        plan = entry["plan"]
        if resolved_bindings is None:
            resolved_bindings = self.resolve_bindings(plan)
        ticks = plan["tick_resolution"]["numerator"] * plan["display_rate"]["denominator"]
        ticks //= plan["tick_resolution"]["denominator"] * plan["display_rate"]["numerator"]
        object_path = plan["sequence"]
        package, name = object_path.split(".", 1)
        folder = package.rsplit("/", 1)[0]
        destination = self.package_path(object_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        record = {"take": plan["take"], "sequence": object_path, "plan_sha256": digest(plan), "bindings": {}}
        with reserve(destination):
            if self.assets.does_asset_exist(package):
                raise FileExistsError(f"A take already exists at {package}")
            sequence = self.tools.create_asset(name, folder, ue.LevelSequence, ue.LevelSequenceFactoryNew())
            if sequence is None or sequence.get_path_name() != object_path:
                raise RuntimeError(f"Could not create {object_path}")
            dr, tr = plan["display_rate"], plan["tick_resolution"]
            native_tick = sequence.get_tick_resolution()
            if (native_tick.numerator, native_tick.denominator) != (tr["numerator"], tr["denominator"]):
                sequence.set_tick_resolution_directly(ue.FrameRate(tr["numerator"], tr["denominator"]))
            sequence.set_display_rate(ue.FrameRate(dr["numerator"], dr["denominator"]))
            start, end = plan["frame_range"]["start_frame"], plan["frame_range"]["end_frame_exclusive"]
            sequence.set_playback_start(start)
            sequence.set_playback_end(end)
            camera_binding = None
            for role, binding, actor in resolved_bindings:
                rec = record["bindings"][role] = {"actor_label": actor.get_actor_label()}
                bound = self.author_binding(sequence, binding, actor, ticks, rec)
                if role == plan["camera_role"]:
                    camera_binding = bound
            if camera_binding is None:
                raise ValueError("The plan has no camera binding")
            cut = sequence.add_track(ue.MovieSceneCameraCutTrack).add_section()
            cut.set_range(start, end)
            cut.set_camera_binding_id(sequence.get_binding_id(camera_binding))
            if plan["sound"]:
                sound = ue.load_asset(plan["sound"])
                if not isinstance(sound, ue.SoundWave):
                    raise ValueError(f"{plan['sound']} is not a SoundWave")
                origin = plan["audio_origin_frame"]
                frames = math.ceil(sound.get_editor_property("duration") * dr["numerator"] / dr["denominator"])
                audio = sequence.add_track(ue.MovieSceneAudioTrack).add_section()
                audio.set_sound(sound)
                audio.set_range(origin, origin + frames)
                audio.set_start_offset(ue.FrameNumber(0))
                audio.set_looping(False)
                record["audio"] = {"sound": plan["sound"], "start_frame": origin, "end_frame": origin + frames}
            record["take_metadata"] = self.take_metadata(sequence, entry, plan)
            record["marked_frames"] = self.mark_beats(sequence, plan)
            if not self.assets.save_loaded_asset(sequence, only_if_is_dirty=False):
                raise RuntimeError(f"Unreal failed to save {object_path}")
            record["package_sha256"] = file_sha256(destination)
            reloaded, error = ue.EditorLoadingAndSavingUtils.reload_packages(
                [sequence.get_package()], ue.ReloadPackagesInteractionMode.ASSUME_NEGATIVE)
            if not reloaded or str(error):
                raise RuntimeError(f"Could not reload {object_path}: {error}")
            loaded = ue.load_asset(object_path)
            snapshot = Inspector(ue).sequence(loaded)
            record["readback"] = self.verify(plan, record, snapshot, ticks)
            record["snapshot"] = snapshot
            record["snapshot_sha256"] = digest(snapshot)
            if file_sha256(destination) != record["package_sha256"]:
                raise RuntimeError("The saved take changed during readback")
        return record

    def take_metadata(self, sequence, entry, plan):
        """Lineage note (visible in Sequencer's Takes tooltip) and, with the Takes plugin, a native slate."""
        ue = self.ue
        provenance = plan["provenance"]
        origin = provenance["origin"]
        lineage = ""
        if origin["kind"] != "proposal":
            lineage = f" | {origin['kind']} of {', '.join(origin['parents'])}: {origin['reason']}"
        note = (f"{plan['take']} {provenance['name']}: {provenance['intent']} | components: "
                f"{', '.join(c['use'] for c in provenance['components'])}{lineage}")[:2000]
        result = {"notes": note}
        meta = sequence.find_or_add_meta_data_by_class(ue.MovieSceneMetaData)
        meta.set_notes(note)
        cls = getattr(ue, "TakeMetaData", None)
        if cls is None or "slate" not in entry:
            self.note("TakeMetaData unavailable (enable the Takes plugin to register native takes by slate)")
            return result
        take = sequence.find_or_add_meta_data_by_class(cls)
        take.set_slate(entry["slate"], False)
        take.set_take_number(int(plan["take_number"]), False)
        take.set_description(note[:1000])
        result.update(slate=entry["slate"], take_number=int(plan["take_number"]))
        return result

    def mark_beats(self, sequence, plan):
        """Show the brief's beats as Sequencer marked frames so timing is legible in the editor."""
        ue = self.ue
        marks = []
        for name, frame in sorted(plan["provenance"]["beats"].items(), key=lambda item: item[1]):
            if name in ("start", "end"):
                continue
            mark = ue.MovieSceneMarkedFrame()
            mark.set_editor_property("frame_number", ue.FrameNumber(frame))
            mark.set_editor_property("label", name)
            sequence.add_marked_frame_to_sequence(mark, ue.MovieSceneTimeUnit.DISPLAY_RATE)
            marks.append({"label": name, "frame": frame})
        return marks

    # ---------------------------------------------------------------- readback
    def verify(self, plan, record, snapshot, ticks):
        rows = {b["binding_id"].upper(): b for b in snapshot["bindings"]}
        checked = defaults_checked = 0
        for name, rec in record["bindings"].items():
            row = rows.get(rec["binding_id"].upper())
            if row is None:
                raise RuntimeError(f"Binding for {name} missing after reload")
            native_tracks = list(row["tracks"])
            for child_id in rec.get("component_bindings", {}).values():
                child = rows.get(child_id.upper())
                if child is None or (child.get("parent_id") or "").upper() != rec["binding_id"].upper():
                    raise RuntimeError(f"Component binding for {name} lost its parent after reload")
                native_tracks += child["tracks"]
            for address, default in rec.get("defaults", {}).items():
                channel = self.find_channel(native_tracks, address)
                if channel.get("default") is None or not math.isclose(channel["default"], default, rel_tol=1e-5, abs_tol=1e-3):
                    raise RuntimeError(f"{name}.{address}: default {channel.get('default')} differs from {default}")
                defaults_checked += 1
            for address, written in rec["tracks"].items():
                channel = self.find_channel(native_tracks, address)
                keys = channel["keys"]
                if len(keys) != len(written):
                    raise RuntimeError(f"{name}.{address}: expected {len(written)} keys, read {len(keys)}")
                for want, got in zip(written, keys):
                    interp, tangent = EXPECT[want["interpolation"]]
                    if (got["tick"] != want["tick"] or f".{interp}:" not in got["interpolation"]
                            or (tangent and f".{tangent}:" not in got["tangent_mode"])
                            or not math.isclose(got["value"], want["value"], rel_tol=1e-5, abs_tol=1e-3)):
                        raise RuntimeError(f"{name}.{address}: key readback {got} differs from {want}")
                    checked += 1
        dr, tr = plan["display_rate"], plan["tick_resolution"]
        if (snapshot["display_rate"] != {"numerator": dr["numerator"], "denominator": dr["denominator"]}
                or snapshot["tick_resolution"] != {"numerator": tr["numerator"], "denominator": tr["denominator"]}):
            raise RuntimeError("Display rate or tick resolution differs from the plan after reload")
        expected_playback = {"start_tick": plan["frame_range"]["start_frame"] * ticks,
                             "end_tick_exclusive": plan["frame_range"]["end_frame_exclusive"] * ticks}
        if snapshot["playback"] != expected_playback:
            raise RuntimeError(f"Playback range {snapshot['playback']} differs from the plan {expected_playback}")
        audio = [s for t in snapshot["root_tracks"] if t["class"] == "MovieSceneAudioTrack" for s in t["sections"]]
        if plan["sound"]:
            want = record.get("audio", {})
            if (len(audio) != 1 or audio[0].get("sound") != plan["sound"]
                    or audio[0]["range"]["start_tick"] != want.get("start_frame", 0) * ticks):
                raise RuntimeError(f"The planned reference audio did not survive reload: {audio}")
        elif audio:
            raise RuntimeError("The take has audio the plan did not ask for")
        cuts = [t for t in snapshot["root_tracks"] if t["class"] == "MovieSceneCameraCutTrack"]
        camera_id = record["bindings"][plan["camera_role"]]["binding_id"].upper()
        if len(cuts) != 1 or len(cuts[0]["sections"]) != 1 or cuts[0]["sections"][0]["camera_binding_id"].upper() != camera_id:
            raise RuntimeError("Camera cut does not target the camera binding after reload")
        return {"keys_verified": checked, "defaults_verified": defaults_checked, "camera_cut": "verified",
                "playback_and_rates": "verified",
                "audio": "verified" if plan["sound"] else "none planned",
                "audio_tracks": sum(t["class"] == "MovieSceneAudioTrack" for t in snapshot["root_tracks"])}

    @staticmethod
    def find_channel(tracks, address):
        if address in TRANSFORM_ORDER or "." in address and address.split(".", 1)[1] in TRANSFORM_ORDER:
            channel_name = address if address in TRANSFORM_ORDER else address.split(".", 1)[1]
            for track in tracks:
                if track["class"] == "MovieScene3DTransformTrack":
                    for channel in track["sections"][0]["channels"]:
                        if channel["name"] == channel_name:
                            return channel
        else:
            for kind_table in NATIVE.values():
                spec = kind_table.get(address)
                if spec and spec["track"] == "float":
                    for track in tracks:
                        if track["class"] == "MovieSceneFloatTrack" and track.get("property_path") == spec["path"]:
                            return track["sections"][0]["channels"][0]
        raise RuntimeError(f"Track for {address} missing after reload")


def author_reel(ue, request):
    """Lay every take of a pass end to end on one Cinematic Shot track.

    Each shot section points at an unmodified take, so the director can play the pass as a
    reel in Sequencer and use the shot's native Takes menu to swap in any other take.
    """
    assets = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
    tools = ue.AssetToolsHelpers.get_asset_tools()
    content = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_content_dir())).resolve()
    if not request.get("takes"):
        raise ValueError("A reel needs at least one take")
    object_path = request["reel"]
    package, name = object_path.split(".", 1)
    destination = (content / package.removeprefix("/Game/")).with_suffix(".uasset").resolve()
    if not package.startswith("/Game/") or not destination.is_relative_to(content):
        raise ValueError(f"The reel must be a /Game package inside the project Content: {object_path}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with reserve(destination):
        if assets.does_asset_exist(package):
            raise FileExistsError(f"The reel already exists: {package}")
        reel = tools.create_asset(name, package.rsplit("/", 1)[0], ue.LevelSequence, ue.LevelSequenceFactoryNew())
        rate = request["display_rate"]
        reel.set_display_rate(ue.FrameRate(rate["numerator"], rate["denominator"]))
        track = reel.add_track(ue.MovieSceneCinematicShotTrack)
        cursor, sections = 0, []
        for entry in request["takes"]:
            take = ue.load_asset(entry["sequence"])
            if not isinstance(take, ue.LevelSequence):
                raise ValueError(f"{entry['sequence']} is not a saved Level Sequence")
            section = track.add_section()
            section.set_sequence(take)
            section.set_range(cursor, cursor + int(entry["frames"]))
            section.set_shot_display_name(entry["label"][:120])
            sections.append({"take": entry["take"], "sequence": entry["sequence"], "start_frame": cursor,
                             "end_frame": cursor + int(entry["frames"])})
            cursor += int(entry["frames"]) + int(request.get("gap_frames", 0))
        reel.set_playback_start(0)
        reel.set_playback_end(sections[-1]["end_frame"])
        if not assets.save_loaded_asset(reel, only_if_is_dirty=False):
            raise RuntimeError("Could not save the reel")
        digest_before = file_sha256(destination)
        reloaded, error = ue.EditorLoadingAndSavingUtils.reload_packages(
            [reel.get_package()], ue.ReloadPackagesInteractionMode.ASSUME_NEGATIVE)
        if not reloaded or str(error):
            raise RuntimeError(f"Could not reload the reel: {error}")
        loaded = ue.load_asset(object_path)
        tracks = [t for t in loaded.get_tracks() if isinstance(t, ue.MovieSceneCinematicShotTrack)]
        read = [s.get_sequence().get_path_name() for s in tracks[0].get_sections()] if tracks else []
        if sorted(read) != sorted(e["sequence"] for e in request["takes"]):
            raise RuntimeError(f"Reel readback lists {read}")
    return {"sequence": object_path, "package_sha256": digest_before, "sections": sections}


def NATIVE_SPEC(binding, address):
    return NATIVE[binding["kind"]][address]


def main():
    import unreal as ue

    request = json.loads(Path(os.environ[REQUEST_ENV]).read_text(encoding="utf-8-sig"))
    result = {"schema": RECEIPT_SCHEMA, "status": "failed", "editor_pid": os.getpid(), "takes": []}
    author = None
    try:
        project = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.get_project_file_path())).resolve(strict=True)
        if not project.samefile(request["project_file"]):
            raise ValueError(f"Unreal is running a different project: {project}")
        if request.get("operation") == "reel":
            result["reel"] = author_reel(ue, request)
            result.update(status="succeeded", launcher_completion="pending", project_file=str(project),
                          engine_version=ue.SystemLibrary.get_engine_version())
            raise SystemExit
        maps = {entry["plan"]["map"] for entry in request["takes"]}
        if len(maps) != 1:
            raise ValueError("All takes in one authoring job must share the stage map")
        author = Author(ue, request)
        author.load_stage(maps.pop())
        prepared = [(entry, author.resolve_bindings(entry["plan"])) for entry in request["takes"]]
        for entry, bindings in prepared:
            result["takes"].append(author.author_take(entry, resolved_bindings=bindings))
        if file_sha256(author.package_path(request["takes"][0]["plan"]["map"], ".umap")) != author.map_sha256:
            raise RuntimeError("The stage map changed while authoring takes")
        result.update(status="succeeded", launcher_completion="pending", project_file=str(project),
                      engine_version=ue.SystemLibrary.get_engine_version(), map_sha256=author.map_sha256)
    except SystemExit:
        pass
    except Exception as error:
        import traceback
        result["error"] = f"{type(error).__name__}: {error}"
        result["traceback"] = traceback.format_exc()[-6000:]
        ue.log_error(f"TreatmentAuthor failed: {error}")
    if author is not None:
        result["notes"] = author.notes
    receipt = Path(request["receipt"])
    with open(receipt.with_suffix(".tmp"), "w", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
    os.replace(receipt.with_suffix(".tmp"), receipt)


if __name__ == "__main__":
    main()
