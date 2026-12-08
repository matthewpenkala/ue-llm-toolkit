"""Native implementation for the dedicated shot revision commandlet."""

import copy
import hashlib
import json
import math
import os
import re
import struct
import tempfile
from contextlib import contextmanager
from pathlib import Path


ASSET = re.compile(r"/Game/(?:[\w-]+/)*([\w-]+)\.\1")
GUID = re.compile(r"[0-9A-Fa-f]{32}")
SHA256 = re.compile(r"[a-f0-9]{64}")
SCALAR = {"MovieSceneFloatTrack": "MovieSceneFloatSection", "MovieSceneDoubleTrack": "MovieSceneDoubleSection"}
SUPPORTED_TRACKS = {*SCALAR, "MovieScene3DTransformTrack", "MovieSceneCameraCutTrack",
                    "MovieSceneAudioTrack", "MovieSceneSpawnTrack", "MovieSceneBoolTrack"}
NUMERIC = {"MovieSceneScriptingFloatChannel", "MovieSceneScriptingDoubleChannel"}
LIMITS = {"bindings": 128, "tracks": 256, "sections": 512, "channels": 1024, "keys": 4096}
CONTROL_FIELDS = "binding_id track_index section_index channel_index key_index expected_tick expected_value"
MAX_EDITS = 256
TRANSFORM_CHANNELS = {f"{axis}.{component}" for axis in ("Location", "Scale") for component in "XYZ"}
REVISION_READBACK = {"revise": "saved_package_reloaded", "verify_existing": "existing_saved_package_inspected"}


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def read_json(path):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"Repeated request field: {key}")
            obj[key] = value
        return obj

    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def read_request(path):
    request = read_json(path)
    validate_request(request)
    return request


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_new_json(destination, payload):
    stream = tempfile.NamedTemporaryFile(mode="w", dir=destination.parent, encoding="utf-8", delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        if os.name == "nt":
            # Windows rename refuses an existing file, even on volumes without hard links.
            pending.rename(destination)
        else:
            os.link(pending, destination)
    finally:
        pending.unlink(missing_ok=True)
    return destination


def fields(obj, required):
    if not isinstance(obj, dict) or obj.keys() != set(required.split()):
        raise ValueError(f"Expected exactly these fields: {required}")


def integer(value, description, minimum=-(2**31)):
    if type(value) is not int or not minimum <= value < 2**31:
        raise ValueError(f"Invalid integer for {description}")
    return value


def validate_request(req):
    if not isinstance(req, dict) or req.get("operation") not in ("inspect", *REVISION_READBACK):
        raise ValueError("operation must be inspect, revise, or verify_existing")
    revise = req["operation"] != "inspect"
    extra = ""
    if revise:
        extra = " output_sequence expected_snapshot_sha256" + (" edits" if "edits" in req else " control new_tick")
    fields(req, "operation project_file sequence" + extra)
    if not isinstance(req["project_file"], str):
        raise ValueError("project_file must be the absolute path to an existing .uproject")
    project = Path(req["project_file"])
    if not project.is_absolute() or not project.is_file() or project.suffix.lower() != ".uproject":
        raise ValueError("project_file must be the absolute path to an existing .uproject")
    for name in (("sequence", "output_sequence") if revise else ("sequence",)):
        if not isinstance(req[name], str) or not ASSET.fullmatch(req[name]):
            raise ValueError(f"{name} must be a canonical /Game/Folder/Asset.Asset path")
    if revise:
        if req["output_sequence"].casefold() == req["sequence"].casefold():
            raise ValueError("The revision requires a distinct output_sequence")
        if not isinstance(req["expected_snapshot_sha256"], str) or not SHA256.fullmatch(req["expected_snapshot_sha256"]):
            raise ValueError("expected_snapshot_sha256 must identify an inspection receipt")
        if "edits" in req:
            if not isinstance(req["edits"], list) or not 1 <= len(req["edits"]) <= MAX_EDITS:
                raise ValueError(f"edits must contain 1 to {MAX_EDITS} key moves")
            for edit in req["edits"]:
                fields(edit, CONTROL_FIELDS + " new_tick")
                validate_control(edit)
                integer(edit["new_tick"], "new_tick")
        else:
            fields(req["control"], CONTROL_FIELDS)
            validate_control(req["control"])
            integer(req["new_tick"], "new_tick")


def validate_control(control):
    if not isinstance(control["binding_id"], str) or not GUID.fullmatch(control["binding_id"]):
        raise ValueError("binding_id must be the exact 32-digit binding GUID")
    for name in ("track_index", "section_index", "channel_index", "key_index"):
        integer(control[name], name, 0)
    integer(control["expected_tick"], "expected_tick")
    value = control["expected_value"]
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected_value must be a finite number")


def parse_section_range(text):
    # FMovieSceneFrameRange::ExportTextItem writes its native tick bounds.
    pattern = r"(Open|Exclusive|Inclusive):(-?\d+):(Open|Exclusive|Inclusive):(-?\d+)"
    match = re.fullmatch(pattern, text)
    if not match:
        raise ValueError(f"Unrecognized native section range {text!r}")
    low, start, high, end = match.groups()
    return {"start_tick": None if low == "Open" else int(start) + (low == "Exclusive"),
            "end_tick_exclusive": None if high == "Open" else int(end) + (high == "Inclusive")}


def playback_tick(seconds, rate):
    # The scripting playback range floors display frames. Its seconds accessor
    # returns a float32. Accept only a tick whose float32 image is unique.
    numerator, denominator = rate["numerator"], rate["denominator"]
    tick = round(seconds * numerator / denominator)
    encoded = struct.pack("f", seconds)
    candidates = [n for n in (tick - 1, tick, tick + 1)
                  if struct.pack("f", n * denominator / numerator) == encoded]
    if candidates != [tick]:
        raise ValueError("Playback bound cannot be recovered unambiguously at the native tick resolution")
    return integer(tick, "playback bound")


def check_range(tick, bounds, what):
    low, high = bounds["start_tick"], bounds["end_tick_exclusive"]
    if (low is not None and tick < low) or (high is not None and tick >= high):
        raise ValueError(f"{what} lies outside the section or playback range")


def selected(snapshot, control):
    matches = [b for b in snapshot["bindings"] if b["binding_id"].upper() == control["binding_id"].upper()]
    if len(matches) != 1:
        raise ValueError("Binding selector does not match exactly once")
    try:
        track = matches[0]["tracks"][control["track_index"]]
        section = track["sections"][control["section_index"]]
        channel = section["channels"][control["channel_index"]]
        key = channel["keys"][control["key_index"]]
    except (IndexError, KeyError) as exc:
        raise ValueError("Track, section, channel or key selector is out of range") from exc
    return track, section, channel, key


def float32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def predict_linear_tangents(channel, segments):
    # UE 5.7 MovieSceneCurveChannelImpl::AutoSetTangents stores these slopes
    # as floats. A segment's slope depends on its final key spacing.
    keys = channel["keys"]
    for i in segments:
        left, right = keys[i], keys[i + 1]
        delta = right["value"] - left["value"]
        if channel["class"] == "MovieSceneScriptingFloatChannel":
            delta = float32(delta)
        slope = float32(delta / (right["tick"] - left["tick"]))
        if ".RCIM_LINEAR:" in left["interpolation"]:
            left["leave"] = slope
        if ".RCIM_LINEAR:" in right["interpolation"]:
            right["arrive"] = slope


def assert_inventory(expected, actual, stage, path="snapshot"):
    if isinstance(expected, dict) and isinstance(actual, dict) and expected.keys() == actual.keys():
        for name in expected:
            assert_inventory(expected[name], actual[name], stage, f"{path}.{name}")
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for i, (a, b) in enumerate(zip(expected, actual)):
            assert_inventory(a, b, stage, f"{path}[{i}]")
    elif expected != actual:
        raise RuntimeError(f"{stage}: {path} expected {str(expected)[:120]}, observed {str(actual)[:120]}")


def changed_linear_tangents(before, after, control):
    before_keys = selected(before, control)[2]["keys"]
    after_keys = selected(after, control)[2]["keys"]
    return [{"key_index": i, "field": field, "before": old[field], "after": new[field]}
            for i, (old, new) in enumerate(zip(before_keys, after_keys))
            for field in ("arrive", "leave") if old[field] != new[field]]


def plan_snapshot(snapshot, control, new_tick):
    return plan_moves(snapshot, [{**control, "new_tick": new_tick}], allow_transform=False)


def channel_moves(edits):
    groups = {}
    for edit in edits:
        selector = (edit["binding_id"].upper(), edit["track_index"], edit["section_index"], edit["channel_index"])
        group = groups.setdefault(selector, {})
        index = edit["key_index"]
        if index in group:
            raise ValueError("A native key may only be selected once per revision")
        group[index] = edit
    return groups.values()


def plan_moves(snapshot, edits, *, allow_transform=True):
    if snapshot["unsupported_for_revision"]:
        raise ValueError("Unsupported protected inventory: " + ", ".join(snapshot["unsupported_for_revision"]))
    planned = copy.deepcopy(snapshot)
    for group in channel_moves(edits):
        plan_channel(snapshot, planned, group, allow_transform)
    return planned


def plan_channel(snapshot, planned, group, allow_transform):
    track, section, channel, _ = selected(planned, next(iter(group.values())))
    scalar = (track["class"] in SCALAR and SCALAR[track["class"]] == section["class"]
              and len(section["channels"]) == 1)
    transform = (allow_transform and track["class"] == "MovieScene3DTransformTrack"
                 and section["class"] == "MovieScene3DTransformSection"
                 and channel.get("name") in TRANSFORM_CHANNELS
                 and channel["class"] == "MovieSceneScriptingDoubleChannel")
    if (not (scalar or transform) or not track.get("property_path") or channel["class"] not in NUMERIC
            or len(track["sections"]) != 1):
        raise ValueError("Select a single-section scalar property or an explicit transform axis")
    if transform and snapshot.get("schema_version", 1) >= 2 and section.get("absolute_blend") is not True:
        raise ValueError("Only absolute transform sections can be retimed")
    if section["locked"] or not section["active"]:
        raise ValueError("Cannot revise a locked or inactive section")
    keys = channel["keys"]
    original = [key["tick"] for key in keys]
    for index, edit in group.items():
        if index >= len(keys):
            raise ValueError("Key selector is out of range")
        key = keys[index]
        if key["tick"] != edit["expected_tick"] or key["value"] != edit["expected_value"]:
            raise ValueError("Selected key differs from its expected tick or value")
        if edit["new_tick"] == key["tick"]:
            raise ValueError("new_tick must change the key time")
        for bounds in (section["range"], snapshot["playback"]):
            check_range(key["tick"], bounds, "Selected key")
            check_range(edit["new_tick"], bounds, "New tick")
        key["tick"] = edit["new_tick"]
    times = [key["tick"] for key in keys]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("Moving a key onto or across another key is unsupported")
    for item in keys:
        if ".RCIM_CUBIC:" in item["interpolation"] and "AUTO:" in item["tangent_mode"]:
            raise ValueError("Automatic cubic tangents on the selected channel require a separate curve edit")
        weight_mode = item.get("tangent_weight_mode")
        if (".RCIM_LINEAR:" in item["interpolation"] and weight_mode is not None
                and ".RCTWM_WEIGHTED_NONE:" not in weight_mode):
            raise ValueError("Weighted linear keys on the selected channel require a separate curve edit")
    predict_linear_tangents(channel, [i for i in range(len(keys) - 1)
                                     if times[i + 1] - times[i] != original[i + 1] - original[i]])


def plan_revision(snapshot, request):
    if "edits" in request:
        return plan_moves(snapshot, request["edits"])
    return plan_snapshot(snapshot, request["control"], request["new_tick"])


def revision_evidence(before, after, request):
    if "edits" not in request:
        control = request["control"]
        evidence = {"changed": {**control, "new_tick": request["new_tick"]},
                    "derived_linear_tangents": changed_linear_tangents(before, after, control)}
        if request["operation"] == "verify_existing":
            evidence["request_project_file"] = request["project_file"]
        return evidence
    tangents = []
    for group in channel_moves(request["edits"]):
        control = next(iter(group.values()))
        adjusted = changed_linear_tangents(before, after, control)
        if adjusted:
            tangents.append({**{name: control[name] for name in
                                ("binding_id", "track_index", "section_index", "channel_index")}, "keys": adjusted})
    return {"changes": request["edits"], "request_project_file": request["project_file"],
            "derived_linear_tangents": tangents}


def apply_key_moves(ue, output, edits):
    bindings = {b.get_id().export_text().upper(): b for b in output.get_bindings()}
    for group in channel_moves(edits):
        control = next(iter(group.values()))
        binding = bindings[control["binding_id"].upper()]
        section = binding.get_tracks()[control["track_index"]].get_sections()[control["section_index"]]
        if section.get_class().get_name() == "MovieScene3DTransformSection":
            if not is_absolute_transform(ue, section):
                raise ValueError("Only absolute transform sections can be retimed")
        keys = section.get_all_channels()[control["channel_index"]].get_keys()
        # Vacate occupied destinations before moving into them. Final order was
        # checked as a whole, so neither sweep can cross a stationary neighbor.
        left = [i for i in sorted(group) if group[i]["new_tick"] < group[i]["expected_tick"]]
        right = [i for i in sorted(group, reverse=True) if group[i]["new_tick"] > group[i]["expected_tick"]]
        for index in left + right:
            keys[index].set_time(ue.FrameNumber(group[index]["new_tick"]), 0.0, ue.MovieSceneTimeUnit.TICK_RESOLUTION)


def rate_record(rate):
    if rate.numerator <= 0 or rate.denominator <= 0:
        raise ValueError("Invalid native sequence rate")
    return {"numerator": rate.numerator, "denominator": rate.denominator}


def is_absolute_transform(ue, section):
    blend = section.get_blend_type()
    return blend.is_valid and blend.blend_type == ue.MovieSceneBlendType.ABSOLUTE


class Inspector:
    def __init__(self, ue, schema=2):
        self.ue = ue
        self.schema = schema
        self.counts = dict.fromkeys(LIMITS, 0)
        self.unsupported = set()

    def count(self, kind, size):
        self.counts[kind] += size
        if self.counts[kind] > LIMITS[kind]:
            raise ValueError(f"Sequence exceeds the inspection limit of {LIMITS[kind]} {kind}")

    def channel(self, channel):
        kind = channel.get_class().get_name()
        row = {"class": kind, "name": str(channel.channel_name)}
        if kind == "MovieSceneScriptingActorReferenceChannel":
            # UE 5.7's actor-reference API exposes a default binding and key
            # array, but no key count. Inspect its binding IDs without resolving
            # actors or loading the shot map.
            row["default"] = channel.get_default().export_text()
            keys = channel.get_keys()
            self.count("keys", len(keys))
            row["keys"] = [{"tick": key.get_time(self.ue.MovieSceneTimeUnit.TICK_RESOLUTION).frame_number.value,
                            "binding_native": key.get_value().export_text()} for key in keys]
            return row
        if kind not in NUMERIC | {"MovieSceneScriptingBoolChannel", "MovieSceneScriptingIntegerChannel"}:
            self.unsupported.add(kind)
            row["coverage"] = "identifier_only"
            return row
        self.count("keys", channel.get_num_keys())
        row["default"] = channel.get_default() if channel.has_default() else None
        if kind in NUMERIC:
            row["pre_extrapolation"] = str(channel.get_pre_infinity_extrapolation())
            row["post_extrapolation"] = str(channel.get_post_infinity_extrapolation())
        row["keys"] = []
        for key in channel.get_keys():
            t = key.get_time(self.ue.MovieSceneTimeUnit.TICK_RESOLUTION)
            if t.sub_frame != 0:
                raise ValueError("Unexpected fractional native key tick")
            item = {"tick": t.frame_number.value, "value": key.get_value()}
            if kind in NUMERIC:
                item.update(interpolation=str(key.get_interpolation_mode()), tangent_mode=str(key.get_tangent_mode()),
                            tangent_weight_mode=str(key.get_tangent_weight_mode()), arrive=key.get_arrive_tangent(),
                            leave=key.get_leave_tangent(), arrive_weight=key.get_arrive_tangent_weight(),
                            leave_weight=key.get_leave_tangent_weight())
            row["keys"].append(item)
        return row

    def section(self, section):
        kind = section.get_class().get_name()
        row = {"class": kind, "row": section.get_row_index(), "active": section.is_active(),
               "locked": section.is_locked(), "range": parse_section_range(
                   section.get_editor_property("section_range").export_text())}
        if kind == "MovieSceneCameraCutSection":
            target = section.get_camera_binding_id()
            row["camera_binding_id"] = target.get_editor_property("guid").export_text()
            row["camera_binding_native"] = target.export_text()
        elif kind == "MovieSceneAudioSection":
            sound = section.get_sound()
            row["sound"] = sound.get_path_name() if sound else None
            row["audio_start_offset_ticks"] = section.get_start_offset().value
            row["looping"] = section.get_looping()
        elif isinstance(section, self.ue.MovieSceneSubSection):
            child = section.get_sequence()
            row["subsequence"] = child.get_path_name() if child else None
        if self.schema >= 2 and kind == "MovieScene3DTransformSection":
            row["absolute_blend"] = is_absolute_transform(self.ue, section)
        channels = section.get_all_channels()
        self.count("channels", len(channels))
        row["channels"] = [self.channel(channel) for channel in channels]
        return row

    def tracks(self, tracks):
        self.count("tracks", len(tracks))
        result = []
        for track in tracks:
            kind = track.get_class().get_name()
            if kind not in SUPPORTED_TRACKS:
                self.unsupported.add(kind)
            sections = track.get_sections()
            self.count("sections", len(sections))
            row = {"class": kind, "name": str(track.get_display_name()),
                   "sections": [self.section(section) for section in sections]}
            if isinstance(track, self.ue.MovieScenePropertyTrack):
                row["property_path"] = track.get_property_path()
            result.append(row)
        return result

    def sequence(self, sequence):
        tick_rate = rate_record(sequence.get_tick_resolution())
        bindings = sequence.get_bindings()
        self.count("bindings", len(bindings))
        spawnable = {b.get_id().export_text() for b in sequence.get_spawnables()}
        possessable = {b.get_id().export_text() for b in sequence.get_possessables()}
        rows = []
        for binding in bindings:
            guid = binding.get_id().export_text()
            parent = binding.get_parent()
            if guid in spawnable and guid not in possessable:
                kind = "spawnable"
            elif guid in possessable and guid not in spawnable:
                kind = "possessable"
            else:
                kind = "custom_or_mixed"
                self.unsupported.add("custom_or_mixed binding")
            rows.append({"binding_id": guid, "name": str(binding.get_display_name()),
                         "parent_id": parent.get_id().export_text() if parent.is_valid() else None,
                         "kind": kind,
                         "tracks": self.tracks(binding.get_tracks())})
        roots = self.tracks(sequence.get_tracks())
        return {"schema_version": self.schema, "time_space": "sequence_local_ticks",
                "display_rate": rate_record(sequence.get_display_rate()), "tick_resolution": tick_rate,
                "playback": {"start_tick": playback_tick(sequence.get_playback_start_seconds(), tick_rate),
                             "end_tick_exclusive": playback_tick(sequence.get_playback_end_seconds(), tick_rate)},
                "bindings": sorted(rows, key=lambda b: b["binding_id"]), "root_tracks": roots,
                "unsupported_for_revision": sorted(self.unsupported)}


def package_file(content, asset):
    relative = asset.removeprefix("/Game/").split(".")[0]
    path = (content / relative).with_suffix(".uasset").resolve()
    if not path.is_relative_to(content):
        raise ValueError("Resolved package is outside project Content")
    if any(path.with_suffix(ext).exists() for ext in (".umap", ".uexp", ".ubulk", ".uptnl")):
        raise ValueError("Expected a standalone Level Sequence .uasset package")
    return path


@contextmanager
def reserve(path):
    lock = path.with_name(path.name + ".shot-lock")
    with lock.open("x", encoding="ascii") as stream:
        stream.write(str(os.getpid()))
    try:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Destination already exists: {path}")
        yield
    finally:
        lock.unlink()


def load_sequence(ue, path):
    asset = ue.load_asset(path)
    if not isinstance(asset, ue.LevelSequence) or asset.get_path_name() != path:
        raise ValueError(f"Expected a saved Level Sequence at the exact object path {path}")
    return asset


def inspect_existing(ue, source_file, output_file, output_path, source_hash, planned):
    if source_file.samefile(output_file):
        raise ValueError("The candidate and source must be separate saved packages")
    output_hash = file_digest(output_file)
    output = load_sequence(ue, output_path)
    if output.get_package() in ue.EditorLoadingAndSavingUtils.get_dirty_content_packages():
        raise ValueError("Candidate package has unsaved editor changes")
    after = Inspector(ue, planned["schema_version"]).sequence(output)
    assert_inventory(planned, after, "Existing candidate")
    if file_digest(source_file) != source_hash or file_digest(output_file) != output_hash:
        raise RuntimeError("A saved package changed during candidate verification")
    return output_hash, after


def run(request):
    """Return an inspection or verified revision receipt. Raises on any mismatch."""
    import unreal as ue

    validate_request(request)
    project = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.get_project_file_path())).resolve(strict=True)
    if not project.samefile(request["project_file"]):
        raise ValueError(f"Unreal is running a different project: {project}")
    content = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_content_dir())).resolve(strict=True)
    source_path = request["sequence"]
    source_file = package_file(content, source_path)
    source_hash = file_digest(source_file)
    source = load_sequence(ue, source_path)
    if source.get_package() in ue.EditorLoadingAndSavingUtils.get_dirty_content_packages():
        raise ValueError("Source package has unsaved editor changes")
    before = Inspector(ue).sequence(source)
    identity = {"project_file": str(project), "sequence": source_path, "source_file_sha256": source_hash,
                "snapshot": before}
    operation = request["operation"]
    if operation in REVISION_READBACK and digest(identity) != request["expected_snapshot_sha256"]:
        # An older project-bound inspection can still describe the same saved source.
        legacy = Inspector(ue, schema=1).sequence(source)
        legacy_identity = {**identity, "snapshot": legacy}
        if digest(legacy_identity) == request["expected_snapshot_sha256"]:
            before, identity = legacy, legacy_identity
    receipt = {**identity, "status": "succeeded", "launcher_completion": "pending",
               "operation": request["operation"], "editor_pid": os.getpid(),
               "engine_version": ue.SystemLibrary.get_engine_version(),
               "request_sha256": digest(request), "snapshot_sha256": digest(identity)}
    if operation == "inspect":
        if file_digest(source_file) != source_hash:
            raise RuntimeError("Source package changed during inspection")
        return receipt
    if request["expected_snapshot_sha256"] != receipt["snapshot_sha256"]:
        raise ValueError("Stale source snapshot or package identity")
    planned = plan_revision(before, request)
    output_path = request["output_sequence"]
    output_file = package_file(content, output_path)
    if operation == "verify_existing":
        output_hash, after = inspect_existing(ue, source_file, output_file, output_path, source_hash, planned)
    else:
        edits = request["edits"] if "edits" in request else [{**request["control"], "new_tick": request["new_tick"]}]
        output_hash, after = save_revision(ue, source, source_file, source_hash, output_file, output_path, before,
                                           planned, edits)
    receipt.update(output_sequence=output_path, output_file_sha256=output_hash, after_snapshot=after,
                   readback=REVISION_READBACK[operation], **revision_evidence(before, after, request))
    return receipt


