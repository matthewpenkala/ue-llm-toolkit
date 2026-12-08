"""Measure a rendered treatment take against the brief's beats and protected qualities.

Reads the verified native PNG frames of one isolated render (not the lossy review clip) and
reports, per frame and around each named beat:

  motion    exposure-compensated frame-difference energy (log luma minus the frame median)
  lock      how closely each frame matches the take's final frame inside the title region
  readable  similarity of Windows OCR text to the brief's title text (when OCR is available)
  luma      mean luma

Events: `first_readable` (the first frame of two consecutive OCR matches: the read is given
away), `readable` (the frame from which the read holds to the end, ignoring single-frame OCR
dropouts), `lock` (from which lock >= 0.95 holds) and, per beat, `hit` (the strongest visual
change within 0.75 s). Protected checks from the brief are evaluated as pass / fail /
unmeasured. Nothing here judges the work: OCR readability is a proxy for "the word reads".

NumPy and Pillow are used when importable; otherwise frames are decoded through FFmpeg at
the analysis size and measured in plain Python (slower, same method).
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from review_clip import file_identity, media_tools, render_frame_blobs, render_inputs  # noqa: E402
from shot_revision import write_new_json  # noqa: E402

SCHEMA = "ue-llm-toolkit.treatment-metrics.v1"
ANALYSIS_SIZE = (320, 180)
MATCH = 0.9
LOCK = 0.95
DESCRIPTOR_POINTS = 24


# --------------------------------------------------------------------------- decoding


def load_frames_numpy(paths):
    import numpy as np
    from PIL import Image
    planes = []
    for path in paths:
        with Image.open(path) as image:
            planes.append(np.asarray(image.convert("L").resize(ANALYSIS_SIZE, Image.BILINEAR), dtype=np.float32))
    return np.stack(planes)


def load_frames_ffmpeg(paths, ffmpeg):
    width, height = ANALYSIS_SIZE
    with tempfile.TemporaryDirectory(prefix="metrics-") as work:
        for i, path in enumerate(paths):
            shutil.copyfile(path, Path(work) / f"f{i:06d}.png")
        raw = subprocess.run([str(ffmpeg), "-nostdin", "-v", "error", "-f", "image2", "-start_number", "0",
                              "-i", str(Path(work) / "f%06d.png"), "-vf", f"scale={width}:{height}:flags=bilinear,format=gray",
                              "-f", "rawvideo", "pipe:1"], capture_output=True, check=True).stdout
    size = width * height
    if len(raw) != size * len(paths):
        raise ValueError("FFmpeg decoded an unexpected number of analysis frames")
    return [list(raw[i * size:(i + 1) * size]) for i in range(len(paths))]


class Planes:
    """Frame planes with the few operations the metrics need, on NumPy or plain Python."""

    def __init__(self, paths, ffmpeg):
        try:
            import numpy as np  # noqa: F401
            from PIL import Image  # noqa: F401
            self.np = np
            self.frames = load_frames_numpy(paths)
            self.backend = "numpy+pillow"
        except ImportError:
            self.np = None
            self.frames = load_frames_ffmpeg(paths, ffmpeg)
            self.backend = "ffmpeg+python"

    def __len__(self):
        return len(self.frames)

    def luma(self):
        if self.np is not None:
            return [float(v) for v in self.frames.mean(axis=(1, 2)) / 255.0]
        return [sum(f) / len(f) / 255.0 for f in self.frames]

    def motion(self):
        """Mean absolute change of log luma (minus the frame median) from the previous frame."""
        if self.np is not None:
            np = self.np
            logs = np.log(self.frames + 16.0)
            logs -= np.median(logs, axis=(1, 2), keepdims=True)
            diff = np.abs(np.diff(logs, axis=0)).mean(axis=(1, 2))
            return [None] + [float(v) for v in diff]
        logs = []
        for frame in self.frames:
            values = [math.log(v + 16.0) for v in frame]
            median = sorted(values)[len(values) // 2]
            logs.append([v - median for v in values])
        return [None] + [sum(abs(a - b) for a, b in zip(prev, cur)) / len(cur) for prev, cur in zip(logs, logs[1:])]

    def lock(self, box):
        """Normalised cross-correlation of each frame's region with the final frame's region (clipped at 0)."""
        x0, y0, x1, y1 = box
        if self.np is not None:
            np = self.np
            region = self.frames[:, y0:y1, x0:x1].reshape(len(self.frames), -1)
            region = region - region.mean(axis=1, keepdims=True)
            final = region[-1]
            norms = np.linalg.norm(region, axis=1) * np.linalg.norm(final)
            ncc = (region @ final) / np.where(norms > 0, norms, 1.0)
            return [float(max(0.0, v)) for v in ncc]
        width = ANALYSIS_SIZE[0]

        def crop(frame):
            values = [frame[y * width + x] for y in range(y0, y1) for x in range(x0, x1)]
            mean = sum(values) / len(values)
            return [v - mean for v in values]

        final = crop(self.frames[-1])
        final_norm = math.sqrt(sum(v * v for v in final)) or 1.0
        out = []
        for frame in self.frames:
            values = crop(frame)
            norm = math.sqrt(sum(v * v for v in values)) or 1.0
            out.append(max(0.0, sum(a * b for a, b in zip(values, final)) / (norm * final_norm)))
        return out


# --------------------------------------------------------------------------- OCR


def ocr_frames(paths, timeout_per_frame=1.0):
    """Run Windows OCR over the frames in one PowerShell 5.1 session. Returns (records|None, info)."""
    powershell = shutil.which("powershell.exe") if os.name == "nt" else None
    script = HERE / "ocr_windows.ps1"
    if not powershell or not script.is_file():
        return None, {"available": False, "engine": None, "reason": "Windows PowerShell 5.1 OCR is not available"}
    with tempfile.TemporaryDirectory(prefix="ocr-") as work:
        listing = Path(work) / "frames.txt"
        output = Path(work) / "ocr.jsonl"
        listing.write_text("\n".join(str(Path(p).resolve()) for p in paths), encoding="utf-8")
        try:
            result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                     "-File", str(script), "-ListFile", str(listing), "-OutFile", str(output)],
                                    capture_output=True, text=True, timeout=30 + timeout_per_frame * len(paths))
        except subprocess.TimeoutExpired:
            return None, {"available": False, "engine": "Windows.Media.Ocr", "reason": "OCR timed out"}
        if result.returncode or not output.is_file():
            return None, {"available": False, "engine": "Windows.Media.Ocr",
                          "reason": (result.stderr or result.stdout).strip()[-400:] or f"exit {result.returncode}"}
        records = {}
        for line in output.read_text(encoding="utf-8-sig").splitlines():
            if line.strip():
                row = json.loads(line)
                records[str(Path(row["path"]).resolve()).lower()] = row
    found = [records.get(str(Path(p).resolve()).lower()) for p in paths]
    engine = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    covered = sum(row is not None for row in found)
    info = {"available": covered == len(paths), "engine": f"Windows.Media.Ocr ({engine})",
            "frames_recognised": covered}
    if not info["available"]:
        return None, {**info, "reason": f"OCR returned {covered} of {len(paths)} frame records"}
    return found, info


def normalise(text):
    return "".join(ch for ch in (text or "").upper() if ch.isalnum())


def similarity(a, b):
    a, b = normalise(a), normalise(b)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return 1.0 - previous[-1] / max(len(a), len(b))


def title_box(record, size, title):
    """Analysis-space box around the OCR words that spell the title in the final frame."""
    if not record or not record.get("words"):
        return None
    words = [w for w in record["words"] if normalise(w["text"]) and normalise(w["text"]) in normalise(title)]
    if not words:
        return None
    scale_x, scale_y = ANALYSIS_SIZE[0] / size[0], ANALYSIS_SIZE[1] / size[1]
    x0 = min(w["x"] for w in words) * scale_x
    y0 = min(w["y"] for w in words) * scale_y
    x1 = max(w["x"] + w["w"] for w in words) * scale_x
    y1 = max(w["y"] + w["h"] for w in words) * scale_y
    pad_x, pad_y = (x1 - x0) * 0.08, (y1 - y0) * 0.25
    return (max(0, int(x0 - pad_x)), max(0, int(y0 - pad_y)),
            min(ANALYSIS_SIZE[0], int(math.ceil(x1 + pad_x))), min(ANALYSIS_SIZE[1], int(math.ceil(y1 + pad_y))))


# --------------------------------------------------------------------------- events


def first_run(flags, length=2):
    """Index of the first run of `length` consecutive True values."""
    run = 0
    for i, flag in enumerate(flags):
        run = run + 1 if flag else 0
        if run >= length:
            return i - length + 1
    return None


def held_from(flags, dropout=1, solid=2):
    """First index from which flags stay True to the end, tolerating isolated dropouts.

    The held stretch must begin with `solid` consecutive True values, so a read that only
    flickers on alternate frames is never reported as held (and the held frame can never
    precede the first solid read).
    """
    if not flags or not flags[-1]:
        return None
    start = len(flags) - 1
    gap = 0
    for i in range(len(flags) - 1, -1, -1):
        if flags[i]:
            start, gap = i, 0
        else:
            gap += 1
            if gap > dropout:
                break
    for i in range(start, len(flags) - solid + 1):
        if all(flags[i:i + solid]):
            return i
    return None


def resample(values, points=DESCRIPTOR_POINTS):
    clean = [0.0 if v is None else float(v) for v in values]
    if not clean:
        return [0.0] * points
    out = []
    for k in range(points):
        lo = int(k * len(clean) / points)
        hi = max(lo + 1, int((k + 1) * len(clean) / points))
        out.append(sum(clean[lo:hi]) / (hi - lo))
    return out


def evaluate(check, events, start, end_exclusive, beats):
    kind = check["kind"]
    tolerance = check.get("tolerance_frames", 0)
    row = {"id": check["id"], "kind": kind}
    if "why" in check:
        row["why"] = check["why"]
    if kind == "note":
        return {**row, "status": "unmeasured", "expected": check["text"], "observed": None}
    if kind == "peak_motion_near":
        # The strongest change of the whole take, not just the largest one near the beat.
        peak = events.get("peak")
        beat = beats[check["beat"]]
        expected = f"strongest change of the take within {tolerance} frames of {check['beat']} ({beat})"
        if peak is None:
            return {**row, "status": "unmeasured", "expected": expected, "observed": None}
        return {**row, "status": "pass" if abs(peak - beat) <= tolerance else "fail", "expected": expected,
                "observed": f"frame {peak} ({peak - beat:+d})"}
    if not events["ocr"]:
        return {**row, "status": "unmeasured", "expected": kind, "observed": "OCR unavailable"}
    if kind == "not_legible_before":
        beat = beats[check["beat"]]
        first = events["first_readable"]
        expected = f"first read at or after frame {beat - tolerance}"
        ok = first is None or first >= beat - tolerance
        return {**row, "status": "pass" if ok else "fail", "expected": expected,
                "observed": "never read" if first is None else f"frame {first} ({first - beat:+d})"}
    if kind == "legible_by":
        beat = beats[check["beat"]]
        held = events["readable"]
        expected = f"read held from frame {beat + tolerance} or earlier"
        ok = held is not None and held <= beat + tolerance
        return {**row, "status": "pass" if ok else "fail", "expected": expected,
                "observed": "never held" if held is None else f"frame {held} ({held - beat:+d})"}
    if kind == "legible_hold":
        held = events["readable"]
        frames = 0 if held is None else end_exclusive - held
        return {**row, "status": "pass" if frames >= check["min_frames"] else "fail",
                "expected": f"at least {check['min_frames']} frames of held read", "observed": f"{frames} frames"}
    return {**row, "status": "unmeasured", "expected": kind, "observed": None}


# --------------------------------------------------------------------------- measure


def measure_take(render_dir, brief, take, *, ocr=True, ffmpeg=None):
    manifest = Path(render_dir) / "review.json"
    data, rate, _, manifest_identity = render_inputs(manifest.resolve(strict=True), None)
    start, end = data["start_frame"], data["end_frame_exclusive"]
    paths = [manifest.parent / frame["path"] for frame in data["frames"]]
    blobs = render_frame_blobs(data)
    if blobs is None:
        raise ValueError("The render manifest records no frame hashes; re-render with the current launcher")
    for path, blob in zip(paths, blobs):
        if file_identity(path) != blob:
            raise ValueError(f"Frame bytes differ from the render manifest: {path.name}")
    size = (data["frames"][0]["width"], data["frames"][0]["height"])
    ffmpeg_path = media_tools(ffmpeg, "ffprobe")[0] if ffmpeg is None else Path(ffmpeg)
    planes = Planes(paths, ffmpeg_path)
    motion, luma = planes.motion(), planes.luma()
    title = brief.get("title_text")
    records, ocr_info = (None, {"available": False, "engine": None, "reason": "disabled"})
    if ocr and title:
        records, ocr_info = ocr_frames(paths)
    readable = None
    texts = None
    box = None
    if records is not None:
        texts = [(r or {}).get("text") for r in records]
        readable = [None if r is None else round(similarity(r.get("text"), title), 4) for r in records]
        box = title_box(records[-1], size, title)
    lock = planes.lock(box or (0, 0) + ANALYSIS_SIZE)
    frame_range = brief["frame_range"]
    beats = {"start": frame_range["start_frame"], "end": frame_range["end_frame_exclusive"] - 1, **brief["beats"]}
    window = math.ceil(0.75 * rate)
    hits = {}
    for name, frame in beats.items():
        lo, hi = max(start + 1, frame - window), min(end, frame + window + 1)
        candidates = [(motion[f - start], f) for f in range(lo, hi) if (motion[f - start] or 0) > 0]
        if candidates and name not in ("start", "end"):
            hits[name] = max(candidates)[1]
    flags = [bool(v is not None and v >= MATCH) for v in readable] if readable is not None else None
    peak_candidates = [(v, start + i) for i, v in enumerate(motion) if (v or 0) > 0]
    peak = max(peak_candidates)[1] if peak_candidates else None
    first_read = first_run(flags) if flags is not None else None
    held_read = held_from(flags) if flags is not None else None
    held_lock = held_from([v >= LOCK for v in lock], dropout=0)
    events = {"first_readable": None if first_read is None else start + first_read,
              "readable": None if held_read is None else start + held_read,
              "lock": None if held_lock is None else start + held_lock}
    pre_n, post_n = math.ceil(rate), math.ceil(0.5 * rate)
    relative, restraint = {}, {}
    for name in brief["beats"]:
        frame = beats[name]
        relative[name] = {k: (None if events[k] is None else events[k] - frame) for k in events}
        relative[name]["hit"] = None if name not in hits else hits[name] - frame
        pre = [motion[f - start] for f in range(max(start + 1, frame - pre_n), frame) if start <= f < end]
        post = [motion[f - start] for f in range(frame, min(end, frame + post_n)) if start <= f < end]
        pre_mean = sum(pre) / len(pre) if pre else 0.0
        post_mean = sum(post) / len(post) if post else 0.0
        restraint[name] = round((post_mean - pre_mean) / (post_mean + pre_mean + 0.002), 4)
    checks = [evaluate(c, {**events, "hits": hits, "peak": peak, "ocr": readable is not None}, start, end, beats)
              for c in brief["protected"]]
    descriptor = []
    motion_max = max((v for v in motion if v is not None), default=0.0) or 1.0
    descriptor += [v / motion_max for v in resample(motion)]
    descriptor += resample(lock)
    descriptor += resample(readable or [0.0] * len(paths))
    descriptor += resample(luma)
    return {
        "schema": SCHEMA, "take": take,
        "render_manifest": {"path": str(manifest), **manifest_identity},
        "start_frame": start, "end_frame_exclusive": end,
        "display_rate": {"numerator": rate.numerator, "denominator": rate.denominator},
        "beats": beats, "title_text": title,
        "analysis": {"width": ANALYSIS_SIZE[0], "height": ANALYSIS_SIZE[1], "backend": planes.backend,
                     "lock_box": list(box) if box else None,
                     "python": sys.version.split()[0],
                     "method": {"motion": "mean |diff| of log(L+16) minus frame median, previous frame",
                                "lock": "NCC with the final frame in the OCR title box (padded) or the full frame",
                                "lock_region": "title (OCR box on the final frame)" if box else "full_frame",
                                "readable": "normalised Levenshtein similarity of OCR text to the title (alphanumerics)",
                                "readable_threshold": MATCH, "lock_threshold": LOCK,
                                "first_readable": "first of two consecutive frames at or above the threshold",
                                "held": "from this frame to the end, ignoring single-frame OCR dropouts; "
                                        "starts on two consecutive reads",
                                "peak": "strongest change of the whole take (used by peak_motion_near)",
                                "hit_window_frames": window, "restraint": "(post - pre) / (post + pre + 0.002), motion "
                                                                          "1 s before vs 0.5 s from the beat"}},
        "curves": {"motion": [None if v is None else round(v, 6) for v in motion],
                   "lock": [round(v, 4) for v in lock], "readable": readable, "luma": [round(v, 4) for v in luma]},
        "ocr": {**ocr_info, "sampled_every": 1, "text": texts},
        "events": {**events, "hits": hits, "peak": peak,
                   "hit": hits.get("downbeat", next(iter(hits.values()), None))},
        "relative": relative, "restraint": restraint, "protected": checks,
        "descriptor": [round(v, 5) for v in descriptor],
        "scope": "Measured from the render's native PNG frames at analysis size. OCR readability is a proxy for "
                 "whether the word reads; motion includes lighting change. Not a creative judgment, perceptual "
                 "sync check or colour measurement.",
    }


def write_metrics(render_dir, brief, take, output, **options):
    output = Path(output).resolve()
    result = measure_take(render_dir, brief, take, **options)
    manifest = Path(result["render_manifest"]["path"]).resolve()
    try:
        # Relative to the metrics file, so a copied or moved workspace still binds.
        result["render_manifest"]["path"] = Path(os.path.relpath(manifest, output.parent)).as_posix()
    except ValueError:  # another drive
        result["render_manifest"]["path"] = manifest.as_posix()
    return write_new_json(output, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--render", required=True, type=Path, help="Render run directory (review.json + frames/)")
    parser.add_argument("--brief", required=True, type=Path, help="Measured brief JSON")
    parser.add_argument("--take", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--no-ocr", action="store_true")
    parser.add_argument("--ffmpeg")
    args = parser.parse_args()
    brief = json.loads(args.brief.read_text(encoding="utf-8-sig"))
    try:
        print(write_metrics(args.render, brief, args.take, args.output, ocr=not args.no_ocr, ffmpeg=args.ffmpeg))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
