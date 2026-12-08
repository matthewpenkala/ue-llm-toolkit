"""Export a verified shot review as an editable OpenTimelineIO comparison."""

import argparse
import os
from pathlib import Path
from urllib.parse import quote

from render_review import ASSET_PATH, file_identity
from review_clip import display_rate
from shot_review_handoff import load_record, local_path, require, require_identity
from shot_revision import MAX_EDITS, REVISION_READBACK, integer, selected, validate_control, write_new_json


HANDOFF_SCHEMA = "ue-llm-toolkit.shot-review-handoff.v1"
CLIP_SCHEMA = "ue-llm-toolkit.review-clip.v1"
NAMESPACE = "ue_llm_toolkit"
TAKES = ("baseline", "candidate")


def linked_record(reference, directory, label):
    path, record, identity = load_record(local_path(reference["path"], directory))
    require_identity(reference, identity, label)
    return path, record


def review_take(handoff, role, directory, rate):
    view, shared = handoff[role], handoff["shared"]
    sequence = view["sequence"]
    require(isinstance(sequence, str) and ASSET_PATH.fullmatch(sequence), f"Invalid {role} sequence")
    clip_ref = view["clip"]
    clip = local_path(clip_ref["path"], directory).resolve(strict=True)
    local_path(clip)
    require(clip.is_file() and clip.suffix.lower() == ".mp4", f"Expected local {role} MP4")
    clip_identity = file_identity(clip)
    require_identity(clip_ref, clip_identity, f"{role} review media")
    receipt_path, receipt = linked_record(view["clip_receipt"], directory, f"{role} clip receipt")
    require(receipt["schema"] == CLIP_SCHEMA and receipt["editable_source"]["sequence"] == sequence,
            f"{role} receipt differs from the handoff sequence")
    receipt_media = local_path(receipt["output"]["path"], receipt_path.parent).resolve(strict=True)
    require(receipt_media == clip, f"{role} clip receipt references different media")
    require_identity(receipt["output"], clip_identity, f"{role} receipt media")
    require(display_rate(receipt, None)[0] == rate
            and all(type(receipt.get(key)) is int and receipt[key] == shared[key]
                    for key in ("start_frame", "end_frame_exclusive")),
            f"{role} receipt timing differs from the handoff")
    verification = receipt["verification"]
    expected_frames = shared["end_frame_exclusive"] - shared["start_frame"]
    require(verification["full_decode"] is True and verification["all_picture_timestamps_verified"] is True
            and verification["codec"] == "h264"
            and type(verification["decoded_frames"]) is int and verification["decoded_frames"] == expected_frames
            and all(type(shared[key]) is int and shared[key] > 0 and shared[key] == verification[key]
                    for key in ("width", "height")), f"Missing or divergent {role} picture verification")
    audio = receipt["reference_audio"]
    has_audio = shared["reference_audio"] is not None
    require((audio is not None) == has_audio and verification["audio_codec"] == ("aac" if has_audio else None)
            and (not has_audio or {key: value for key, value in audio.items() if key != "path"}
                 == shared["reference_audio"]), f"{role} reference audio differs from the handoff")
    return clip, {"take": role, "sequence": sequence, "review_media": clip_identity,
                  "clip_receipt_sha256": view["clip_receipt"]["sha256"]}


def rational_time(frame, rate):
    # OTIO stores a double, so keep the original numerator and denominator in metadata.
    return {"OTIO_SCHEMA": "RationalTime.1", "value": float(frame), "rate": float(rate)}


def time_range(start, duration, rate):
    return {"OTIO_SCHEMA": "TimeRange.1", "start_time": rational_time(start, rate),
            "duration": rational_time(duration, rate)}


def media_url(path, directory, relative):
    if not relative:
        return path.as_uri()
    try:
        uri_path = Path(os.path.relpath(path, directory)).as_posix()
    except ValueError as error:
        raise ValueError("Relative media needs the timeline and clips on the same volume") from error
    return quote(uri_path, safe="/")


def marker_cues(snapshot, changes):
    binding_names = {binding["binding_id"].casefold(): binding.get("name") for binding in snapshot["bindings"]}
    cues = {}
    for change in changes:
        validate_control(change)
        integer(change["new_tick"], "new_tick")
        track, section, channel, key = selected(snapshot, change)
        require(key["tick"] == change["expected_tick"] and key["value"] == change["expected_value"],
                "Cue selector differs from the native source key")
        channel_name = channel.get("name")
        field = track.get("property_path") or track["name"]
        parts = [binding_names[change["binding_id"].casefold()], field]
        if len(section["channels"]) > 1:
            parts.append(channel_name)
        provenance = {**change, "property_path": field, "channel_name": channel_name,
                      "label": " | ".join(part for part in parts if part)}
        for take, field_name in (("baseline", "expected_tick"), ("candidate", "new_tick")):
            cues.setdefault(take, {}).setdefault(change[field_name], []).append(provenance)
    return cues


def edit_markers(cues, tick_rate, start, end, rate, role):
    markers = []
    for tick, controls in sorted(cues.items()):
        frame = tick * rate / tick_rate
        if start <= frame < end:
            name = controls[0]["label"]
            if len(controls) > 1:
                name = f"{name} + {len(controls) - 1} more"
            markers.append({"OTIO_SCHEMA": "Marker.2", "name": name,
                            "marked_range": time_range(frame - start, 0, rate),
                            "color": "CYAN" if role == "baseline" else "ORANGE",
                            "metadata": {NAMESPACE: {"native_tick": tick, "controls": controls}}})
    return markers


