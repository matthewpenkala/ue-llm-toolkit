"""Link a saved native revision to its before/after render manifests and review clips."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

from render_review import ASSET_PATH, FRAME_NAME, ReviewRequest, review_source_identity
from review_clip import display_rate, file_identity, render_frame_blobs, source_location
from shot_revision import (REVISION_READBACK, SHA256, digest, plan_revision, revision_evidence,
                           validate_request, write_new_json)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def local_path(value, base=None):
    text = os.fspath(value)
    portable = text.replace("\\", "/")
    require(bool(text) and not portable.startswith("//") and
            (not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", portable)
             or re.match(r"^[a-zA-Z]:/", portable)), f"Expected a local file path: {text}")
    path = Path(text)
    return (base / path) if base else path


def load_record(value, filename=None):
    path = local_path(value)
    if filename and path.is_dir():
        path = path / filename
    path = path.resolve(strict=True)
    local_path(path)
    raw = path.read_bytes()
    record = json.loads(raw.decode("utf-8-sig"))
    require(isinstance(record, dict), f"Expected a JSON object in {path}")
    return path, record, {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def require_identity(record, actual, label):
    require(type(record.get("size_bytes")) is int and
            all(record.get(key) == actual[key] for key in ("size_bytes", "sha256")),
            f"{label} size or SHA-256 mismatch")


def link(path, identity, directory):
    return {"path": source_location(path, directory), **identity}


def revision_project(revision):
    require(revision.get("launcher_completion", "verified") == "verified",
            "The native revision launcher has not verified clean completion")
    operation = revision.get("operation")
    require(revision.get("status") == "succeeded" and operation in tuple(REVISION_READBACK)
            and revision.get("readback") == REVISION_READBACK[operation],
            "A successful native readback of the saved candidate is required")
    project = local_path(revision["project_file"])
    require(project.is_absolute(), "Expected an absolute native project path")
    for field in ("source_file_sha256", "output_file_sha256", "request_sha256", "snapshot_sha256"):
        require(SHA256.fullmatch(revision[field]), f"Invalid revision {field}")
    require(("changed" in revision) != ("changes" in revision), "Expected one form of native change evidence")
    request = {
        "operation": operation, "project_file": revision["project_file"], "sequence": revision["sequence"],
        "output_sequence": revision["output_sequence"], "expected_snapshot_sha256": revision["snapshot_sha256"],
    }
    bound_request = "changes" in revision or operation == "verify_existing"
    if bound_request:
        require(revision.get("launcher_completion") == "verified", "This edit requires a verified launcher receipt")
        request_project = local_path(revision["request_project_file"])
        require(request_project.is_absolute() and project.samefile(request_project),
                "The request must use the same native project")
        request["project_file"] = revision["request_project_file"]
    if "changes" in revision:
        request["edits"] = revision["changes"]
    else:
        change = dict(revision["changed"])
        request["new_tick"] = change.pop("new_tick")
        request["control"] = change
    if bound_request:
        require(digest(request) == revision["request_sha256"], "Revision request digest mismatch")
    validate_request(request)
    identity = {key: revision[key] for key in ("project_file", "sequence", "source_file_sha256", "snapshot")}
    require(digest(identity) == revision["snapshot_sha256"], "Revision source snapshot digest mismatch")
    planned = plan_revision(revision["snapshot"], request)
    require(planned == revision["after_snapshot"],
            "Revision readback differs from the declared key changes")
    require(all(revision[name] == value for name, value in revision_evidence(revision["snapshot"], planned, request).items()),
            "Key or tangent evidence differs from native snapshots")
    return project.resolve(strict=True)


def verify_packages(data, project):
    names = ("map", "sequence", "preset")
    require(all(isinstance(data[k], str) and ASSET_PATH.fullmatch(data[k]) and data[k].startswith("/Game/")
                for k in names), "All three primary packages must have canonical project asset paths")
    request = ReviewRequest(project, data["map"], data["sequence"], data["preset"],
                            data["start_frame"], data["end_frame_exclusive"], project.parent)
    current = review_source_identity(request, project.parent / "Content")
    for name in names:
        record = current["packages"][name]
        require(record["sha256"] and record == data["source_identity"]["packages"][name],
                f"Current {name} package identity or SHA-256 mismatch")
    require(current == data["source_identity"], "Render identity differs from the current project descriptor")
    return current


def clip_audio(receipt, base, directory, rate):
    audio = receipt["reference_audio"]
    if audio is None:
        return None
    path = local_path(audio["path"], base).resolve(strict=True)
    local_path(path)
    require_identity(audio, file_identity(path), "Reference audio")
    fields = ("origin_frame", "sample_rate", "channels", "source_sample_count", "trim_start_samples",
              "leading_silence_samples", "used_source_samples", "trailing_silence_samples", "output_samples")
    require(all(type(audio.get(key)) is int for key in fields)
            and min(audio[k] for k in ("sample_rate", "channels", "source_sample_count", "output_samples")) > 0
            and audio["rounding"] == "nearest sample, ties to even", "Invalid reference audio alignment")
    samples_per_frame = audio["sample_rate"] / rate
    offset = round((audio["origin_frame"] - receipt["start_frame"]) * samples_per_frame)
    length = round((receipt["end_frame_exclusive"] - receipt["start_frame"]) * samples_per_frame)
    lead, skip = max(0, offset), max(0, -offset)
    used = min(length - lead, audio["source_sample_count"] - skip)
    actual = (audio["leading_silence_samples"], audio["trim_start_samples"], audio["used_source_samples"],
              audio["trailing_silence_samples"], audio["output_samples"])
    require(used > 0 and actual == (lead, skip, used, length - lead - used, length),
            "Reference audio alignment disagrees with the requested range")
    return {**audio, "path": source_location(path, directory)}


def check_frame_inventory(data, clip):
    start, end = data["start_frame"], data["end_frame_exclusive"]
    require(type(start) is int and type(end) is int and -(2**31) <= start < end < 2**31,
            "Invalid display frame range")
    frames, encoded = data["frames"], clip["frames"]
    require(isinstance(frames, list) and isinstance(encoded, list) and
            len(frames) == len(encoded) == end - start, "Incomplete encoded frame inventory")
    native_blobs = render_frame_blobs(data)
    binding = "sha256" if native_blobs is not None else "legacy_geometry"
    require(clip.get("render_frame_binding", binding) == binding,
            "Clip frame binding disagrees with its render manifest")
    observed = clip["verification"]
    require(observed["full_decode"] is True and observed["all_picture_timestamps_verified"] is True
            and type(observed["decoded_frames"]) is int and observed["decoded_frames"] == end - start
            and observed["codec"] == "h264", "Missing frame-by-frame video verification")
    for ordinal, (frame, member) in enumerate(zip(frames, encoded)):
        if native_blobs is not None:
            require_identity(native_blobs[ordinal], member, "Native render frame")
        path = Path(frame["path"])
        match = FRAME_NAME.fullmatch(path.name)
        require(frame["path"] == "frames/" + path.name and match
                and tuple(map(int, match.groups())) == (start + ordinal, ordinal)
                and member["path"] == frame["path"] and type(member["source_frame"]) is int
                and member["source_frame"] == start + ordinal and SHA256.fullmatch(member["sha256"])
                and type(member["size_bytes"]) is int and member["size_bytes"] > 0
                and all(type(frame[k]) is int and frame[k] > 0 and frame[k] == observed[k]
                        for k in ("width", "height")), "Clip frame inventory differs from the render")
    return {"width": observed["width"], "height": observed["height"]}


def verify_view(render_value, clip_value, revision, project, sequence, sequence_sha, directory):
    render_path, data, render_id = load_record(render_value, "review.json")
    clip_path, clip, clip_id = load_record(clip_value, "review-clip.json")
    require(type(data.get("schema_version")) is int and data["schema_version"] == 1
            and data.get("status") == "succeeded" and data.get("launcher_completion") == "verified"
            and clip.get("schema") == "ue-llm-toolkit.review-clip.v1",
            "Expected successful toolkit render and review-clip receipts")
    require(local_path(data["project_file"]).resolve(strict=True) == project and data["sequence"] == sequence,
            "Render project or sequence does not match the native revision")
    identity = verify_packages(data, project)
    package = identity["packages"]["sequence"]
    require(package["sha256"] == sequence_sha, "Rendered sequence SHA-256 differs from the native revision")
    manifest_ref = clip["render_manifest"]
    require(local_path(manifest_ref["path"], clip_path.parent).resolve(strict=True) == render_path,
            "Clip points to a different render manifest")
    require_identity(manifest_ref, render_id, "Render manifest")
    require(all(clip["editable_source"][k] == data[k] for k in
                ("project_file", "sequence", "map", "preset", "source_identity")),
            "Clip editable source differs from the render manifest")
    require(isinstance(data["engine_version"], str) and data["engine_version"]
            and clip["render_engine_version"] == data["engine_version"] == revision["engine_version"]
            and type(data["editor_pid"]) is int and data["editor_pid"] > 0
            and clip["render_editor_pid"] == data["editor_pid"], "Render engine or process mismatch")
    rate, _ = display_rate(data, None)
    rate_record = {"numerator": rate.numerator, "denominator": rate.denominator}
    require(clip["display_rate"] == {**rate_record, "source": "render_manifest"}
            and display_rate(revision["snapshot"], None)[0] == rate
            and all(type(clip[k]) is int and clip[k] == data[k] for k in ("start_frame", "end_frame_exclusive")),
            "Native, render or clip timing mismatch")
    dimensions = check_frame_inventory(data, clip)
    audio = clip_audio(clip, clip_path.parent, directory, rate)
    require(clip["verification"]["audio_codec"] == ("aac" if audio else None),
            "Clip's verified sound stream disagrees with reference audio")
    require(clip["output"]["path"] == "review.mp4", "Expected review.mp4 alongside the clip receipt")
    movie = clip_path.parent / "review.mp4"
    require(movie.resolve(strict=True).parent == clip_path.parent, "Clip must be in the receipt directory")
    movie_id = file_identity(movie)
    require_identity(clip["output"], movie_id, "Review clip")
    shared = {
        "project_file": str(project), "project_sha256": identity["project_sha256"],
        "map": identity["packages"]["map"], "preset": identity["packages"]["preset"],
        "engine_version": data["engine_version"], "display_rate": rate_record, **dimensions,
        "start_frame": data["start_frame"], "end_frame_exclusive": data["end_frame_exclusive"],
        "reference_audio": {k: v for k, v in audio.items() if k != "path"} if audio else None,
    }
    view = {
        "sequence": sequence, "primary_package": package, "render_manifest": link(render_path, render_id, directory),
        "clip_receipt": link(clip_path, clip_id, directory), "clip": link(movie, movie_id, directory),
        "reference_audio_path": audio["path"] if audio else None,
        "render_frame_binding": "sha256" if "frame_blobs" in data else "legacy_geometry",
    }
    return view, shared


def build_handoff(revision, baseline_render, candidate_render, baseline_clip, candidate_clip, note, output):
    require(isinstance(note, str) and note.strip(), "A nonempty change note is required")
    destination = local_path(output)
    directory = destination.parent.resolve(strict=True)
    local_path(directory)
    destination = directory / destination.name
    require(destination.suffix.lower() == ".json", "Handoff output must be a new JSON file")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a fresh output file: {destination}")
    revision_path, native, revision_id = load_record(revision)
    project = revision_project(native)
    baseline, shared = verify_view(baseline_render, baseline_clip, native, project, native["sequence"],
                                   native["source_file_sha256"], directory)
    candidate, other = verify_view(candidate_render, candidate_clip, native, project, native["output_sequence"],
                                   native["output_file_sha256"], directory)
    mismatches = [key for key in shared if shared[key] != other[key]]
    require(not mismatches, f"Before/after evidence differs in {', '.join(mismatches)}")
    record = {
        "schema": "ue-llm-toolkit.shot-review-handoff.v1", "status": "verified", "note": note.strip(),
        "revision": link(revision_path, revision_id, directory), "baseline": baseline, "candidate": candidate,
        "shared": shared, "readback": native["readback"],
        "revision_operation": native["operation"],
        "derived_linear_tangents": native["derived_linear_tangents"],
        "revision_launcher_binding": "verified" if "launcher_completion" in native else "legacy_receipt",
        "creative_review": {"status": "unreviewed"},
        "native_frame_byte_binding": {
            "baseline": baseline["render_frame_binding"] == "sha256",
            "candidate": candidate["render_frame_binding"] == "sha256",
        },
        "verification_scope": "Saved primary packages, native snapshot differences, manifest, clip and reference WAV bytes. "
                              "PNG identities are taken from the encoding receipts. Transitive assets and perceptual review are outside this check.",
    }
    change_field = "changes" if "changes" in native else "changed"
    record[change_field] = native[change_field]
    return write_new_json(destination, record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("revision", "baseline-render", "candidate-render", "baseline-clip", "candidate-clip", "note", "output"):
        parser.add_argument("--" + name, required=True)
    try:
        print(build_handoff(**vars(parser.parse_args())))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
