"""Encode a verified saved-shot PNG review as a local H.264 review MP4."""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from render_review import ASSET_PATH, verify_frames


def media_tools(ffmpeg=None, ffprobe="ffprobe"):
    def resolve(exe):
        found = shutil.which(str(exe))
        if found is None:
            raise FileNotFoundError(f"Local media executable unavailable: {exe}")
        return Path(found).absolute()

    probe_exe = resolve(ffprobe)
    # A separately packaged ffmpeg on PATH may lack libx264. Prefer the
    # companion executable of the resolved ffprobe unless explicitly supplied.
    if ffmpeg is None:
        sibling = probe_exe.with_name("ffmpeg" + probe_exe.suffix)
        ffmpeg = sibling if sibling.is_file() else "ffmpeg"
    return resolve(ffmpeg), probe_exe


def run_tool(exe, args, cwd=None):
    result = subprocess.run(
        [exe, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        raise RuntimeError(f"{Path(exe).name} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def probe(exe, filename, input_format, *, frames=False):
    args = ["-v", "error", "-protocol_whitelist", "file", "-f", input_format]
    if frames:
        args += ["-count_frames", "-show_frames", "-show_entries", "frame=media_type,pts,key_frame:stream"]
    else:
        args += ["-show_streams", "-show_format"]
    return json.loads(run_tool(exe, [*args, "-of", "json", "-i", str(filename)]))


def file_identity(path):
    with path.open("rb") as stream:
        return {"size_bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def source_location(path, output_dir):
    # Local siblings travel together; another Windows drive needs its absolute path.
    try:
        return Path(os.path.relpath(path, output_dir)).as_posix()
    except ValueError:
        return path.as_posix()


def display_rate(manifest, supplied):
    explicit = None
    if supplied is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,9}(?:/[1-9][0-9]{0,9})?", supplied):
            raise ValueError("--rate must be a positive integer or N/D")
        explicit = Fraction(supplied)
    native = manifest.get("display_rate")
    if native is None:
        if explicit is None:
            raise ValueError("This manifest lacks a native display rate. Supply its known --rate N/D")
        rate, source = explicit, "caller"
    else:
        if not isinstance(native, dict) or any(
            type(native.get(k)) is not int or not 0 < native[k] < 2**31
            for k in ("numerator", "denominator")
        ):
            raise ValueError("Invalid native display_rate")
        rate = Fraction(native["numerator"], native["denominator"])
        if explicit is not None and rate != explicit:
            raise ValueError("--rate conflicts with the native display_rate")
        source = "render_manifest"
    if max(rate.numerator, rate.denominator) >= 2**31:
        raise ValueError("Display rate exceeds FFmpeg's rational range")
    return rate, source


def render_frame_blobs(manifest):
    """Return optional native byte identities, preserving older geometry-only reviews."""
    if "frame_blobs" not in manifest:
        return None
    blobs = manifest["frame_blobs"]
    if not isinstance(blobs, list) or len(blobs) != len(manifest["frames"]) or any(
        not isinstance(blob, dict) or set(blob) != {"size_bytes", "sha256"}
        or type(blob["size_bytes"]) is not int or blob["size_bytes"] <= 0
        or not isinstance(blob["sha256"], str)
        or re.fullmatch(r"[0-9a-f]{64}", blob["sha256"]) is None for blob in blobs
    ):
        raise ValueError("Invalid native frame_blobs inventory")
    return blobs


def render_inputs(manifest_file, supplied_rate):
    raw = manifest_file.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or data.get("status") != "succeeded"):
        raise ValueError("Expected a successful toolkit review manifest (schema_version 1)")
    if "launcher_completion" in data and data["launcher_completion"] != "verified":
        raise ValueError("The dedicated Unreal launcher has not verified clean completion")
    if (not isinstance(data.get("project_file"), str) or not data["project_file"]
            or not isinstance(data.get("engine_version"), str) or not data["engine_version"]
            or type(data.get("editor_pid")) is not int or data["editor_pid"] <= 0
            or any(not isinstance(data.get(k), str) or not ASSET_PATH.fullmatch(data[k])
                   for k in ("map", "sequence", "preset"))):
        raise ValueError("Render manifest is missing its editor/project/asset identity")
    start, end = data.get("start_frame"), data.get("end_frame_exclusive")
    if type(start) is not int or type(end) is not int or not -(2**31) <= start < end < 2**31:
        raise ValueError("Invalid render display frame range")
    rate, rate_source = display_rate(data, supplied_rate)
    members = data.get("frames")
    if not isinstance(members, list) or any(
        not isinstance(m, dict) or not isinstance(m.get("path"), str)
        or type(m.get("width")) is not int or type(m.get("height")) is not int for m in members
    ):
        raise ValueError("Invalid render frame inventory")
    root = manifest_file.parent
    frames_dir = root / "frames"
    if frames_dir.resolve(strict=True) != frames_dir:
        raise ValueError("Expected the render's own frames directory")
    paths = [root / m["path"] for m in members]
    verified = verify_frames(paths, frames_dir, start, end)
    if verified != members:
        raise ValueError("Frame order, paths or dimensions disagree with the render manifest")
    if {p for p in frames_dir.iterdir() if p.suffix.lower() == ".png"} != set(paths):
        raise ValueError("Unlisted PNG in the render's frames directory")
    if len({(m["width"], m["height"]) for m in members}) != 1:
        raise ValueError("PNG dimensions change across the requested interval")
    render_frame_blobs(data)
    return data, rate, rate_source, {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def align_audio(ffprobe, wav, origin_frame, start, end, rate):
    streams = probe(ffprobe, wav, "wav")["streams"]
    if len(streams) != 1 or not streams[0].get("codec_name", "").startswith("pcm_"):
        raise ValueError("Reference audio must have one PCM WAV stream")
    stream = streams[0]
    sample_rate = int(stream["sample_rate"])
    samples = int(stream["duration_ts"]) * Fraction(stream["time_base"]) * sample_rate
    if samples.denominator != 1 or samples <= 0:
        raise ValueError("Reference WAV does not declare a positive integral sample count")
    # Sample zero of the WAV is at origin_frame on the sequence display clock.
    # Round each boundary to the nearest sample, ties to even.
    offset = round(Fraction((origin_frame - start) * sample_rate) / rate)
    length = round(Fraction((end - start) * sample_rate) / rate)
    lead, skip = max(offset, 0), max(-offset, 0)
    used = min(length - lead, int(samples) - skip)
    if used <= 0:
        raise ValueError("Reference audio does not overlap the rendered display frames")
    filters = [f"atrim=start_sample={skip}:end_sample={skip + used}", "asetpts=PTS-STARTPTS"]
    if lead:
        filters.append(f"adelay={lead}S:all=1")
    filters.append(f"apad=whole_len={length}")
    return ",".join(filters), {
        "origin_frame": origin_frame, "sample_rate": sample_rate, "channels": int(stream["channels"]),
        "source_sample_count": int(samples), "trim_start_samples": skip, "leading_silence_samples": lead,
        "used_source_samples": used, "trailing_silence_samples": length - lead - used,
        "output_samples": length, "rounding": "nearest sample, ties to even",
    }


def review_gop_frames(rate):
    """Bound seek preroll to half a second at normal review frame rates."""
    return max(1, rate // 2)


def verify_movie(ffprobe, ffmpeg, clip, rate, count, width, height, audio, *, max_gop_frames=None):
    info = probe(ffprobe, clip, "mov", frames=True)
    streams = info["streams"]
    expected = ["video", "audio"] if audio else ["video"]
    if [s["codec_type"] for s in streams] != expected:
        raise ValueError(f"Unexpected stream layout in {clip.name}")
    video = streams[0]
    if (video["codec_name"] != "h264" or (video["width"], video["height"]) != (width, height)
            or Fraction(video["avg_frame_rate"]) != rate or int(video["nb_read_frames"]) != count
            or int(video["duration_ts"]) * Fraction(video["time_base"]) != count / rate):
        raise ValueError("Encoded picture differs from the requested dimensions, rate, count or duration")
    time_base = Fraction(video["time_base"])
    frames = [f for f in info["frames"] if f["media_type"] == "video"]
    if len(frames) != count or any(int(frame["pts"]) * time_base != i / rate for i, frame in enumerate(frames)):
        raise ValueError("Decoded picture timestamps differ from the requested display frames")
    seek = None
    if max_gop_frames is not None:
        keyframes = [i for i, frame in enumerate(frames) if frame.get("key_frame") == 1]
        if not keyframes or keyframes[0] != 0:
            raise ValueError("Encoded picture must start on a keyframe")
        # Include the tail after the final keyframe in the observed bound.
        observed = max(b - a for a, b in pairwise([*keyframes, count]))
        if observed > max_gop_frames:
            raise ValueError(f"Encoded picture keyframe interval is {observed} frames, limit {max_gop_frames}")
        seek = {"keyframe_count": len(keyframes), "max_gop_frames": max_gop_frames,
                "observed_max_gop_frames": observed}
    if audio:
        sound = streams[1]
        if (sound["codec_name"] != "aac" or int(sound["sample_rate"]) != audio["sample_rate"]
                or int(sound["channels"]) != audio["channels"] or int(sound["start_pts"]) != 0
                or int(sound["duration_ts"]) * Fraction(sound["time_base"]) * audio["sample_rate"]
                != audio["output_samples"]):
            raise ValueError("Encoded audio clock, channel count, start or duration is incorrect")
    run_tool(ffmpeg, ["-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                      "-f", "mov", "-i", str(clip), "-map", "0", "-f", "null", "-"])
    result = {"codec": "h264", "pixel_format": video["pix_fmt"], "width": width, "height": height,
              "decoded_frames": count, "all_picture_timestamps_verified": True,
              "full_decode": True, "audio_codec": "aac" if audio else None}
    if seek is not None:
        result["seek"] = seek
    return result


def build_clip(manifest_file, output_dir, *, supplied_rate=None, audio_file=None,
               audio_origin_frame=None, ffmpeg=None, ffprobe="ffprobe"):
    if (audio_file is None) != (audio_origin_frame is None):
        raise ValueError("Supply --audio and --audio-origin-frame together")
    manifest_file = Path(manifest_file).resolve(strict=True)
    output_dir = Path(output_dir).resolve()
    if output_dir.is_relative_to(manifest_file.parent / "frames"):
        raise ValueError("Keep the clip output outside the source frames directory")
    data, rate, rate_source, manifest_identity = render_inputs(manifest_file, supplied_rate)
    if audio_file is not None:
        audio_file = Path(audio_file).resolve(strict=True)
    if output_dir.exists():
        raise FileExistsError(f"Choose a fresh clip directory: {output_dir}")
    ffmpeg, ffprobe = media_tools(ffmpeg, ffprobe)
    start, end = data["start_frame"], data["end_frame_exclusive"]
    width, height = data["frames"][0]["width"], data["frames"][0]["height"]
    versions = {name: run_tool(exe, ["-version"]).splitlines()[0]
                for name, exe in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe))}
    output_dir.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="encode-", dir=output_dir) as tmp:
        work = Path(tmp)
        # Stage and hash the actual encoded bytes. Numbering by ordinal handles
        # negative source frames and both native beauty filename conventions.
        frame_ids = []
        staged_dir = work / "inputs"
        staged_dir.mkdir()
        staged_paths = []
        native_blobs = render_frame_blobs(data)
        for i, member in enumerate(data["frames"]):
            staged = staged_dir / Path(member["path"]).name
            shutil.copyfile(manifest_file.parent / member["path"], staged)
            identity = file_identity(staged)
            if native_blobs is not None and identity != native_blobs[i]:
                raise ValueError("Staged PNG bytes differ from the native render manifest")
            frame_ids.append({"source_frame": start + i, "path": member["path"], **identity})
            staged_paths.append(staged)
        if verify_frames(staged_paths, staged_dir, start, end) != data["frames"]:
            raise ValueError("Staged PNG dimensions differ from the render manifest")
        for i, staged in enumerate(staged_paths):
            staged.rename(work / f"frame{i:08d}.png")
        # image2 treats the ordered files as one input. verify_frames has
        # checked the header dimensions of every member; FFmpeg decodes them all.
        picture = probe(ffprobe, work / "frame00000000.png", "png_pipe")["streams"][0]
        if (picture["codec_name"] != "png" or (picture["width"], picture["height"]) != (width, height)):
            raise ValueError("Staged PNG input differs from the render manifest")

        args = ["-nostdin", "-v", "error", "-xerror", "-n", "-protocol_whitelist", "file",
                "-f", "image2", "-c:v", "png", "-framerate", str(rate), "-start_number", "0",
                "-i", "frame%08d.png"]
        audio = None
        clock = rate.numerator
        if audio_file:
            wav = work / "reference.wav"
            shutil.copyfile(audio_file, wav)
            filters, audio = align_audio(ffprobe, wav, audio_origin_frame, start, end, rate)
            audio.update(path=source_location(audio_file, output_dir), **file_identity(wav))
            args += ["-protocol_whitelist", "file", "-f", "wav", "-i", str(wav),
                     "-map", "0:v:0", "-map", "1:a:0", "-af", filters, "-c:a", "aac", "-b:a", "192k"]
            clock = math.lcm(clock, audio["sample_rate"])
            if clock >= 2**31:
                raise ValueError("The selected picture and audio rates exceed the MP4 clock range")
        else:
            args += ["-map", "0:v:0", "-an"]
        pix_fmt = "yuv420p" if width % 2 == height % 2 == 0 else "yuv444p"
        max_gop_frames = review_gop_frames(rate)
        clip = work / "review.mp4"
        args += ["-c:v", "libx264", "-crf", "20", "-pix_fmt", pix_fmt, "-fps_mode", "passthrough",
                 "-flags:v", "+cgop", "-g", str(max_gop_frames),
                 "-video_track_timescale", str(rate.numerator), "-movie_timescale", str(clock),
                 "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", str(clip)]
        run_tool(ffmpeg, args, cwd=work)
        verification = verify_movie(ffprobe, ffmpeg, clip, rate, end - start, width, height, audio,
                                    max_gop_frames=max_gop_frames)
        receipt = {
            "schema": "ue-llm-toolkit.review-clip.v1",
            "render_manifest": {"path": source_location(manifest_file, output_dir), **manifest_identity},
            "editable_source": {key: data.get(key) for key in
                                ("project_file", "map", "sequence", "preset", "source_identity")},
            "render_engine_version": data["engine_version"], "render_editor_pid": data["editor_pid"],
            "start_frame": start, "end_frame_exclusive": end, "display_rate": {
                "numerator": rate.numerator, "denominator": rate.denominator, "source": rate_source},
            "frames_relative_to": "render_manifest_directory", "frames": frame_ids,
            "render_frame_binding": "sha256" if native_blobs is not None else "legacy_geometry",
            "reference_audio": audio, "output": {"path": clip.name, **file_identity(clip)},
            "tools": versions, "verification": verification,
            "review_scope": "Lossy H.264 picture review. Color, alpha, native reopen, playback, listening and creative approval require separate observations.",
        }
        receipt_file = work / "review-clip.json"
        receipt_file.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        clip.rename(output_dir / clip.name)
        return receipt_file.rename(output_dir / receipt_file.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, help="Successful toolkit review.json")
    parser.add_argument("--output-dir", type=Path, required=True, help="New local directory for MP4 and receipt")
    parser.add_argument("--rate", help="Known display rate (N/D) for manifests without a native rate")
    parser.add_argument("--audio", type=Path, help="Optional PCM WAV reference")
    parser.add_argument("--audio-origin-frame", type=int, help="Sequence display frame at WAV sample zero")
    parser.add_argument("--ffmpeg", help="FFmpeg executable (default: ffprobe's sibling, then PATH)")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    try:
        print(build_clip(args.manifest, args.output_dir, supplied_rate=args.rate, audio_file=args.audio,
                         audio_origin_frame=args.audio_origin_frame, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe))
    except (ValueError, OSError, RuntimeError, KeyError, ZeroDivisionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