def track(name, kind, enabled, media, source_range, provenance, markers=()):
    reference = {"OTIO_SCHEMA": "ExternalReference.1", "name": name, "metadata": {},
                 "target_url": media, "available_range": source_range, "available_image_bounds": None}
    item = {"OTIO_SCHEMA": "Clip.2", "name": name, "metadata": {NAMESPACE: provenance},
            "source_range": source_range, "effects": [], "markers": list(markers), "enabled": True,
            "color": None, "media_references": {"DEFAULT_MEDIA": reference},
            "active_media_reference_key": "DEFAULT_MEDIA"}
    return {"OTIO_SCHEMA": "Track.1", "name": name, "kind": kind, "enabled": enabled,
            "source_range": None, "metadata": {}, "effects": [], "markers": [], "color": None,
            "children": [item]}


def build_otio(handoff, output, *, active="candidate", relative_media=False):
    require(active in TAKES, "Active take must be baseline or candidate")
    destination = local_path(output)
    directory = destination.parent.resolve(strict=True)
    local_path(directory)
    destination = directory / destination.name
    require(destination.suffix.lower() == ".otio", "Timeline output must have an .otio extension")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a fresh output file: {destination}")

    path, record, identity = load_record(handoff)
    require(record.get("schema") == HANDOFF_SCHEMA and record.get("status") == "verified",
            "Expected a verified toolkit shot-review handoff")
    shared = record["shared"]
    rate, _ = display_rate(shared, None)
    start, end = shared["start_frame"], shared["end_frame_exclusive"]
    require(type(start) is int and type(end) is int and -(2**31) <= start < end < 2**31,
            "Invalid handoff display frame range")
    _, revision = linked_record(record["revision"], path.parent, "Native revision receipt")
    operation, readback = revision["operation"], revision["readback"]
    batch = "changes" in revision
    legacy_single_edit = operation == "revise" and not batch
    change_field, alternate = ("changes", "changed") if batch else ("changed", "changes")
    changes = revision[change_field] if batch else [revision[change_field]]
    require(alternate not in revision and alternate not in record
            and isinstance(changes, list) and 1 <= len(changes) <= MAX_EDITS
            and revision[change_field] == record[change_field]
            and operation in tuple(REVISION_READBACK) and readback == REVISION_READBACK[operation]
            and record.get("revision_operation", "revise") == operation
            and record.get("readback", REVISION_READBACK["revise"]) == readback
            and revision["status"] == "succeeded"
            and revision.get("launcher_completion", "verified" if legacy_single_edit else None) == "verified"
            and revision["sequence"] == record["baseline"]["sequence"]
            and revision["output_sequence"] == record["candidate"]["sequence"],
            "Native revision receipt differs from the verified handoff")
    snapshot = revision["snapshot"]
    tick_rate, _ = display_rate({"display_rate": snapshot["tick_resolution"]}, None)
    require(display_rate(snapshot, None)[0] == rate, "Native revision clocks differ from the handoff")
    cues = marker_cues(snapshot, changes)

    values = {take: review_take(record, take, path.parent, rate) for take in TAKES}
    urls = {take: media_url(values[take][0], directory, relative_media) for take in TAKES}
    # Review encodes start at PTS zero. The sequence clock belongs to the timeline.
    media_range = time_range(0, end - start, rate)
    tracks = []
    inactive = TAKES[0] if active == TAKES[1] else TAKES[1]
    # Keep the selected full-frame clip on top for readers that flatten a track stack.
    for take in (inactive, active):
        provenance = values[take][1]
        name = f"{take.title()} | {provenance['sequence'].rsplit('.', 1)[-1]}"
        tracks.append(track(name, "Video", take == active, urls[take], media_range, provenance,
                            edit_markers(cues[take], tick_rate, start, end, rate, take)))
    if shared["reference_audio"] is not None:
        # Some adapters serialize picture before sound and require the first
        # reference to shared media to carry its complete file information.
        tracks.append(track("Shared reference audio", "Audio", True, urls[active], media_range,
                            {**values[active][1], "source": "aligned_review_mp4_audio"}))

    metadata = {"schema": "ue-llm-toolkit.review-otio.v1", "handoff": identity,
                "revision_sha256": record["revision"]["sha256"], "active_take": active, "note": record["note"],
                "revision_operation": operation, "readback": readback,
                "native_start_frame": start, "native_end_frame_exclusive": end,
                "display_rate": {"numerator": rate.numerator, "denominator": rate.denominator},
                "tick_resolution": {"numerator": tick_rate.numerator, "denominator": tick_rate.denominator},
                "width": shared["width"], "height": shared["height"],
                "creative_review": record["creative_review"], "reference_audio": shared["reference_audio"]}
    timeline = {"OTIO_SCHEMA": "Timeline.1", "name": destination.stem, "metadata": {NAMESPACE: metadata},
                "global_start_time": rational_time(start, rate),
                "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "metadata": {},
                           "source_range": None, "effects": [], "markers": [], "enabled": True,
                           "color": None, "children": tracks}}
    return write_new_json(destination, timeline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", required=True, help="Verified toolkit shot-review handoff.json")
    parser.add_argument("--output", required=True, help="New local .otio file")
    parser.add_argument("--active", choices=TAKES, default="candidate", help="Initially visible picture take")
    parser.add_argument("--relative-media", action="store_true", help="Reference media relative to the .otio file")
    try:
        print(build_otio(**vars(parser.parse_args())))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ZeroDivisionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
