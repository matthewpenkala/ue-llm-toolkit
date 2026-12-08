"""Measure frame-aligned luma differences from a verified Unreal review handoff."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from fractions import Fraction
from operator import sub

from review_clip import display_rate, file_identity, media_tools, run_tool
from shot_review_handoff import link, load_record, local_path, require, require_identity
from shot_revision import SHA256, write_new_json


PICTURE_FIELDS = ("width", "height", "pix_fmt", "color_range", "color_space",
                  "color_transfer", "color_primaries")
FRAME_POSITION = ("source_frame", "output_index")
ROLES = ("baseline", "candidate")


def parse_regions(specs, width, height):
    regions = {}
    for spec in specs:
        parts = spec.split(",")
        if (len(parts) != 5 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", parts[0])
                or any(not re.fullmatch(r"[0-9]{1,9}", part) for part in parts[1:])):
            raise ValueError("Use --roi NAME,X,Y,WIDTH,HEIGHT with nonnegative integer pixel coordinates")
        name, *geometry = parts
        x, y, w, h = map(int, geometry)
        if name in regions:
            raise ValueError(f"Duplicate ROI name: {name}")
        if not (w > 0 and h > 0 and x + w <= width and y + h <= height):
            raise ValueError(f"ROI {name} must be a nonempty rectangle inside the coded picture")
        regions[name] = (x, y, w, h)
    return regions or {"full_frame": (0, 0, width, height)}


def verified_inputs(handoff_path, handoff, output_dir):
    require(handoff.get("schema") == "ue-llm-toolkit.shot-review-handoff.v1"
            and handoff.get("status") == "verified", "Expected a verified Unreal shot review handoff")
    shared = handoff["shared"]
    width, height = (shared[k] for k in ("width", "height"))
    require(type(width) is int and width > 0 and type(height) is int and height > 0,
            "Invalid handoff picture dimensions")
    start, end = (shared[k] for k in ("start_frame", "end_frame_exclusive"))
    require(type(start) is int and type(end) is int and -(2**31) <= start < end < 2**31,
            "Invalid handoff display frame range")
    rate, _ = display_rate(shared, None)
    inputs = {}
    for role in ROLES:
        view = handoff[role]
        receipt_path, receipt, receipt_id = load_record(local_path(view["clip_receipt"]["path"], handoff_path.parent))
        require_identity(view["clip_receipt"], receipt_id, f"{role} clip receipt")
        verification = receipt["verification"]
        require(receipt.get("schema") == "ue-llm-toolkit.review-clip.v1"
                and receipt.get("editable_source", {}).get("sequence") == view["sequence"]
                and verification["codec"] == "h264" and verification["full_decode"] is True
                and verification["all_picture_timestamps_verified"] is True
                and type(verification["decoded_frames"]) is int and verification["decoded_frames"] == end - start,
                f"Expected verified H.264 frame evidence for {role}")
        require(display_rate(receipt, None)[0] == rate
                and (receipt["start_frame"], receipt["end_frame_exclusive"]) == (start, end)
                and (verification["width"], verification["height"]) == (width, height),
                f"{role} clip receipt timing or dimensions disagree with handoff")
        frames = receipt["frames"]
        require(isinstance(frames, list) and len(frames) == end - start,
                f"Incomplete {role} clip receipt frame inventory")
        for index, frame in enumerate(frames):
            require(type(frame["source_frame"]) is int and frame["source_frame"] == start + index
                    and SHA256.fullmatch(frame["sha256"]) and type(frame["size_bytes"]) is int
                    and frame["size_bytes"] > 0, f"Invalid {role} clip receipt frame at index {index}")
        movie = local_path(view["clip"]["path"], handoff_path.parent).resolve(strict=True)
        local_path(movie)
        movie_from_receipt = local_path(receipt["output"]["path"], receipt_path.parent).resolve(strict=True)
        require(movie == movie_from_receipt, f"{role} MP4 disagrees with its clip receipt path")
        require_identity(receipt["output"], view["clip"], f"{role} MP4 declared identity")
        inputs[role] = (movie, view["clip"], verification, frames, link(receipt_path, receipt_id, output_dir))
    return rate, start, end, width, height, inputs


def check_video(ffprobe, movie, rate, count, width, height, verification):
    report = json.loads(run_tool(ffprobe, [
        "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-select_streams", "v",
        "-show_streams", "-show_frames",
        "-show_entries", "stream=index,codec_name,codec_type,time_base,start_pts,duration_ts,"
        + ",".join(PICTURE_FIELDS) + ":frame=media_type,pts,width,height,pix_fmt",
        "-of", "json", "-i", str(movie),
    ]))
    videos = [stream for stream in report["streams"] if stream["codec_type"] == "video"]
    require(len(videos) == 1, "Expected exactly one video stream per review MP4")
    video = videos[0]
    picture = {field: video.get(field) for field in PICTURE_FIELDS}
    pix_fmt = picture["pix_fmt"]
    require(video["codec_name"] == "h264" and pix_fmt in ("yuv420p", "yuv444p")
            and pix_fmt == verification.get("pixel_format", pix_fmt)
            and (video["width"], video["height"]) == (width, height),
            "Review MP4 codec or picture format disagrees with its receipt")
    time_base = Fraction(video["time_base"])
    frames = [frame for frame in report["frames"] if frame["media_type"] == "video"]
    require(time_base > 0 and video["start_pts"] == 0
            and int(video["duration_ts"]) * time_base == count / rate and len(frames) == count,
            "Review MP4 video presentation clock or count disagrees with the handoff")
    for index, frame in enumerate(frames):
        require(int(frame["pts"]) * time_base == index / rate
                and (frame["width"], frame["height"], frame["pix_fmt"]) == (width, height, pix_fmt),
                f"Unexpected timestamp or coded picture format at decoded index {index}")
    return picture


@contextmanager
def decoded_luma(ffmpeg, movie):
    args = [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
            "-f", "mov", "-noautorotate", "-i", str(movie), "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", "extractplanes=y", "-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads:v",
            "1", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
    ) as process:
        try:
            yield process.stdout
            if process.stdout.read(1):
                raise ValueError("Decoded luma contains additional frames")
            if process.wait():
                errors.seek(0)
                raise RuntimeError(f"FFmpeg luma decode failed: {errors.read(4096).decode(errors='replace').strip()}")
        finally:
            # One decode may still be writing when its counterpart fails.
            if process.poll() is None:
                process.kill()


def crop_plane(plane, width, height, rectangle):
    x, y, w, h = rectangle
    if (w, h) == (width, height):
        return plane
    return b"".join(plane[row * width + x:row * width + x + w] for row in range(y, y + h))


def absolute_change(previous, current):
    return None if previous is None else sum(map(abs, map(sub, previous, current)))


def measure_frames(baseline, candidate, *, start, count, width, height, regions, source_frames):
    previous = (None, None)
    frame_identities = []
    changes = {name: [] for name in regions}
    for i in range(count):
        planes = (baseline.read(width * height), candidate.read(width * height))
        require(all(len(plane) == width * height for plane in planes),
                f"Incomplete decoded luma at output index {i}")
        position = {"source_frame": start + i, "output_index": i}
        frame_identities.append({**position, **{
            role: {"decoded_luma_sha256": hashlib.sha256(plane).hexdigest(),
                   "encoded_from_png_sha256": source_frames[role][i]["sha256"]}
            for role, plane in zip(ROLES, planes)
        }})
        for name, rect in regions.items():
            base, cand = (crop_plane(plane, width, height, rect) for plane in planes)
            old_base, old_cand = (crop_plane(plane, width, height, rect) if plane is not None else None
                                  for plane in previous)
            changes[name].append({
                **position,
                "baseline_change": absolute_change(old_base, base),
                "candidate_change": absolute_change(old_cand, cand),
                "cross_take_difference": absolute_change(base, cand),
            })
        previous = planes
    return frame_identities, changes


def summarize(rectangle, rows):
    x, y, width, height = rectangle
    pixels = width * height

    def peak(metric):
        eligible = (row for row in rows if row[metric] is not None)
        row = max(eligible, key=lambda item: item[metric], default=None)
        if row is None:
            return None
        return {**{key: row[key] for key in FRAME_POSITION},
                "mean_absolute_luma_difference": row[metric] / pixels}

    return {"rectangle": {"x": x, "y": y, "width": width, "height": height},
            "pixels": pixels,
            "baseline_peak_change": peak("baseline_change"),
            "candidate_peak_change": peak("candidate_change"),
            "peak_cross_take_difference": peak("cross_take_difference"),
            "frames": rows}


def build_comparison(handoff, output, *, roi=(), ffmpeg=None, ffprobe="ffprobe"):
    handoff_path, record, handoff_id = load_record(handoff)
    destination = local_path(output)
    directory = destination.parent.resolve(strict=True)
    local_path(directory)
    destination = directory / destination.name
    require(destination.suffix.lower() == ".json", "Comparison output must be a new local JSON file")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a fresh comparison output: {destination}")
    rate, start, end, width, height, inputs = verified_inputs(handoff_path, record, directory)
    regions = parse_regions(roi, width, height)
    ffmpeg, ffprobe = media_tools(ffmpeg, ffprobe)
    versions = {name: run_tool(exe, ["-version"]).splitlines()[0]
                for name, exe in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe))}
    count = end - start
    pictures = {}
    sources = {}
    source_frames = {}
    with tempfile.TemporaryDirectory(prefix="compare-", dir=directory) as temporary:
        scratch = {}
        for role, (movie, expected_blob, verification, frames, receipt) in inputs.items():
            staged = scratch[role] = local_path(temporary) / (role + ".mp4")
            # Decode the same immutable private copies that are checked against both receipts.
            shutil.copyfile(movie, staged)
            actual = file_identity(staged)
            require_identity(expected_blob, actual, f"{role} review MP4")
            pictures[role] = check_video(ffprobe, staged, rate, count, width, height, verification)
            sources[role] = {"clip": link(movie, actual, directory), "clip_receipt": receipt}
            source_frames[role] = frames
        require(pictures["baseline"] == pictures["candidate"],
                "Baseline and candidate coded picture formats or color metadata differ")
        with decoded_luma(ffmpeg, scratch["baseline"]) as baseline, decoded_luma(
            ffmpeg, scratch["candidate"],
        ) as candidate:
            frame_ids, changes = measure_frames(baseline, candidate, start=start, count=count,
                                                width=width, height=height, regions=regions,
                                                source_frames=source_frames)
    result = {
        "schema": "ue-llm-toolkit.review-compare.v1",
        "handoff": link(handoff_path, handoff_id, directory),
        **sources,
        "start_frame": start,
        "end_frame_exclusive": end,
        "display_rate": {"numerator": rate.numerator, "denominator": rate.denominator},
        "picture": pictures["baseline"],
        "tools": versions,
        "method": {
            "pixels": "Decoded 8-bit H.264 Y plane in stored orientation. Origin is the top-left pixel.",
            "frame_fields": "ROI sums of absolute luma-code differences. Change compares to the previous output "
                            "frame of the same take and is null at index 0. Cross-take compares the same output index.",
            "peak": "Largest sum divided by the ROI pixel count, reported at the earliest tied output index.",
            "source_png_hashes": "Declared by the verified clip receipts. The measured bytes are the decoded luma planes.",
            "scope": "Picture comparison of lossy review proxies. Luma changes can reflect motion, lighting or encoding. "
                     "The metrics do not establish creative approval, color fidelity or sound synchronization.",
        },
        "measured_frames": frame_ids,
        "regions": {name: summarize(rect, changes[name]) for name, rect in regions.items()},
    }
    return write_new_json(destination, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", required=True, help="Verified shot-review handoff JSON")
    parser.add_argument("--output", required=True, help="New local JSON file")
    parser.add_argument("--roi", action="append", default=[], metavar="NAME,X,Y,WIDTH,HEIGHT",
                        help="Repeat for each region. Use the full frame when omitted.")
    parser.add_argument("--ffmpeg", help="FFmpeg executable (default: ffprobe's sibling, then PATH)")
    parser.add_argument("--ffprobe", default="ffprobe", help="FFprobe executable (default: PATH)")
    try:
        print(build_comparison(**vars(parser.parse_args())))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