def save_revision(ue, source, source_file, source_hash, output_file, output_path, before, planned, edits):
    schema = before["schema_version"]
    subsystem = ue.get_editor_subsystem(ue.EditorAssetSubsystem)
    with reserve(output_file):
        if subsystem.does_asset_exist(output_path):
            raise FileExistsError(f"Destination already exists in the registry: {output_path}")
        if ue.SourceControl.is_enabled():
            raise ValueError("Unreal can auto-save duplicates under source control. Use the dedicated -nop4 launcher")
        output = subsystem.duplicate_loaded_asset(source, output_path)
        if not isinstance(output, ue.LevelSequence) or output.get_path_name() != output_path:
            raise RuntimeError("Unreal could not duplicate the Level Sequence at the requested new path")
        assert_inventory(before, Inspector(ue, schema).sequence(output), "Duplicate before editing")
        apply_key_moves(ue, output, edits)
        assert_inventory(planned, Inspector(ue, schema).sequence(output), "After retiming the selected keys")
        if output_file.exists() or file_digest(source_file) != source_hash:
            raise RuntimeError("Source or destination changed before saving")
        if not subsystem.save_loaded_asset(output, only_if_is_dirty=False):
            raise RuntimeError("Unreal failed to save the revised sequence")
        output_hash = file_digest(output_file)
        reloaded, error = ue.EditorLoadingAndSavingUtils.reload_packages(
            [output.get_package()], ue.ReloadPackagesInteractionMode.ASSUME_NEGATIVE)
        if not reloaded or str(error):
            raise RuntimeError(f"Unable to reload the saved output: {error}")
        after = Inspector(ue, schema).sequence(load_sequence(ue, output_path))
        assert_inventory(planned, after, "Reloaded output")
        assert_inventory(before, Inspector(ue, schema).sequence(source), "Protected source")
        if file_digest(source_file) != source_hash or file_digest(output_file) != output_hash:
            raise RuntimeError("Saved revision or protected source failed readback")
    return output_hash, after


def main():
    request_path = Path(os.environ["UE_TOOLKIT_SHOT_REQUEST"])
    receipt_path = Path(os.environ["UE_TOOLKIT_SHOT_RECEIPT"])
    if not (request_path.is_absolute() and receipt_path.is_absolute() and receipt_path.suffix.lower() == ".json"):
        raise ValueError("Absolute request and receipt paths with a JSON receipt are required")
    with reserve(receipt_path):
        request = {}
        try:
            request = read_request(request_path)
            result = run(request)
        except Exception as exc:
            result = {"status": "failed", "editor_pid": os.getpid(), "error": f"{type(exc).__name__}: {exc}"}
            if isinstance(request, dict):
                for field in ("operation", "sequence", "output_sequence", "project_file"):
                    if field in request:
                        result[field] = request[field]
                if request:
                    result["request_sha256"] = digest(request)
                if request.get("operation") in tuple(REVISION_READBACK):
                    result["output_verified"] = False
        write_new_json(receipt_path, result)
        if result["status"] == "failed":
            raise RuntimeError(result["error"])


if __name__ == "__main__":
    main()
