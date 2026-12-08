"""Build the N-way review board for one treatment-exploration pass.

Every take of a pass is put on one clock so a director can judge the treatments against
each other and against the brief's beats:

* grid.mp4            all takes tiled and labelled, the shared reference audio, a frame
                      readout and a beat-marked progress strip; decoded and verified
* contact-sheet.png   rows = takes, columns = frames around the primary beat
* observation-T.png   one take for an agent to look at: frames concentrated around the
                      beats plus the measured curves (motion, lock, readable, luma)
* index.html          local review page: synchronized playback, beat markers, curves,
                      per-take evidence and a direction form that exports
                      ue-llm-toolkit.treatment-notes.v1 (recorded_by.type "human")
* board.json          identities of every input and output, the dispersion table

Nothing is drawn until the pass verifies: the pass plan, compiled plans, authoring receipt,
each take's render manifest (native PNG headers), clip receipt, review MP4 and reference
WAV are bound by size and SHA-256, and every take must share map, preset, range, rate,
picture size and reference audio. Metrics are optional; a take without metrics.json is
shown as "not measured". Measurements are evidence, not verdicts: board.json records
creative_review "unrecorded" until a person files direction.

Pillow is optional. Without it the stills are skipped with a recorded reason; the movie,
page and manifest still build. FFmpeg with libx264 is required for grid.mp4.
"""

import argparse
import hashlib
import html
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from array import array
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

import treatment_spec as spec
from review_clip import display_rate, file_identity, media_tools, render_inputs, review_gop_frames, run_tool, verify_movie
from shot_review_handoff import check_frame_inventory, clip_audio, link, local_path, require, require_identity
from shot_revision import SHA256, write_new_json

SCHEMA = "ue-llm-toolkit.review-board.v1"
AUTHOR_SCHEMA = "ue-llm-toolkit.treatment-author.v1"
CLIP_SCHEMA = "ue-llm-toolkit.review-clip.v1"
METRICS_SCHEMA = "ue-llm-toolkit.treatment-metrics.v1"
NOTES_SCHEMA = "ue-llm-toolkit.treatment-notes.v1"
# Shared with explore.py (validate_notes); test_review_board checks they stay identical.
VERDICTS = ("keep", "develop", "drop", "undecided")
VIEWING_MODES = ("normal-speed-playback", "listening", "frame-step", "sampled-frames", "full-size-still",
                 "metrics", "native-inspection", "contact-sheet")
CURVES = ("motion", "lock", "readable", "luma")
EVENTS = ("readable", "lock", "hit")
OPTIONAL_EVENTS = ("first_readable",)  # shown when treatment_metrics reports them
CHECK_STATUSES = ("pass", "fail", "unmeasured")
METRICS_FIELDS = ("schema", "take", "render_manifest", "start_frame", "end_frame_exclusive", "display_rate",
                  "beats", "title_text", "analysis", "curves", "ocr", "events", "relative", "restraint",
                  "protected", "descriptor", "scope")
CONTACT_OFFSETS = (-24, -6, -2, 0, 2, 6, 24)
OBSERVATION_OFFSETS = (0, -2, 2, -6, 6, -12, 12, -24, 24)
OBSERVATION_FRAMES = 10
DEFAULT_NEAR_DUPLICATE = 0.05
GRID_WIDTH = 1920
BOARD_SCOPE = ("Review package for one pass. Identities bind the inputs the board was built from; the grid is a "
               "lossy H.264 proxy of the per-take review clips; stills are drawn from the native PNG frames. "
               "Curves and checks are measurements, not creative verdicts. Creative review is unrecorded until "
               "a person files direction notes.")

# Palette shared by the movie, the stills and the page.
INK = {"bg": (14, 14, 15), "panel": (22, 22, 23), "hair": (40, 40, 43), "text": (235, 232, 227),
       "text2": (170, 166, 159), "text3": (117, 114, 109), "accent": (227, 168, 87),
       "pass": (147, 194, 154), "fail": (226, 125, 102), "unmeasured": (142, 139, 134),
       "motion": (230, 226, 218), "lock": (134, 172, 208), "readable": (166, 212, 159), "luma": (179, 154, 214)}

FONT_FILES = {
    "sans": ("Inter-Medium.ttf", "Inter-Regular.ttf", "segoeui.ttf", "SegoeUI.ttf", "arial.ttf", "Arial.ttf",
             "Helvetica.ttc", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"),
    "bold": ("Inter-SemiBold.ttf", "Inter-Bold.ttf", "seguisb.ttf", "segoeuib.ttf", "arialbd.ttf",
             "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"),
    "mono": ("CascadiaMono.ttf", "consola.ttf", "JetBrainsMono-Regular.ttf", "Menlo.ttc", "SFNSMono.ttf",
             "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf"),
}


# --------------------------------------------------------------------------- records


def _unique(pairs):
    record = {}
    for key, value in pairs:
        if key in record:
            raise ValueError(f"Repeated JSON field: {key}")
        record[key] = value
    return record


def _refuse_constant(name):
    raise ValueError(f"Non-finite JSON number: {name}")


def load_json(value, label):
    """Read a local JSON file once; return (resolved path, value, {size_bytes, sha256})."""
    path = local_path(value).resolve(strict=True)
    local_path(path)
    require(path.is_file(), f"{label} must be a file: {path}")
    raw = path.read_bytes()
    try:
        record = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_refuse_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} is not valid JSON ({path}): {error}") from error
    return path, record, {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def frame_or_none(value, start, end):
    return value is None or (type(value) is int and start <= value < end)


def review_events(metrics, primary, beats):
    """Select the hit relative to the same beat shown in the review."""
    offset = metrics["relative"].get(primary, {}).get("hit")
    return {**metrics["events"], "hit": None if offset is None else beats[primary] + offset}


def media_href(path, directory):
    """URL of a local file as seen from a page in directory (relative when the volume allows)."""
    try:
        return quote(Path(os.path.relpath(path, directory)).as_posix(), safe="/")
    except ValueError:
        return Path(path).as_uri()


# --------------------------------------------------------------------------- pass verification


def select_takes(order, takes):
    if not takes:
        return list(order)
    require(len(set(takes)) == len(takes), "Each --take may be named once")
    unknown = [take for take in takes if take not in order]
    require(not unknown, f"Unknown take(s) {', '.join(unknown)}; this pass has {', '.join(order)}")
    return [take for take in order if take in takes]


def compiled_plans(plans, treatments, brief, beats):
    require(isinstance(plans, list) and plans, "plans.json must list the compiled native plans")
    compiled = {}
    for item in plans:
        spec.validate_plan(item)
        require(item["take"] not in compiled, f"plans.json repeats take {item['take']}")
        compiled[item["take"]] = item
    require(set(compiled) == set(treatments),
            f"plans.json compiles {', '.join(sorted(compiled))} but the pass plans {', '.join(treatments)}")
    numbers = [item["take_number"] for item in plans]
    require(len(set(numbers)) == len(numbers), "Native take numbers must be unique within a pass")
    for take, treatment in treatments.items():
        provenance = compiled[take]["provenance"]
        require(isinstance(provenance, dict) and provenance.get("treatment") == treatment["id"]
                and provenance.get("treatment_sha256") == spec.digest(treatment),
                f"{take}: the compiled plan is stale; plan.json changed after compiling (treatment SHA-256)")
        require(compiled[take]["display_rate"] == brief["display_rate"]
                and compiled[take]["frame_range"] == brief["frame_range"] and provenance.get("beats") == beats,
                f"{take}: the compiled plan's clock, range or beats differ from the brief")
        components = provenance.get("components")
        require(isinstance(components, list) and len(components) == len(treatment["components"])
                and all(isinstance(c, dict) and c.get("index") == i and c.get("use") == treatment["components"][i]["use"]
                        and isinstance(c.get("params"), dict) for i, c in enumerate(components)),
                f"{take}: compiled components differ from the treatment")
    return compiled


def authored_takes(author, selected, compiled):
    require(isinstance(author, dict) and author.get("schema") == AUTHOR_SCHEMA and author.get("status") == "succeeded"
            and author.get("launcher_completion") == "verified",
            "Expected a successful, launcher-verified treatment authoring receipt (author.json)")
    entries = author.get("takes")
    require(isinstance(entries, list), "author.json lists no takes")
    authored = {}
    for entry in entries:
        require(isinstance(entry, dict) and isinstance(entry.get("take"), str) and entry["take"] not in authored,
                "author.json take entries must be objects with distinct take ids")
        authored[entry["take"]] = entry
    for take in selected:
        entry, plan = authored.get(take), compiled[take]
        require(entry is not None, f"author.json does not include {take}; author the pass before reviewing it")
        require(entry.get("sequence") == plan["sequence"] and entry.get("plan_sha256") == spec.digest(plan)
                and isinstance(entry.get("package_sha256"), str) and SHA256.fullmatch(entry["package_sha256"]),
                f"{take}: the authoring receipt differs from its compiled plan (sequence or plan SHA-256)")
    map_sha = author.get("map_sha256")
    require(map_sha is None or (isinstance(map_sha, str) and SHA256.fullmatch(map_sha)), "Invalid author map_sha256")
    return authored


def source_packages(data, take):
    identity = data.get("source_identity")
    require(isinstance(identity, dict) and isinstance(identity.get("packages"), dict)
            and isinstance(identity.get("project_sha256"), str) and SHA256.fullmatch(identity["project_sha256"])
            and all(isinstance(identity["packages"].get(name), dict)
                    and isinstance(identity["packages"][name].get("sha256"), str)
                    and SHA256.fullmatch(identity["packages"][name]["sha256"]) for name in ("map", "sequence", "preset")),
            f"{take}: the render manifest lacks the SHA-256 of its map, sequence and preset packages")
    return identity


def take_view(take, plan, authored, take_dir, rate, start, end, directory):
    manifest = take_dir / "render" / "review.json"
    require(manifest.is_file(), f"{take}: no render manifest at {manifest}")
    manifest = manifest.resolve(strict=True)
    data, render_rate, _, render_id = render_inputs(manifest, None)
    require(data.get("launcher_completion") == "verified",
            f"{take}: the render launcher has not verified clean completion")
    require(data["sequence"] == plan["sequence"] and data["map"] == plan["map"],
            f"{take}: the render names a different sequence or map than its plan")
    require(render_rate == rate and (data["start_frame"], data["end_frame_exclusive"]) == (start, end),
            f"{take}: the render's display rate or frame range differs from the brief")
    identity = source_packages(data, take)
    require(identity["packages"]["sequence"]["sha256"] == authored["package_sha256"],
            f"{take}: the rendered sequence package differs from the authored take (package SHA-256)")

    receipt_file = take_dir / "clip" / "review-clip.json"
    require(receipt_file.is_file(), f"{take}: no review clip receipt at {receipt_file}")
    clip_path, clip, clip_id = load_json(receipt_file, f"{take} clip receipt")
    require(clip.get("schema") == CLIP_SCHEMA, f"{take}: expected a {CLIP_SCHEMA} receipt")
    reference = clip.get("render_manifest")
    require(isinstance(reference, dict) and isinstance(reference.get("path"), str)
            and local_path(reference["path"], clip_path.parent).resolve(strict=True) == manifest,
            f"{take}: the clip receipt points to a different render manifest")
    require_identity(reference, render_id, f"{take} render manifest named by the clip receipt")
    source = clip.get("editable_source")
    require(isinstance(source, dict) and all(source.get(key) == data.get(key) for key in
                                             ("project_file", "map", "sequence", "preset", "source_identity")),
            f"{take}: the clip receipt's editable source differs from the render manifest")
    require(display_rate(clip, None)[0] == rate
            and all(type(clip.get(key)) is int and clip[key] == data[key] for key in ("start_frame", "end_frame_exclusive")),
            f"{take}: the clip receipt's clock or range differs from the render")
    picture = check_frame_inventory(data, clip)
    audio = clip_audio(clip, clip_path.parent, directory, rate)
    require(clip["verification"].get("audio_codec") == ("aac" if audio else None),
            f"{take}: the clip's verified sound stream disagrees with its reference audio")
    output = clip.get("output")
    require(isinstance(output, dict) and output.get("path") == "review.mp4",
            f"{take}: expected review.mp4 beside the clip receipt")
    movie = (clip_path.parent / "review.mp4").resolve(strict=True)
    require(movie.parent == clip_path.parent, f"{take}: the review clip must live beside its receipt")
    movie_id = file_identity(movie)
    require_identity(output, movie_id, f"{take} review clip")
    return {"take": take, "take_dir": take_dir, "manifest": manifest, "manifest_id": render_id, "render": data,
            "receipt": clip_path, "receipt_id": clip_id, "clip": clip, "movie": movie, "movie_id": movie_id,
            "picture": picture, "audio": audio, "identity": identity}


def series(values, label, count, *, nullable_items=False):
    require(isinstance(values, list) and len(values) == count, f"{label} must hold one value per rendered frame")
    require(all(finite(v) or (nullable_items and v is None) for v in values),
            f"{label} values must be finite numbers" + (" or null" if nullable_items else ""))
    return values


def validate_metrics(record, *, take, base, manifest, manifest_id, brief, rate, start, end):
    """Check a treatment-metrics.v1 record against this take's render and this brief."""
    label = f"{take} metrics"
    require(isinstance(record, dict) and record.get("schema") == METRICS_SCHEMA, f"{label}: expected {METRICS_SCHEMA}")
    missing = [key for key in METRICS_FIELDS if key not in record]
    require(not missing, f"{label} lacks {', '.join(missing)}")
    require(record["take"] == take, f"{label} names take {record['take']!r}")
    reference = record["render_manifest"]
    require(isinstance(reference, dict) and isinstance(reference.get("path"), str)
            and local_path(reference["path"], base).resolve(strict=True) == manifest,
            f"{label} measured a different render manifest")
    require_identity(reference, manifest_id, f"{label} render manifest (stale metrics: re-measure the take)")
    require(type(record["start_frame"]) is int and type(record["end_frame_exclusive"]) is int
            and (record["start_frame"], record["end_frame_exclusive"]) == (start, end)
            and display_rate(record, None)[0] == rate, f"{label} clock or range differs from the render")
    require(record["beats"] == spec.beat_table(brief), f"{label} was measured against different beats")
    require(record["title_text"] == brief.get("title_text"), f"{label} was measured for a different title_text")
    require(isinstance(record["analysis"], dict), f"{label} analysis must be an object")
    count = end - start
    curves = record["curves"]
    require(isinstance(curves, dict) and all(name in curves for name in CURVES), f"{label} curves need {', '.join(CURVES)}")
    series(curves["motion"], f"{label} motion", count, nullable_items=True)
    series(curves["lock"], f"{label} lock", count)
    series(curves["luma"], f"{label} luma", count)
    if curves["readable"] is not None:
        series(curves["readable"], f"{label} readable", count, nullable_items=True)
    ocr = record["ocr"]
    require(isinstance(ocr, dict) and type(ocr.get("available")) is bool, f"{label} ocr.available must be true or false")
    events = record["events"]
    require(isinstance(events, dict) and all(name in events and frame_or_none(events[name], start, end) for name in EVENTS)
            and all(frame_or_none(events.get(name), start, end) for name in OPTIONAL_EVENTS),
            f"{label} events must be frames inside the range or null")
    named = set(brief["beats"])
    relative = record["relative"]
    require(isinstance(relative, dict) and set(relative) <= named and all(
        isinstance(row, dict) and all(name in row and (row[name] is None or
            (type(row[name]) is int and start <= brief["beats"][beat] + row[name] < end)) for name in EVENTS)
        for beat, row in relative.items()), f"{label} relative events must resolve inside the range at named beats")
    hits = events.get("hits")
    if hits is not None:
        expected_hits = {beat: brief["beats"][beat] + row["hit"] for beat, row in relative.items()
                         if row["hit"] is not None}
        require(isinstance(hits, dict) and hits == expected_hits and all(type(frame) is int for frame in hits.values()),
                f"{label} absolute hits disagree with the per-beat offsets")
    restraint = record["restraint"]
    require(isinstance(restraint, dict) and set(restraint) <= named and all(finite(v) for v in restraint.values()),
            f"{label} restraint must map named beats to finite numbers")
    checks = record["protected"]
    expected = {item["id"]: item["kind"] for item in brief["protected"]}
    require(isinstance(checks, list) and all(isinstance(c, dict) and isinstance(c.get("id"), str)
                                            and c.get("status") in CHECK_STATUSES for c in checks),
            f"{label} protected checks need an id and a status of {', '.join(CHECK_STATUSES)}")
    observed = {c["id"]: c.get("kind") for c in checks}
    require(len(observed) == len(checks) and observed == expected,
            f"{label} protected checks differ from the brief's protected qualities")
    descriptor = record["descriptor"]
    require(isinstance(descriptor, list) and descriptor and all(finite(v) for v in descriptor),
            f"{label} descriptor must be a nonempty list of finite numbers")
    require(isinstance(record["scope"], str) and record["scope"].strip(), f"{label} needs its scope statement")
    return record


SHARED = ("project_file", "project_sha256", "map", "preset", "engine_version", "width", "height", "reference_audio")


def shared_fields(view):
    data, identity = view["render"], view["identity"]
    audio = view["audio"]
    return {"project_file": data["project_file"], "project_sha256": identity["project_sha256"],
            "map": identity["packages"]["map"], "preset": identity["packages"]["preset"],
            "engine_version": data["engine_version"], **view["picture"],
            "reference_audio": {k: v for k, v in audio.items() if k != "path"} if audio else None}


def load_pass(pass_dir, brief, *, takes=None, output_dir=None):
    """Verify a rendered pass and return what the board and the editorial timeline need.

    output_dir only decides how paths are written into returned records (relative where possible).
    """
    pass_dir = local_path(pass_dir).resolve(strict=True)
    require(pass_dir.is_dir(), f"Pass directory not found: {pass_dir}")
    directory = Path(output_dir).resolve() if output_dir is not None else pass_dir
    brief_path, brief_record, brief_id = load_json(brief, "brief")
    spec.validate_brief(brief_record)
    beats = spec.beat_table(brief_record)
    rate = spec.rate(brief_record["display_rate"], "brief display_rate")
    start = brief_record["frame_range"]["start_frame"]
    end = brief_record["frame_range"]["end_frame_exclusive"]

    plan_path, plan, plan_id = load_json(pass_dir / "plan.json", "pass plan")
    require(isinstance(plan, dict), "plan.json must be a treatment pass")
    bound = "brief_sha256" in plan
    spec.validate_pass(plan, spec.digest(brief_record) if bound else None)
    number = plan["pass"]
    treatments = {spec.take_id(number, t["id"]): t for t in plan["treatments"]}
    selected = select_takes(list(treatments), takes)

    plans_path, plans, plans_id = load_json(pass_dir / "plans.json", "compiled plans")
    compiled = compiled_plans(plans, treatments, brief_record, beats)
    author_path, author, author_id = load_json(pass_dir / "author.json", "authoring receipt")
    authored = authored_takes(author, selected, compiled)

    views = []
    for take in selected:
        view = take_view(take, compiled[take], authored[take], pass_dir / "takes" / take, rate, start, end, directory)
        metrics_file = view["take_dir"] / "metrics.json"
        view["metrics"] = view["metrics_path"] = view["metrics_id"] = None
        if metrics_file.exists():
            path, record, identity = load_json(metrics_file, f"{take} metrics")
            view["metrics"] = validate_metrics(record, take=take, base=path.parent, manifest=view["manifest"],
                                               manifest_id=view["manifest_id"], brief=brief_record, rate=rate,
                                               start=start, end=end)
            view["metrics_path"], view["metrics_id"] = path, identity
        view.update(treatment=treatments[take], plan=compiled[take], authored=authored[take])
        views.append(view)

    shared = shared_fields(views[0])
    for view in views[1:]:
        other = shared_fields(view)
        differing = [key for key in SHARED if other[key] != shared[key]]
        require(not differing, f"{view['take']} is not comparable with {views[0]['take']}: "
                               f"{', '.join(differing)} differ. Every take of a pass shares the stage and the cue.")
    map_sha = author.get("map_sha256")
    require(map_sha is None or map_sha == shared["map"]["sha256"],
            "The rendered stage map differs from the map the takes were authored against")
    cue = brief_record.get("audio")
    reference = shared["reference_audio"]
    if cue and reference is not None:
        require(reference["origin_frame"] == cue["origin_frame"],
                "The clips' reference audio origin differs from the brief's audio origin_frame")
    if cue and "sha256" in cue:
        require(isinstance(cue["sha256"], str) and SHA256.fullmatch(cue["sha256"]),
                "The brief's audio SHA-256 must be a lowercase hex digest")
        require(reference is not None and reference["sha256"] == cue["sha256"],
                "The clips' reference audio SHA-256 differs from the measured brief's cue")
    return {"pass_dir": pass_dir, "directory": directory, "number": number, "plan": plan,
            "brief": brief_record, "brief_path": brief_path, "brief_id": brief_id, "brief_binding": bound,
            "plan_path": plan_path, "plan_id": plan_id, "plans_path": plans_path, "plans_id": plans_id,
            "author": author, "author_path": author_path, "author_id": author_id,
            "rate": rate, "start": start, "end": end, "beats": beats, "shared": shared,
            "audio": views[0]["audio"], "takes": views, "omitted": [t for t in treatments if t not in selected]}


# --------------------------------------------------------------------------- frames to look at


def beat_names(brief):
    return list(brief["beats"])


def contact_columns(beats, primary, start, end):
    """[(label, frame)] for start, primary beat +/- CONTACT_OFFSETS and end, in frame order."""
    columns = {}
    for label, frame in ([("start", start)]
                         + [(primary if off == 0 else f"{primary}{off:+d}", beats[primary] + off) for off in CONTACT_OFFSETS]
                         + [("end", end - 1)]):
        if start <= frame < end and frame not in columns:
            columns[frame] = label
    return [(label, frame) for frame, label in sorted(columns.items())]


def observation_frames(beats, named, start, end, events=None, count=OBSERVATION_FRAMES):
    """Frames for one take's observation sheet: start, end, then beat offsets round-robin, then events."""
    chosen = {start: "start", end - 1: "end"}
    candidates = [[(name if off == 0 else f"{name}{off:+d}", beats[name] + off) for off in OBSERVATION_OFFSETS]
                  for name in named]
    for depth in range(len(OBSERVATION_OFFSETS)):
        for options in candidates:
            if len(chosen) >= count:
                break
            label, frame = options[depth]
            if start <= frame < end and frame not in chosen:
                chosen[frame] = label
    for name in sorted(set(EVENTS + OPTIONAL_EVENTS) & set(events or {})):
        frame = events[name]
        if type(frame) is int and start <= frame < end and frame not in chosen:
            chosen[frame] = name
    return sorted(chosen.items())


def relative_label(frame, beats, named):
    if not named:
        return ""
    name = min(named, key=lambda n: (abs(frame - beats[n]), beats[n]))
    offset = frame - beats[name]
    return name if offset == 0 else f"{name} {'+' if offset > 0 else '−'}{abs(offset)}"


# --------------------------------------------------------------------------- dispersion


def dispersion(views, threshold):
    """Pairwise RMS distance between measured take descriptors (Design Galleries' dispersion)."""
    measured = [v for v in views if v["metrics"] is not None]
    result = {"method": "root-mean-square difference of the treatment_metrics descriptors (output space)",
              "threshold": threshold, "unmeasured": [v["take"] for v in views if v["metrics"] is None],
              "pairs": [], "near_duplicates": [], "nearest": {}, "spread": None}
    if len(measured) < 2:
        result["status"] = "not_measured" if not measured else "insufficient"
        result["reason"] = "Dispersion needs descriptors from at least two measured takes."
        return result
    lengths = {len(v["metrics"]["descriptor"]) for v in measured}
    bases = {spec.canonical(comparison_basis(v["metrics"]["analysis"])[0]) for v in measured}
    ignored = sorted({key for v in measured for key in comparison_basis(v["metrics"]["analysis"])[1]})
    result["basis"] = {"descriptor_length": sorted(lengths), "ignored_per_take_method_fields": ignored}
    if len(lengths) != 1 or len(bases) != 1:
        result["status"] = "incomparable"
        result["reason"] = ("Measured takes used different descriptor lengths, analysis sizes or methods; "
                            "re-measure them together.")
        return result
    for i, a in enumerate(measured):
        for b in measured[i + 1:]:
            da, db = a["metrics"]["descriptor"], b["metrics"]["descriptor"]
            distance = math.sqrt(sum((x - y) ** 2 for x, y in zip(da, db)) / len(da))
            result["pairs"].append({"pair": [a["take"], b["take"]], "distance": round(distance, 6),
                                    "near_duplicate": distance < threshold})
    result["near_duplicates"] = [{"pair": row["pair"], "distance": row["distance"]}
                                 for row in result["pairs"] if row["near_duplicate"]]
    for view in measured:
        rows = [row for row in result["pairs"] if view["take"] in row["pair"]]
        best = min(rows, key=lambda row: row["distance"])
        result["nearest"][view["take"]] = {"take": next(t for t in best["pair"] if t != view["take"]),
                                           "distance": best["distance"]}
    result["spread"] = round(sum(row["distance"] for row in result["pairs"]) / len(result["pairs"]), 6)
    result["status"] = "partial" if result["unmeasured"] else "measured"
    return result


def comparison_basis(analysis):
    """The measuring procedure behind a descriptor: analysis size plus textual and scalar method settings.

    List- or object-valued method entries (a title box found in this take, say) are per-take
    measurements rather than procedure; they are returned separately so the board can say so.
    """
    method = analysis.get("method") if isinstance(analysis.get("method"), dict) else {"value": analysis.get("method")}
    procedure = {key: value for key, value in method.items() if not isinstance(value, (list, dict))}
    per_take = sorted(key for key, value in method.items() if isinstance(value, (list, dict)))
    return {"size": [analysis.get("width"), analysis.get("height")], "method": procedure}, per_take


def structural_divergence(views):
    ids = {v["treatment"]["id"]: v["take"] for v in views}
    rows = spec.divergence({"treatments": [v["treatment"] for v in views]})
    return [{**row, "pair": [ids[row["pair"][0]], ids[row["pair"][1]]]} for row in rows]


# --------------------------------------------------------------------------- direction notes


def validate_notes(notes, components, pass_number=None):
    """Validate ue-llm-toolkit.treatment-notes.v1 against the takes it names.

    components maps take id -> number of components in that take.
    """
    spec.exact_fields(notes, ("schema", "pass", "recorded_by", "takes"), ("viewing", "next", "recorded_at"),
                      label="notes")
    require(notes["schema"] == NOTES_SCHEMA, f"notes schema must be {NOTES_SCHEMA}")
    spec.integer(notes["pass"], "notes pass", 1, 99)
    require(pass_number is None or notes["pass"] == pass_number, "The notes are for a different pass")
    who = notes["recorded_by"]
    spec.exact_fields(who, ("type", "name"), label="recorded_by")
    require(who["type"] in ("human", "agent"), "recorded_by.type must be human or agent")
    spec.text(who["name"], "recorded_by.name", 120)
    if "recorded_at" in notes:
        spec.text(notes["recorded_at"], "recorded_at", 64)
    if "viewing" in notes:
        viewing = notes["viewing"]
        spec.exact_fields(viewing, ("modes",), ("display",), label="viewing")
        modes = viewing["modes"]
        require(isinstance(modes, list) and len(set(modes)) == len(modes) and all(m in VIEWING_MODES for m in modes),
                f"viewing modes must be distinct values among {', '.join(VIEWING_MODES)}")
        if "display" in viewing:
            spec.text(viewing["display"], "viewing.display", 300)
    takes = notes["takes"]
    require(isinstance(takes, dict) and takes, "notes must record at least one take")
    for take, entry in takes.items():
        require(take in components, f"notes name unknown take {take}")
        spec.exact_fields(entry, ("verdict",), ("strengths", "problems", "keep_components", "notes"), label=take)
        require(entry["verdict"] in VERDICTS, f"{take} verdict must be one of {', '.join(VERDICTS)}")
        for field in ("strengths", "problems"):
            items = entry.get(field, [])
            require(isinstance(items, list) and all(isinstance(s, str) and s.strip() and len(s) <= 2000 for s in items),
                    f"{take} {field} must be a list of nonempty strings")
        keep = entry.get("keep_components", [])
        require(isinstance(keep, list) and len(set(keep)) == len(keep)
                and all(type(i) is int and 0 <= i < components[take] for i in keep),
                f"{take} keep_components must be distinct indexes of its components")
        if "notes" in entry:
            require(isinstance(entry["notes"], str) and len(entry["notes"]) <= 8000, f"{take} notes must be text")
    if "next" in notes:
        step = notes["next"]
        spec.exact_fields(step, ("request",), ("combine",), label="next")
        spec.text(step["request"], "next.request", 4000)
        combine = step.get("combine", [])
        require(isinstance(combine, list), "next.combine must be a list")
        for item in combine:
            spec.exact_fields(item, ("take", "component", "why"), label="next.combine entry")
            require(item["take"] in components, f"next.combine names unknown take {item['take']}")
            require(type(item["component"]) is int and 0 <= item["component"] < components[item["take"]],
                    f"next.combine {item['take']} component must index its components")
            spec.text(item["why"], f"next.combine {item['take']}.{item['component']} why")
    return notes


# --------------------------------------------------------------------------- media


def resolve_tools(ffmpeg=None, ffprobe=None):
    """Resolve FFmpeg and FFprobe, preferring the sibling of whichever was supplied."""
    if ffprobe is None:
        ffprobe = "ffprobe"
        if ffmpeg is not None:
            found = shutil.which(str(ffmpeg))
            if found:
                sibling = Path(found).with_name("ffprobe" + Path(found).suffix)
                ffprobe = sibling if sibling.is_file() else "ffprobe"
    return media_tools(ffmpeg, ffprobe)


def ffmpeg_features(ffmpeg):
    encoders = run_tool(ffmpeg, ["-hide_banner", "-encoders"])
    filters = run_tool(ffmpeg, ["-hide_banner", "-filters"])
    require(re.search(r"\slibx264\s", encoders) is not None, "This FFmpeg build lacks libx264; supply a full build with --ffmpeg")
    names = {line.split()[1] for line in filters.splitlines() if len(line.split()) > 2 and "->" in line}
    return {name: name in names for name in ("drawtext", "xstack", "overlay", "pad", "scale")}


def font_dirs():
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    local = os.environ.get("LOCALAPPDATA")
    home = Path.home()
    candidates = [windows, Path(local) / "Microsoft" / "Windows" / "Fonts" if local else None,
                  Path("/System/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"), Path("/Library/Fonts"),
                  home / "Library" / "Fonts", Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
                  home / ".local" / "share" / "fonts", home / ".fonts"]
    return [d for d in candidates if d is not None and d.is_dir()]


def find_fonts():
    """Locate one sans, one bold and one mono TrueType font; record what was used."""
    index = {}
    for directory in font_dirs():
        for root, _, files in os.walk(directory):
            for name in files:
                index.setdefault(name.casefold(), Path(root) / name)
    found = {}
    for role, names in FONT_FILES.items():
        found[role] = next((index[n.casefold()] for n in names if n.casefold() in index), None)
    if found["bold"] is None:
        found["bold"] = found["sans"]
    return found


def font_record(fonts):
    return {role: ({"file": path.name, "sha256": file_identity(path)["sha256"]} if path else None)
            for role, path in fonts.items()}


def grid_layout(count):
    require(count >= 1, "A board needs at least one take")
    cols = 1 if count == 1 else 2 if count <= 4 else 3 if count <= 6 else 4 if count <= 8 else math.ceil(math.sqrt(count))
    return cols, math.ceil(count / cols)


def even(value):
    return max(2, int(value) // 2 * 2)


def hex_color(rgb, alpha=None):
    text = "0x" + "".join(f"{c:02X}" for c in rgb)
    return text if alpha is None else f"{text}@{alpha}"


def build_grid(work, movies, loaded, ffmpeg, ffprobe, fonts, features, max_width):
    """Tile every take's review clip with labels, a frame readout and a beat-marked strip."""
    views, rate, start, end = loaded["takes"], loaded["rate"], loaded["start"], loaded["end"]
    count, width, height = end - start, loaded["shared"]["width"], loaded["shared"]["height"]
    cols, rows = grid_layout(len(views))
    tile_w = even(min(width, max_width // cols))
    tile_h = even(round(tile_w * height / width))
    grid_w, grid_h = cols * tile_w, rows * tile_h
    strip = even(max(28, round(grid_w * 0.036)))
    out_h = grid_h + strip
    labelled = bool(features["drawtext"] and fonts["sans"] and fonts["mono"])
    if labelled:
        shutil.copyfile(fonts["sans"], work / "sans.ttf")
        shutil.copyfile(fonts["mono"], work / "mono.ttf")
    reason = None if labelled else ("FFmpeg drawtext is unavailable" if not features["drawtext"]
                                    else "No sans and mono TrueType fonts were found")
    label_size = max(10, round(tile_w / 42))
    chains = []
    for i, view in enumerate(views):
        chain = [f"scale={tile_w}:{tile_h}:flags=lanczos", "setsar=1", "format=yuv420p"]
        if labelled:
            (work / f"label{i}.txt").write_text(f"{view['take']}  {view['treatment']['name']}", encoding="utf-8")
            pad = max(4, label_size // 2)
            chain.append(f"drawtext=fontfile=sans.ttf:textfile=label{i}.txt:expansion=none:fontsize={label_size}"
                         f":fontcolor={hex_color(INK['text'])}:x={label_size}:y={label_size}:y_align=font"
                         f":box=1:boxcolor={hex_color((0, 0, 0), 0.5)}:boxborderw={pad}")
        chains.append(f"[{i}:v]{','.join(chain)}[t{i}]")
    if len(views) == 1:
        chains.append("[t0]null[g]")
    else:
        require(features["xstack"], "This FFmpeg build lacks the xstack filter")
        layout = "|".join(f"{(i % cols) * tile_w}_{(i // cols) * tile_h}" for i in range(len(views)))
        inputs = "".join(f"[t{i}]" for i in range(len(views)))
        chains.append(f"{inputs}xstack=inputs={len(views)}:layout={layout}:fill={hex_color(INK['bg'])}[g]")
    margin = round(strip * 0.34)
    track_w = grid_w - 2 * margin
    track_y = grid_h + round(strip * 0.76)
    text_size = max(9, round(strip * 0.29))
    text_y = grid_h + round(strip * 0.16)
    strip_chain = [f"pad={grid_w}:{out_h}:0:0:color={hex_color(INK['bg'])}",
                   f"drawbox=x={margin}:y={track_y}:w={track_w}:h=2:color={hex_color(INK['hair'])}:t=fill"]
    named = beat_names(loaded["brief"])
    for name in named:
        x = margin + round((loaded["beats"][name] - start + 0.5) * track_w / count) - 1
        strip_chain.append(f"drawbox=x={x}:y={track_y - 5}:w=2:h=12:color={hex_color(INK['accent'])}:t=fill")
    if labelled:
        shot = f"{loaded['brief']['shot']}  ·  pass {loaded['number']:02d}  ·  {len(views)} takes"
        (work / "strip-left.txt").write_text(shot, encoding="utf-8")
        digits = max(3, len(str(end - 1)))
        readout = f"%{{eif:n+{start}:d:{digits}}}" if start >= 0 else f"%{{eif:n+{start}:d}}"
        nominal = max(1, round(rate))
        if start >= 0:
            frame = f"n+{start}"
            readout += ("   %{eif:trunc((" + frame + f")/{nominal * 3600}):d:2}}:"
                        + "%{eif:mod(trunc((" + frame + f")/{nominal * 60}),60):d:2}}:"
                        + "%{eif:mod(trunc((" + frame + f")/{nominal}),60):d:2}}:"
                        + "%{eif:mod(" + frame + f",{nominal}):d:2}}")
        (work / "strip-right.txt").write_text(readout, encoding="utf-8")
        common = f"fontsize={text_size}:y={text_y}:y_align=font"
        strip_chain.append(f"drawtext=fontfile=sans.ttf:textfile=strip-left.txt:expansion=none:{common}"
                           f":fontcolor={hex_color(INK['text2'])}:x={margin}")
        strip_chain.append(f"drawtext=fontfile=mono.ttf:textfile=strip-right.txt:expansion=normal:{common}"
                           f":fontcolor={hex_color(INK['text'])}:x=w-tw-{margin}")
        flash = max(2, round(rate / 4))
        for i, name in enumerate(named):
            (work / f"beat{i}.txt").write_text(name, encoding="utf-8")
            first = loaded["beats"][name] - start
            strip_chain.append(f"drawtext=fontfile=sans.ttf:textfile=beat{i}.txt:expansion=none:{common}"
                               f":fontcolor={hex_color(INK['accent'])}:x=(w-tw)/2"
                               f":enable='between(n,{first},{first + flash - 1})'")
    chains.append(f"[g]{','.join(strip_chain)}[s]")
    duration = Fraction(count) / rate
    chains.append(f"color=c={hex_color(INK['text'])}:s=2x14:r={rate.numerator}/{rate.denominator}"
                  f":d={float(duration):.6f}[ph]")
    chains.append(f"[s][ph]overlay=x='{margin}+(n+0.5)*{track_w}/{count}-1':y={track_y - 6}:eval=frame"
                  f":shortest=1:eof_action=pass,format=yuv420p[v]")
    args = ["-nostdin", "-v", "error", "-xerror", "-n"]
    for movie in movies:
        args += ["-protocol_whitelist", "file", "-f", "mov", "-i", movie.name]
    audio = loaded["audio"]
    clock = rate.numerator
    args += ["-filter_complex", ";".join(chains), "-map", "[v]"]
    if audio:
        args += ["-map", "0:a:0", "-c:a", "copy"]
        clock = math.lcm(clock, audio["sample_rate"])
        require(clock < 2**31, "The picture and audio rates exceed the MP4 clock range")
    else:
        args += ["-an"]
    gop = review_gop_frames(rate)
    args += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-flags:v", "+cgop", "-g", str(gop),
             "-pix_fmt", "yuv420p", "-fps_mode", "passthrough",
             "-video_track_timescale", str(rate.numerator), "-movie_timescale", str(clock),
             "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", "grid.mp4"]
    run_tool(ffmpeg, args, cwd=work)
    grid = work / "grid.mp4"
    verification = verify_movie(ffprobe, ffmpeg, grid, rate, count, grid_w, out_h, audio, max_gop_frames=gop)
    return grid, {
        "layout": {"columns": cols, "rows": rows, "order": [v["take"] for v in views],
                   "tile_width": tile_w, "tile_height": tile_h, "strip_height": strip},
        "width": grid_w, "height": out_h, "verification": verification,
        "audio": ({"source": f"{views[0]['take']} review clip", "codec": "aac", "stream_copy": True}
                  if audio else None),
        "labels": {"burned": labelled, **({"reason": reason} if reason else {})},
    }


def audio_envelope(ffmpeg, movie, audio, count, rate):
    """Peak and RMS of the aligned review audio per sub-frame bin, for the page's waveform lane."""
    if audio is None:
        return None
    result = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file", "-f", "mov", "-i", str(movie),
         "-map", "0:a:0", "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
        stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"FFmpeg audio decode failed: {result.stderr.decode(errors='replace').strip()}")
    samples = array("h")
    samples.frombytes(result.stdout[:len(result.stdout) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    per_frame = max(1, min(4, 4800 // count))
    bins = count * per_frame
    step = Fraction(audio["sample_rate"]) / (rate * per_frame)
    peak, rms = [], []
    for b in range(bins):
        chunk = samples[round(b * step):round((b + 1) * step)]
        if chunk:
            peak.append(round(max(max(chunk), -min(chunk)) / 32768, 4))
            rms.append(round(math.sqrt(sum(x * x for x in chunk) / len(chunk)) / 32768, 4))
        else:
            peak.append(0.0)
            rms.append(0.0)
    return {"bins_per_frame": per_frame, "peak": peak, "rms": rms, "decoded_samples": len(samples),
            "expected_samples": audio["output_samples"],
            "source": "aligned AAC audio of the first take's review clip, downmixed to mono"}


# --------------------------------------------------------------------------- stills


def load_pillow():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    return Image, ImageDraw, ImageFont


class Stills:
    """Pillow drawing helpers for the contact sheet and the observation sheets."""

    def __init__(self, pil, fonts, loaded):
        self.Image, self.ImageDraw, self.ImageFont = pil
        self.fonts = fonts
        self.loaded = loaded
        self._fonts = {}

    def font(self, role, size):
        key = (role, size)
        if key not in self._fonts:
            path = self.fonts.get(role)
            if path is not None:
                self._fonts[key] = self.ImageFont.truetype(str(path), size)
            else:
                try:
                    self._fonts[key] = self.ImageFont.load_default(size)
                except TypeError:  # Pillow < 10.1
                    self._fonts[key] = self.ImageFont.load_default()
        return self._fonts[key]

    def frame(self, view, frame, size):
        """A native PNG frame, SHA-256-checked against the clip receipt, as RGB at size."""
        index = frame - self.loaded["start"]
        member = view["clip"]["frames"][index]
        require(member["source_frame"] == frame, f"{view['take']}: frame inventory out of order at {frame}")
        raw = (view["manifest"].parent / member["path"]).read_bytes()
        require({"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                == {"size_bytes": member["size_bytes"], "sha256": member["sha256"]},
                f"{view['take']}: {member['path']} changed after it was encoded")
        with self.Image.open(BytesIO(raw)) as image:
            image.load()
            # Alpha is dropped exactly as the review encode drops it.
            return image.convert("RGB").resize(size, self.Image.LANCZOS)

    @staticmethod
    def wrap(draw, text, font, width, max_lines=None):
        words, lines, line = text.split(), [], ""
        for word in words:
            trial = f"{line} {word}".strip()
            if line and draw.textlength(trial, font=font) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        if line:
            lines.append(line)
        if max_lines and (len(lines) > max_lines or
                          (lines and draw.textlength(lines[-1], font=font) > width)):
            lines = lines[:max_lines]
            while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > width:
                lines[-1] = lines[-1][:-1]
            lines[-1] = lines[-1].rstrip() + "…"
        return lines

    def contact_sheet(self, destination, primary):
        loaded = self.loaded
        views, start, end, beats = loaded["takes"], loaded["start"], loaded["end"], loaded["beats"]
        width, height = loaded["shared"]["width"], loaded["shared"]["height"]
        columns = contact_columns(beats, primary, start, end)
        thumb_w = 240
        thumb_h = max(2, round(thumb_w * height / width))
        margin, label_w, gap, row_gap = 40, 250, 8, 28
        header_h, colhead_h, footer_h = 96, 52, 56
        sheet_w = margin * 2 + label_w + len(columns) * (thumb_w + gap) - gap
        sheet_h = margin + header_h + colhead_h + len(views) * (thumb_h + row_gap) - row_gap + footer_h + margin
        sheet = self.Image.new("RGB", (sheet_w, sheet_h), INK["bg"])
        draw = self.ImageDraw.Draw(sheet)
        title = f"{loaded['brief']['shot']}  —  pass {loaded['number']:02d}"
        draw.text((margin, margin), title, font=self.font("bold", 30), fill=INK["text"])
        sub = (f"Contact sheet · rows: takes · columns: frames around {primary} (frame {beats[primary]}) · "
               f"{float(loaded['rate']):g} fps · native PNG frames, SHA-256 checked")
        draw.text((margin, margin + 44), sub, font=self.font("sans", 17), fill=INK["text2"])
        x0 = margin + label_w
        y0 = margin + header_h
        for c, (label, frame) in enumerate(columns):
            x = x0 + c * (thumb_w + gap)
            on_beat = frame == beats[primary]
            draw.text((x, y0), label.replace("-", " −").replace("+", " +"), font=self.font("sans", 17),
                      fill=INK["accent"] if on_beat else INK["text2"])
            draw.text((x, y0 + 24), f"f {frame}", font=self.font("mono", 15), fill=INK["text3"])
        y = y0 + colhead_h
        for view in views:
            treatment = view["treatment"]
            draw.text((margin, y), view["take"], font=self.font("mono", 22), fill=INK["text"])
            title_font = self.font("bold", 22)
            title = self.wrap(draw, treatment["name"], title_font, label_w - 24, 1)
            if title:
                draw.text((margin, y + 32), title[0], font=title_font, fill=INK["text"])
            uses = ", ".join(c["use"] for c in treatment["components"])
            for k, line in enumerate(self.wrap(draw, uses, self.font("sans", 15), label_w - 24, 3)):
                draw.text((margin, y + 66 + k * 20), line, font=self.font("sans", 15), fill=INK["text3"])
            for c, (_, frame) in enumerate(columns):
                x = x0 + c * (thumb_w + gap)
                sheet.paste(self.frame(view, frame, (thumb_w, thumb_h)), (x, y))
                if frame == beats[primary]:
                    draw.rectangle((x - 3, y - 3, x + thumb_w + 2, y + thumb_h + 2), outline=INK["accent"], width=2)
            y += thumb_h + row_gap
        footer = ("Frames are drawn from each take's native PNG render (alpha dropped as in the review encode). "
                  "Evidence for review, not a creative verdict.")
        draw.text((margin, sheet_h - margin - 22), footer, font=self.font("sans", 15), fill=INK["text3"])
        sheet.save(destination, "PNG", optimize=True)
        return {"columns": [{"label": label, "frame": frame} for label, frame in columns],
                "rows": [v["take"] for v in views], "thumb": [thumb_w, thumb_h], "size": list(sheet.size)}

    def observation(self, destination, view, motion_scale, primary):
        loaded = self.loaded
        start, end, beats = loaded["start"], loaded["end"], loaded["beats"]
        named = beat_names(loaded["brief"])
        width, height = loaded["shared"]["width"], loaded["shared"]["height"]
        metrics = view["metrics"]
        events = review_events(metrics, primary, beats) if metrics else None
        frames = observation_frames(beats, named, start, end, events)
        per_row = 5 if len(frames) <= 10 else 6 if len(frames) <= 12 else 7
        sheet_w, margin, gap = 1800, 40, 12
        thumb_w = (sheet_w - 2 * margin - (per_row - 1) * gap) // per_row
        thumb_h = max(2, round(thumb_w * height / width))
        treatment = view["treatment"]
        probe = self.ImageDraw.Draw(self.Image.new("RGB", (8, 8)))
        intent = self.wrap(probe, treatment["intent"], self.font("sans", 19), sheet_w - 2 * margin)
        watch = self.wrap(probe, "Watch for: " + treatment["watch_for"], self.font("sans", 17),
                          sheet_w - 2 * margin) if treatment.get("watch_for") else []
        header_h = 58 + 28 * len(intent) + 24 * len(watch) + 34
        rows = math.ceil(len(frames) / per_row)
        frames_h = rows * (thumb_h + 52)
        lanes = [("motion", "motion energy"), ("lock", "lock to final frame"),
                 ("readable", "readable (OCR match)"), ("luma", "mean luma")]
        lane_h, axis_h = (92 if metrics else 40), 34
        plot_h = len(lanes) * lane_h + axis_h
        checks = loaded["brief"]["protected"]
        checks_h = 40 + 26 * len(checks)
        sheet_h = margin + header_h + frames_h + 24 + plot_h + 24 + checks_h + 40 + margin
        sheet = self.Image.new("RGB", (sheet_w, sheet_h), INK["bg"])
        draw = self.ImageDraw.Draw(sheet)
        draw.text((margin, margin), view["take"], font=self.font("mono", 30), fill=INK["text"])
        draw.text((margin + draw.textlength(view["take"], font=self.font("mono", 30)) + 18, margin),
                  treatment["name"], font=self.font("bold", 30), fill=INK["text"])
        uses = " + ".join(c["use"] for c in treatment["components"])
        origin = treatment["origin"]
        lineage = origin["kind"] + (" of " + ", ".join(origin["parents"]) if origin.get("parents") else "")
        right = f"{uses}   ·   {lineage}   ·   {loaded['brief']['shot']} pass {loaded['number']:02d}"
        draw.text((sheet_w - margin - draw.textlength(right, font=self.font("sans", 16)), margin + 10), right,
                  font=self.font("sans", 16), fill=INK["text3"])
        y = margin + 52
        for line in intent:
            draw.text((margin, y), line, font=self.font("sans", 19), fill=INK["text2"])
            y += 28
        for line in watch:
            draw.text((margin, y), line, font=self.font("sans", 17), fill=INK["text3"])
            y += 24
        y = margin + header_h
        for k, (frame, label) in enumerate(frames):
            x = margin + (k % per_row) * (thumb_w + gap)
            ty = y + (k // per_row) * (thumb_h + 52)
            sheet.paste(self.frame(view, frame, (thumb_w, thumb_h)), (x, ty))
            on_beat = frame in {beats[n] for n in named}
            if on_beat:
                draw.rectangle((x - 3, ty - 3, x + thumb_w + 2, ty + thumb_h + 2), outline=INK["accent"], width=2)
            draw.text((x, ty + thumb_h + 8), f"f {frame}", font=self.font("mono", 17), fill=INK["text"])
            rel = relative_label(frame, beats, named)
            is_event = label in EVENTS + OPTIONAL_EVENTS
            tag = label.replace("_", " ") if label in ("start", "end") or is_event else rel
            draw.text((x + 82, ty + thumb_h + 9), tag, font=self.font("sans", 16),
                      fill=INK["accent"] if on_beat else (INK["readable"] if is_event else INK["text2"]))
        y += frames_h + 24
        self.plot(sheet, (margin, y, sheet_w - margin, y + plot_h), view, lanes, lane_h, motion_scale,
                  events, [f for f, _ in frames])
        y += plot_h + 24
        draw.text((margin, y), "Protected qualities", font=self.font("bold", 19), fill=INK["text"])
        y += 36
        results = {c["id"]: c for c in metrics["protected"]} if metrics else {}
        for item in checks:
            result = results.get(item["id"])
            status = ("for review" if item["kind"] == "note" else result["status"] if result else "not measured")
            color = INK.get(status, INK["text3"]) if result and item["kind"] != "note" else INK["text3"]
            draw.text((margin, y), status.upper(), font=self.font("mono", 15), fill=color)
            detail = f"{item['id']}  ·  {describe_check(item)}"
            if result and item["kind"] != "note" and ("observed" in result or "expected" in result):
                detail += f"  ·  expected {compact(result.get('expected'))}, observed {compact(result.get('observed'))}"
            draw.text((margin + 150, y - 1), detail, font=self.font("sans", 16), fill=INK["text2"])
            y += 26
        footer = (metrics["scope"] if metrics else "Not measured: no metrics.json for this take. "
                  "Frames are native PNGs; look at them, then listen to the clip at normal speed.")
        draw.text((margin, sheet_h - margin - 20), self.wrap(draw, footer, self.font("sans", 14),
                                                             sheet_w - 2 * margin, 1)[0],
                  font=self.font("sans", 14), fill=INK["text3"])
        sheet.save(destination, "PNG", optimize=True)
        return {"frames": [{"frame": f, "label": label} for f, label in frames], "size": list(sheet.size),
                "measured": metrics is not None}

    def plot(self, sheet, box, view, lanes, lane_h, motion_scale, events, sampled_frames):
        """Curves at 2x then downsampled, so lines are anti-aliased."""
        loaded = self.loaded
        start, end, beats = loaded["start"], loaded["end"], loaded["beats"]
        count = end - start
        named = beat_names(loaded["brief"])
        s = 2
        left, top, right, bottom = box
        w, h = (right - left) * s, (bottom - top) * s
        pad_l = 184 * s
        plot = self.Image.new("RGB", (w, h), INK["panel"])
        draw = self.ImageDraw.Draw(plot)
        span = w - pad_l - 16 * s

        def x_of(frame):
            return pad_l + (frame - start + 0.5) * span / count

        metrics = view["metrics"]
        for k, (name, title) in enumerate(lanes):
            y0, y1 = k * lane_h * s, (k + 1) * lane_h * s
            draw.line((0, y1 - 1, w, y1 - 1), fill=INK["hair"], width=1)
            draw.text((16 * s, y0 + 12 * s), title, font=self.font("sans", 15 * s), fill=INK[name])
            values = metrics["curves"][name] if metrics else None
            caption_y = y0 + 34 * s
            if name == "motion" and values is not None:
                scale = motion_scale or 1.0
                draw.text((16 * s, caption_y), f"scale {scale:.3g} (pass max)", font=self.font("sans", 12 * s),
                          fill=INK["text3"])
                caption_y += 17 * s
            else:
                scale = 1.0
            if values is None:
                message = ("not measured" if not metrics else "OCR unavailable" if name == "readable" else "absent")
                draw.text((pad_l + 12 * s, y0 + 12 * s), message, font=self.font("sans", 15 * s), fill=INK["text3"])
                continue
            inner0, inner1 = y0 + 10 * s, y1 - 18 * s
            points = []
            for i, v in enumerate(values):
                if v is None:
                    if len(points) > 1:
                        draw.line(points, fill=INK[name], width=2 * s, joint="curve")
                    points = []
                    continue
                ratio = max(0.0, min(1.0, v / scale))
                points.append((x_of(start + i), inner1 - ratio * (inner1 - inner0)))
            if len(points) > 1:
                draw.line(points, fill=INK[name], width=2 * s, joint="curve")
            # Event markers sit under the curve; their labels go in the caption column so they never collide.
            markers = {"motion": ["hit"], "lock": ["lock"], "readable": ["first_readable", "readable"]}.get(name, [])
            for event in markers:
                frame = events.get(event)
                if type(frame) is not int:
                    continue
                x = x_of(frame)
                hollow = event in OPTIONAL_EVENTS
                draw.polygon([(x, inner1 + 3 * s), (x - 5 * s, inner1 + 13 * s), (x + 5 * s, inner1 + 13 * s)],
                             fill=None if hollow else INK[name], outline=INK[name])
                label = f"{'△' if hollow else '▲'} {event.replace('_', ' ')} {frame}"
                draw.text((16 * s, caption_y), label, font=self.font("mono", 12 * s), fill=INK[name])
                caption_y += 16 * s
        axis_y = len(lanes) * lane_h * s
        for name in named:
            x = x_of(beats[name])
            draw.line((x, 0, x, axis_y), fill=INK["accent"], width=s)
            draw.text((x + 6 * s, axis_y + 6 * s), f"{name} {beats[name]}", font=self.font("sans", 13 * s),
                      fill=INK["accent"])
        second = max(1, round(loaded["rate"]))
        for frame in range(start, end, second):
            x = x_of(frame)
            draw.line((x, axis_y, x, axis_y + 6 * s), fill=INK["text3"], width=s)
            if all(abs(frame - beats[n]) > second // 2 for n in named):
                draw.text((x + 3 * s, axis_y + 8 * s), str(frame), font=self.font("mono", 12 * s), fill=INK["text3"])
        for frame in sampled_frames:
            x = x_of(frame)
            draw.line((x, axis_y - 8 * s, x, axis_y), fill=INK["text"], width=s)
        sheet.paste(plot.resize((right - left, bottom - top), self.Image.LANCZOS), (left, top))


def describe_check(item):
    kind = item["kind"]
    tolerance = item.get("tolerance_frames", 0)
    if kind == "not_legible_before":
        return f"not legible before {item['beat']} − {tolerance} f"
    if kind == "legible_by":
        return f"legible by {item['beat']} + {tolerance} f"
    if kind == "legible_hold":
        return f"legible for at least {item['min_frames']} f to the end"
    if kind == "peak_motion_near":
        return f"strongest motion within ±{tolerance} f of {item['beat']}"
    return item.get("text", kind)


def compact(value):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3g}"
    if isinstance(value, dict):
        return ", ".join(f"{key.replace('_', ' ')} {compact(item)}" for key, item in value.items())
    if isinstance(value, list):
        return ", ".join(compact(item) for item in value)
    return str(value)


# --------------------------------------------------------------------------- page


def page_data(loaded, primary, grid, envelope, disp, structure, stills, destination, storage_key):
    brief, rate = loaded["brief"], loaded["rate"]
    count = loaded["end"] - loaded["start"]
    motion_peak = max((v for view in loaded["takes"] if view["metrics"]
                       for v in view["metrics"]["curves"]["motion"] if v is not None), default=None)
    takes = []
    for view in loaded["takes"]:
        treatment, plan, metrics = view["treatment"], view["plan"], view["metrics"]
        components = []
        for compiled, use in zip(plan["provenance"]["components"], treatment["components"]):
            components.append({"index": compiled["index"], "use": compiled["use"], "params": compiled["params"],
                               "authored_params": use.get("params", {}), "claims": compiled.get("claims", []),
                               "qualities": compiled.get("qualities", {}), "from": compiled.get("from"),
                               "why": use.get("why")})
        entry = {"take": view["take"], "treatment": treatment["id"], "name": treatment["name"],
                 "intent": treatment["intent"], "mechanism": treatment.get("mechanism"),
                 "watch_for": treatment.get("watch_for"), "origin": treatment["origin"], "components": components,
                 "take_number": plan["take_number"], "sequence": plan["sequence"],
                 "package_sha256": view["authored"]["package_sha256"], "plan_sha256": spec.digest(plan),
                 "media": media_href(view["movie"], destination),
                 "media_identity": view["movie_id"],
                 "render": {"engine_version": view["render"]["engine_version"],
                            "editor_pid": view["render"]["editor_pid"]},
                 "observation": stills["observations"].get(view["take"], {}).get("path"),
                 "metrics": None}
        if metrics:
            entry["metrics"] = {
                "curves": {name: (None if metrics["curves"][name] is None else
                                  [None if v is None else round(v, 5) for v in metrics["curves"][name]])
                           for name in CURVES},
                "events": review_events(metrics, primary, loaded["beats"]),
                "relative": metrics["relative"], "restraint": metrics["restraint"],
                "protected": metrics["protected"], "ocr": {"available": metrics["ocr"]["available"],
                                                           "engine": metrics["ocr"].get("engine")},
                "scope": metrics["scope"]}
        takes.append(entry)
    return {
        "schema": SCHEMA, "notes_schema": NOTES_SCHEMA, "verdicts": list(VERDICTS),
        "viewing_modes": list(VIEWING_MODES), "storage_key": storage_key,
        "shot": brief["shot"], "pass": loaded["number"], "question": loaded["plan"]["question"],
        "intent": brief["intent"], "title_text": brief.get("title_text"), "protected": brief["protected"],
        "rate": {"numerator": rate.numerator, "denominator": rate.denominator},
        "start_frame": loaded["start"], "frame_count": count, "beats": loaded["beats"],
        "named_beats": beat_names(brief), "primary_beat": primary,
        "width": loaded["shared"]["width"], "height": loaded["shared"]["height"],
        "layout": grid["layout"] if grid else None,
        "has_reference_audio": loaded["audio"] is not None,
        "waveform": envelope, "motion_peak": motion_peak, "takes": takes,
        "dispersion": disp, "structure": structure,
        "links": {"grid": "grid.mp4", "contact_sheet": stills.get("contact_sheet"), "manifest": "board.json"},
        "creative_review": "unrecorded", "scope": BOARD_SCOPE,
    }


def script_json(value):
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_page(data):
    title = f"{data['shot']} · pass {data['pass']:02d} · review board"
    head, tail = PAGE.split("__DATA__")
    return head.replace("__TITLE__", html.escape(title)) + script_json(data) + tail


# --------------------------------------------------------------------------- build


def build_board(pass_dir, brief, output_dir, *, ffmpeg=None, ffprobe=None, takes=None, beat=None,
                near_duplicate=DEFAULT_NEAR_DUPLICATE, grid_width=GRID_WIDTH):
    destination = local_path(output_dir)
    parent = destination.parent.resolve(strict=True)
    local_path(parent)
    destination = parent / destination.name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a fresh board directory: {destination}")
    require(finite(near_duplicate) and near_duplicate > 0, "--near-duplicate must be a positive number")
    require(type(grid_width) is int and 64 <= grid_width <= 7680, "--grid-width must be an integer from 64 to 7680")
    loaded = load_pass(pass_dir, brief, takes=takes, output_dir=destination)
    named = beat_names(loaded["brief"])
    primary = beat if beat is not None else named[0]
    require(primary in named, f"--beat must name one of the brief's beats: {', '.join(named)}")
    require(not any(destination.is_relative_to(v["take_dir"]) for v in loaded["takes"]),
            "Keep the board outside the take directories")
    ffmpeg, ffprobe = resolve_tools(ffmpeg, ffprobe)
    features = ffmpeg_features(ffmpeg)
    tools = {name: run_tool(exe, ["-version"]).splitlines()[0] for name, exe in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe))}
    pil = load_pillow()
    fonts = find_fonts()
    tools.update(python=platform.python_version(), pillow=None)
    if pil:
        import PIL
        tools["pillow"] = PIL.__version__
    count = loaded["end"] - loaded["start"]

    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", suffix=".building", dir=parent))
    try:
        work = staging / "work"
        work.mkdir()
        movies = []
        for i, view in enumerate(loaded["takes"]):
            staged = work / f"take{i}.mp4"
            # Encode from private copies that are checked against the clip receipts.
            shutil.copyfile(view["movie"], staged)
            require_identity(view["movie_id"], file_identity(staged), f"{view['take']} review clip (staged)")
            movies.append(staged)
        grid_file, grid = build_grid(work, movies, loaded, ffmpeg, ffprobe, fonts, features, grid_width)
        envelope = audio_envelope(ffmpeg, movies[0], loaded["audio"], count, loaded["rate"])
        grid_file.rename(staging / "grid.mp4")
        grid.update(path="grid.mp4", **file_identity(staging / "grid.mp4"))

        stills = {"observations": {}}
        records = {"contact_sheet": None, "observations": {}}
        if pil is None:
            records["stills"] = {"status": "skipped", "reason": "Pillow is not installed; install Pillow to draw "
                                                                "the contact sheet and observation sheets"}
        else:
            drawer = Stills(pil, fonts, loaded)
            sheet = staging / "contact-sheet.png"
            info = drawer.contact_sheet(sheet, primary)
            records["contact_sheet"] = {"path": sheet.name, **file_identity(sheet), **info}
            stills["contact_sheet"] = sheet.name
            motion_scale = max((v for view in loaded["takes"] if view["metrics"]
                                for v in view["metrics"]["curves"]["motion"] if v is not None), default=None)
            for view in loaded["takes"]:
                target = staging / f"observation-{view['take']}.png"
                info = drawer.observation(target, view, motion_scale, primary)
                records["observations"][view["take"]] = {"path": target.name, **file_identity(target), **info}
                stills["observations"][view["take"]] = {"path": target.name}
            records["stills"] = {"status": "drawn", "fonts": font_record(fonts)}

        disp = dispersion(loaded["takes"], near_duplicate)
        structure = structural_divergence(loaded["takes"])
        storage_key = "ue-llm-toolkit.review-board/" + hashlib.sha256(spec.canonical(
            [loaded["plan_id"]["sha256"]] + [v["authored"]["package_sha256"] for v in loaded["takes"]]
        ).encode("utf-8")).hexdigest()[:20]
        data = page_data(loaded, primary, grid, envelope, disp, structure, stills, destination, storage_key)
        page = staging / "index.html"
        with page.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(render_page(data))
        shutil.rmtree(work)

        directory = destination
        manifest = {
            "schema": SCHEMA, "status": "built", "pass": loaded["number"], "shot": loaded["brief"]["shot"],
            "question": loaded["plan"]["question"],
            "inputs": {"pass_dir": Path(os.path.relpath(loaded["pass_dir"], directory)).as_posix()
                       if os.path.splitdrive(str(loaded["pass_dir"]))[0] == os.path.splitdrive(str(directory))[0]
                       else loaded["pass_dir"].as_posix(),
                       "brief": link(loaded["brief_path"], loaded["brief_id"], directory),
                       "brief_binding": "plan_brief_sha256" if loaded["brief_binding"] else "unbound",
                       "plan": link(loaded["plan_path"], loaded["plan_id"], directory),
                       "plans": link(loaded["plans_path"], loaded["plans_id"], directory),
                       "author": link(loaded["author_path"], loaded["author_id"], directory)},
            "display_rate": {"numerator": loaded["rate"].numerator, "denominator": loaded["rate"].denominator},
            "start_frame": loaded["start"], "end_frame_exclusive": loaded["end"], "beats": loaded["beats"],
            "primary_beat": primary, "picture": {k: loaded["shared"][k] for k in ("width", "height")},
            "stage": {"project_file": loaded["shared"]["project_file"], "map": loaded["shared"]["map"],
                      "preset": loaded["shared"]["preset"], "engine_version": loaded["shared"]["engine_version"]},
            "reference_audio": loaded["audio"],
            "takes": [{
                "take": v["take"], "treatment": v["treatment"]["id"], "name": v["treatment"]["name"],
                "take_number": v["plan"]["take_number"], "sequence": v["plan"]["sequence"],
                "package_sha256": v["authored"]["package_sha256"], "plan_sha256": spec.digest(v["plan"]),
                "treatment_sha256": v["plan"]["provenance"]["treatment_sha256"], "origin": v["treatment"]["origin"],
                "render_manifest": link(v["manifest"], v["manifest_id"], directory),
                "clip_receipt": link(v["receipt"], v["receipt_id"], directory),
                "clip": link(v["movie"], v["movie_id"], directory),
                "metrics": link(v["metrics_path"], v["metrics_id"], directory) if v["metrics"] else None,
                "measured": v["metrics"] is not None,
                "protected": ({c["id"]: c["status"] for c in v["metrics"]["protected"]} if v["metrics"] else None),
            } for v in loaded["takes"]],
            "omitted_takes": loaded["omitted"],
            "outputs": {"grid": grid, "contact_sheet": records["contact_sheet"],
                        "observations": records["observations"], "stills": records["stills"],
                        "index": {"path": page.name, **file_identity(page)},
                        "waveform": None if envelope is None else {
                            k: envelope[k] for k in ("bins_per_frame", "decoded_samples", "expected_samples", "source")}},
            "dispersion": disp, "structural_divergence": structure,
            "tools": tools, "creative_review": "unrecorded", "scope": BOARD_SCOPE,
        }
        write_new_json(staging / "board.json", manifest)
        staging.rename(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return destination / "board.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pass-dir", required=True, help="Pass directory (plan.json, plans.json, author.json, takes/)")
    parser.add_argument("--brief", required=True, help="Measured brief the pass compiled against")
    parser.add_argument("--output-dir", required=True, help="New board directory (an existing one is refused)")
    parser.add_argument("--take", action="append", help="Limit the board to this take (repeat); default: all takes")
    parser.add_argument("--beat", help="Primary beat for the contact sheet (default: the brief's first named beat)")
    parser.add_argument("--near-duplicate", type=float, default=DEFAULT_NEAR_DUPLICATE,
                        help=f"Descriptor RMS distance below which two takes are flagged (default {DEFAULT_NEAR_DUPLICATE})")
    parser.add_argument("--grid-width", type=int, default=GRID_WIDTH, help=f"Maximum grid width (default {GRID_WIDTH})")
    parser.add_argument("--ffmpeg", help="FFmpeg executable with libx264 (default: ffprobe's sibling, then PATH)")
    parser.add_argument("--ffprobe", help="FFprobe executable (default: --ffmpeg's sibling, then PATH)")
    args = parser.parse_args()
    try:
        print(build_board(args.pass_dir, args.brief, args.output_dir, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe,
                          takes=args.take, beat=args.beat, near_duplicate=args.near_duplicate,
                          grid_width=args.grid_width))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError) as error:
        parser.exit(1, f"{error}\n")


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; media-src 'self' file: blob:; img-src 'self' file: data: blob:; connect-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="data:,">
<title>__TITLE__</title>
<style>
:root{color-scheme:dark;
  --bg:#0e0e0f;--bg-2:#121213;--panel:#171718;--panel-2:#1e1e20;--hair:#252527;--hair-2:#333336;
  --text:#ebe8e3;--text-2:#aaa69f;--text-3:#7a7772;--text-4:#55534f;
  --accent:#e3a857;--accent-soft:rgba(227,168,87,.13);
  --pass:#93c29a;--fail:#e27d66;--unm:#8e8b86;
  --motion:#e6e2da;--lock:#86acd0;--readable:#a6d49f;--luma:#b39ad6;
  --sans:"Inter","Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,"Helvetica Neue",Arial,sans-serif;
  --mono:"Cascadia Mono","JetBrains Mono","SF Mono",Menlo,Consolas,ui-monospace,monospace;
  --label:184px;--gutter:24px}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text)}
body{font:13px/1.5 var(--sans);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
button,input,textarea{font:inherit;color:inherit}
button{cursor:pointer}
:focus-visible{outline:1px solid var(--accent);outline-offset:2px}
::selection{background:rgba(227,168,87,.32)}
.mono,.num{font-family:var(--mono);font-variant-numeric:tabular-nums}
.eyebrow,.pane-r h2,.sub{font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--text-3);font-weight:500}
[hidden]{display:none!important}

.app{display:grid;grid-template-columns:minmax(0,1fr) 456px;height:100vh}
.pane-l{display:flex;flex-direction:column;min-width:0;min-height:0;border-right:1px solid var(--hair)}
.pane-r{overflow-y:auto;min-height:0;background:var(--bg-2);scrollbar-color:var(--hair-2) transparent;scrollbar-width:thin}

.mast{display:flex;align-items:flex-end;justify-content:space-between;gap:28px;padding:18px var(--gutter) 14px;border-bottom:1px solid var(--hair)}
.mast h1{margin:3px 0 0;font-size:22px;line-height:1.2;font-weight:600;letter-spacing:-.012em}
.mast .q{margin:5px 0 0;color:var(--text-2);max-width:78ch;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.facts{display:flex;gap:22px;margin:0;flex:none}
.facts>div{display:flex;flex-direction:column;align-items:flex-end;gap:2px}
.facts dt{font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--text-3)}
.facts dd{margin:0;font-family:var(--mono);font-size:12.5px;white-space:nowrap}
.status{display:inline-flex;align-items:center;gap:7px;border:1px solid var(--hair-2);border-radius:999px;padding:3px 11px 3px 9px;color:var(--text-2);font-size:11.5px;white-space:nowrap}
.status i{width:6px;height:6px;border-radius:50%;border:1px solid var(--text-3)}

.stage-wrap{flex:1 1 auto;min-height:200px;display:flex;align-items:center;justify-content:center;padding:14px var(--gutter);position:relative}
.stage{display:grid;gap:8px;--caption-h:26px}
.tile{position:relative;background:#000;overflow:hidden;border-radius:2px;outline:1px solid transparent;outline-offset:2px;transition:outline-color .18s ease;cursor:pointer}
.tile video{display:block;width:100%;height:calc(100% - var(--caption-h));object-fit:contain;background:#000}
.tile .cap{display:flex;align-items:center;gap:8px;padding:0 7px;height:var(--caption-h);background:var(--panel);white-space:nowrap}
.cap .id{font-family:var(--mono);font-size:11.5px;color:var(--text-2);flex:none}
.cap .nm{font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis}
.tile.audible{outline-color:rgba(227,168,87,.75)}
.tile .err{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:18px;text-align:center;color:var(--fail);font-size:12px;background:#0b0b0b}
.stage.focus .tile:not(.focused){display:none}
.loading{position:absolute;inset:auto 0 18px 0;text-align:center;color:var(--text-3);font-size:11.5px}

.transport{display:flex;align-items:center;gap:8px 14px;padding:9px var(--gutter);border-top:1px solid var(--hair);border-bottom:1px solid var(--hair);background:var(--bg-2);flex-wrap:wrap}
.btns{display:flex;align-items:center;gap:2px}
.ib{width:32px;height:30px;display:grid;place-items:center;border:0;border-radius:6px;background:transparent;color:var(--text-2)}
.ib:hover{background:var(--panel-2);color:var(--text)}
.ib.play{width:40px;background:var(--text);color:var(--bg);margin:0 4px}
.ib.play:hover{background:#fff;color:var(--bg)}
.ib:disabled{opacity:.45;cursor:default}
.ib svg{width:14px;height:14px;fill:currentColor}
.scrubber{width:100%;accent-color:var(--accent);margin:0}
.readout{display:flex;align-items:baseline;gap:14px;font-family:var(--mono);font-variant-numeric:tabular-nums;min-width:0}
.readout .f{font-size:26px;line-height:1;font-weight:500;letter-spacing:-.03em}
.readout .of{color:var(--text-3);font-size:12px;margin-left:-8px}
.readout .tc{color:var(--text-2);font-size:13px}
.readout .rel{font-family:var(--sans);font-size:12.5px;color:var(--text-3);white-space:nowrap}
.readout .rel.on{color:var(--accent)}
.seg{display:inline-flex;border:1px solid var(--hair-2);border-radius:6px;overflow:hidden;flex:none}
.seg button{border:0;background:transparent;padding:4px 9px;color:var(--text-3);font-size:12px;line-height:20px}
.seg button+button{border-left:1px solid var(--hair-2)}
.seg button:hover{color:var(--text)}
.seg button[aria-pressed=true]{background:var(--panel-2);color:var(--text)}
.tgroup{display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--text-3);white-space:nowrap}
.io-readout{font-family:var(--mono);font-size:11.5px;color:var(--text-2)}
.spacer{flex:1}

.curvebar{display:flex;align-items:center;gap:14px;padding:10px var(--gutter) 0;font-size:11.5px;color:var(--text-3)}
.curvebar .chips{display:flex;gap:6px}
.cchip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--hair-2);border-radius:999px;padding:2px 10px 2px 8px;background:transparent;color:var(--text-2);font-size:11.5px}
.cchip i{width:8px;height:8px;border-radius:2px;background:var(--c)}
.cchip[aria-pressed=false]{color:var(--text-4);border-color:var(--hair)}
.cchip[aria-pressed=false] i{background:transparent;outline:1px solid var(--text-4)}
.timeline{position:relative;padding:8px var(--gutter) 16px;user-select:none;touch-action:none}
.tl-row{display:grid;grid-template-columns:var(--label) minmax(0,1fr)}
.tl-label{padding-right:14px;border-right:1px solid var(--hair);display:flex;flex-direction:column;justify-content:center;min-width:0;font-size:11.5px;color:var(--text-3);white-space:nowrap;overflow:hidden}
.tl-track{position:relative;cursor:ew-resize;min-width:0}
.tl-ruler{height:30px}.tl-wave{height:40px;border-top:1px solid var(--hair)}.tl-lane{height:46px;border-top:1px solid var(--hair)}
.tl-row svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.tick{stroke:var(--text-4);vector-effect:non-scaling-stroke;stroke-width:1}
.tick.major{stroke:var(--text-3)}
.rlabel{position:absolute;top:2px;transform:translateX(3px);font-family:var(--mono);font-size:10px;color:var(--text-3)}
.wave-peak{fill:rgba(235,232,227,.17)}.wave-rms{fill:rgba(235,232,227,.42)}
.lane-label{cursor:pointer;gap:2px;background:none;border:0;border-right:1px solid var(--hair);padding-left:0;align-items:flex-start}
.lane-label .t{color:var(--text-2);overflow:hidden;text-overflow:ellipsis}
.lane-label .t b{font-family:var(--mono);font-weight:400;color:var(--text);margin-right:7px}
.lane-label:hover .t{color:var(--text)}
.dots{display:flex;gap:4px}
.dots i{width:7px;height:7px;border-radius:50%;border:1px solid var(--text-4)}
.dots i.pass{background:var(--pass);border-color:var(--pass)}.dots i.fail{background:var(--fail);border-color:var(--fail)}
.dots i.unmeasured{border-color:var(--unm)}.dots i.na{border-style:dashed}
.c-motion{fill:none;stroke:var(--motion)}.c-motion.area{fill:rgba(230,226,218,.12);stroke:none}.c-lock{fill:none;stroke:var(--lock)}
.c-readable{fill:none;stroke:var(--readable)}.c-luma{fill:none;stroke:var(--luma);stroke-dasharray:3 2}
.curve{vector-effect:non-scaling-stroke;stroke-width:1.25;stroke-linejoin:round}
.timeline.hide-motion .c-motion,.timeline.hide-lock .c-lock,.timeline.hide-readable .c-readable,.timeline.hide-luma .c-luma{display:none}
.timeline.hide-motion .ev-hit,.timeline.hide-lock .ev-lock,.timeline.hide-readable .ev-readable,.timeline.hide-readable .ev-first_readable{display:none}
.lane-note{position:absolute;left:10px;top:50%;transform:translateY(-50%);font-size:11.5px;color:var(--text-4);font-style:italic;pointer-events:none}
.ev{position:absolute;bottom:0;height:100%;width:0;pointer-events:none}
.ev::before{content:"";position:absolute;bottom:0;left:-.5px;width:1px;height:9px;background:var(--c)}
.ev span{position:absolute;bottom:9px;left:-4px;font:600 9px/1 var(--mono);color:var(--c)}
.tl-overlay{position:absolute;top:8px;bottom:16px;left:calc(var(--gutter) + var(--label));right:var(--gutter);pointer-events:none}
.beat{position:absolute;top:0;bottom:0;width:1px;background:var(--accent);opacity:.8}
.beat span{position:absolute;top:1px;left:5px;font-size:10.5px;color:var(--accent);white-space:nowrap;background:var(--bg);padding:0 4px;line-height:15px}
.io{position:absolute;top:0;bottom:0;background:rgba(235,232,227,.045);border-left:1px solid var(--text-3);border-right:1px solid var(--text-3)}
.playhead{position:absolute;top:0;bottom:0;width:1px;margin-left:-.5px;background:var(--text);will-change:left}
.playhead::before{content:"";position:absolute;top:-1px;left:-4.5px;border-left:5px solid transparent;border-right:5px solid transparent;border-top:6px solid var(--text)}

.pane-r section{padding:22px var(--gutter);border-bottom:1px solid var(--hair)}
.pane-r h2{margin:0 0 12px;display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.pane-r h2 a,.pane-r h2 .aside{font-size:11.5px;letter-spacing:0;text-transform:none;color:var(--text-3)}
a{color:var(--text-2);text-decoration:none;border-bottom:1px solid var(--hair-2)}
a:hover{color:var(--text);border-color:var(--text-3)}
.lede{margin:0;color:var(--text);font-size:14px;line-height:1.55}
.beatline{margin:12px 0 0;display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--text-3)}
.beatline b{font-weight:500;color:var(--accent)}
.plist{list-style:none;margin:14px 0 0;padding:0;display:grid;gap:9px}
.plist li{display:grid;grid-template-columns:110px 1fr;gap:1px 12px;font-size:12.5px}
.plist .pid{font-family:var(--mono);font-size:11.5px;color:var(--text-2);padding-top:1px}
.plist .pd{color:var(--text)}.plist .pw{grid-column:2;color:var(--text-3);font-size:12px}
.warn{border-left:2px solid var(--fail);padding:6px 0 6px 12px;margin:0 0 12px;color:var(--text);font-size:12.5px}
.muted{color:var(--text-3);font-size:12.5px;margin:0}
table.disp{border-collapse:collapse;font-family:var(--mono);font-size:11.5px;margin:4px 0 10px}
table.disp th{font-weight:400;color:var(--text-3);padding:4px 8px;text-align:center}
table.disp td{width:58px;height:30px;text-align:center;color:var(--text-2);border:1px solid var(--bg-2);background:rgba(235,232,227,var(--a))}
table.disp td.self{background:transparent;color:var(--text-4)}
table.disp td.near{outline:1px solid var(--fail);outline-offset:-2px;color:var(--fail)}
.srows{display:grid;gap:4px;font-size:12px;color:var(--text-2)}
.srows .mono{color:var(--text-3)}

.card{background:var(--panel);border:1px solid var(--hair);border-radius:8px;padding:16px 16px 14px;margin-bottom:14px;scroll-margin-top:12px}
.card.audible{border-color:rgba(227,168,87,.45)}
.card-head{display:flex;align-items:baseline;gap:10px}
.card-head .id{font-family:var(--mono);font-size:12px;color:var(--text-3)}
.card-head h3{margin:0;font-size:16px;font-weight:600;letter-spacing:-.008em}
.card-head .meta{margin-left:auto;font-size:11px;color:var(--text-3);white-space:nowrap}
.flag{display:inline-block;margin:8px 0 0;font-size:11px;color:var(--fail);border:1px solid rgba(226,125,102,.5);border-radius:4px;padding:1px 7px}
.card .intent{margin:9px 0 10px;font-size:13.5px;line-height:1.55}
.kv{display:grid;grid-template-columns:78px 1fr;gap:5px 12px;margin:0;font-size:12.5px}
.kv dt{color:var(--text-3)}.kv dd{margin:0;color:var(--text-2)}
.sub{margin:16px 0 8px;display:flex;justify-content:space-between;gap:10px}
.sub span{letter-spacing:0;text-transform:none;font-size:11.5px}
.comp{display:grid;grid-template-columns:16px 1fr;gap:3px 8px;margin-bottom:9px}
.comp .ix{font-family:var(--mono);font-size:11.5px;color:var(--text-3);padding-top:1px}
.comp .use{font-family:var(--mono);font-size:12px}
.comp .ql{color:var(--text-3);font-size:11.5px;margin-left:8px}
.comp .pr{grid-column:2;display:flex;flex-wrap:wrap;gap:0 12px;min-width:0;font-family:var(--mono);font-size:11px;color:var(--text-2);line-height:1.65}
.pr span{white-space:nowrap}.pr b{font-weight:400;color:var(--text-3);margin-right:4px}
.comp>div{min-width:0}
.comp .from{grid-column:2;font-size:11.5px;color:var(--text-3)}
.events{display:flex;flex-wrap:wrap;gap:4px 16px;font-family:var(--mono);font-size:12px;color:var(--text)}
.events b{font-family:var(--sans);font-weight:400;color:var(--text-3);margin-right:5px;font-size:11.5px}
.checks{list-style:none;margin:10px 0 0;padding:0;display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;align-items:baseline;font-size:12.5px}
.checks li{display:contents}
.checks .d{margin-top:6px}.checks .chip{margin-top:6px}
.checks .d{color:var(--text-2)}.checks .d b{font-family:var(--mono);font-weight:400;color:var(--text);margin-right:6px;font-size:11.5px}
.checks .o{grid-column:2;font-family:var(--mono);font-size:11px;color:var(--text-3)}
.chip{justify-self:start;display:inline-block;font-size:9.5px;letter-spacing:.08em;text-transform:uppercase;padding:1px 6px;border-radius:3px;border:1px solid currentColor;font-weight:600;line-height:15px;white-space:nowrap}
.chip.pass{color:var(--pass)}.chip.fail{color:var(--fail)}.chip.unmeasured{color:var(--unm)}
.chip.na{color:var(--text-4);border-style:dashed;font-weight:500}.chip.note{color:var(--text-3);font-weight:500}
details.prov{margin-top:12px}
details.prov summary{cursor:pointer;color:var(--text-3);font-size:11.5px;list-style:none}
details.prov summary::before{content:"+ ";font-family:var(--mono)}
details.prov[open] summary::before{content:"− "}
details.prov dl{grid-template-columns:78px 1fr;margin-top:8px}
details.prov dd{font-family:var(--mono);font-size:11px;word-break:break-all}
.direction{margin-top:16px;padding-top:14px;border-top:1px solid var(--hair)}
.verdict{display:grid;grid-template-columns:repeat(4,1fr);border:1px solid var(--hair-2);border-radius:6px;overflow:hidden;margin-bottom:12px}
.verdict label{position:relative;padding:6px 0;color:var(--text-3);font-size:12px;text-align:center;cursor:pointer}
.verdict label+label{border-left:1px solid var(--hair-2)}
.verdict label:hover{color:var(--text)}
.verdict label:has(:focus-visible){outline:1px solid var(--accent);outline-offset:-2px}
.verdict input{position:absolute;opacity:0;width:1px;height:1px}
.verdict label:has(:checked){background:var(--panel-2);color:var(--text)}
.verdict label:has(:checked)[data-v=keep]{color:var(--pass);background:rgba(147,194,154,.10)}
.verdict label:has(:checked)[data-v=develop]{color:var(--accent);background:var(--accent-soft)}
.verdict label:has(:checked)[data-v=drop]{color:var(--fail);background:rgba(226,125,102,.10)}
label.f{display:block;margin-bottom:10px}
label.f>span{display:block;font-size:11.5px;color:var(--text-3);margin-bottom:4px}
textarea,input[type=text]{width:100%;background:var(--bg);border:1px solid var(--hair-2);border-radius:6px;padding:8px 10px;color:var(--text);line-height:1.45}
textarea{resize:vertical;min-height:54px}
textarea::placeholder,input::placeholder{color:var(--text-4)}
textarea:focus,input[type=text]:focus{outline:none;border-color:var(--text-3)}
.keep{display:grid;gap:3px;margin-bottom:10px}
.keep label,.modes label,.combine label{display:flex;align-items:center;gap:8px;font-size:12.5px;color:var(--text-2)}
.keep code,.combine code{font-family:var(--mono);font-size:11.5px;color:var(--text)}
input[type=checkbox]{accent-color:var(--accent);margin:0}
.combine{display:grid;gap:10px;margin:4px 0 12px}
.combine .row{display:grid;gap:5px}
.modes{display:grid;gap:5px;margin:2px 0 12px}
.modes .seen{font-size:9.5px;letter-spacing:.1em;text-transform:uppercase;color:var(--accent);margin-left:2px}
.actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px}
.btn{border:1px solid var(--hair-2);background:var(--panel-2);border-radius:6px;padding:7px 14px;color:var(--text);font-size:12.5px}
.btn:hover{border-color:var(--text-3)}
.btn.primary{background:var(--text);color:var(--bg);border-color:var(--text);font-weight:600}
.btn.quiet{background:transparent;color:var(--text-3)}
.linkish{border:0;background:none;padding:0;font-size:11.5px;letter-spacing:0;text-transform:none;color:var(--text-3);border-bottom:1px solid var(--hair-2)}
.linkish:hover{color:var(--text)}
.errors{list-style:none;margin:12px 0 0;padding:0;color:var(--fail);font-size:12.5px;display:grid;gap:4px}
pre.preview{margin:12px 0 0;max-height:300px;overflow:auto;background:var(--bg);border:1px solid var(--hair);border-radius:6px;padding:10px 12px;font:11px/1.55 var(--mono);color:var(--text-2)}
footer.scope{padding:20px var(--gutter) 28px;color:var(--text-3);font-size:11.5px;line-height:1.6}
footer.scope p{margin:0 0 8px}

.tip{position:fixed;z-index:30;pointer-events:none;background:var(--panel-2);border:1px solid var(--hair-2);border-radius:6px;padding:6px 9px;font:11px/1.55 var(--mono);color:var(--text-2);white-space:pre;box-shadow:0 6px 18px rgba(0,0,0,.4)}
.toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);background:var(--text);color:var(--bg);border-radius:6px;padding:7px 14px;font-size:12.5px;font-weight:500;z-index:40;opacity:0;transition:opacity .2s}
.toast.on{opacity:1}
.help{position:fixed;inset:0;z-index:50;background:rgba(8,8,9,.72);display:flex;align-items:center;justify-content:center}
.help .box{background:var(--panel);border:1px solid var(--hair-2);border-radius:10px;padding:22px 26px;min-width:440px;box-shadow:0 20px 60px rgba(0,0,0,.5)}
.help h3{margin:0 0 14px;font-size:14px;font-weight:600}
.help dl{display:grid;grid-template-columns:150px 1fr;gap:7px 16px;margin:0;font-size:12.5px}
.help dt{font-family:var(--mono);color:var(--text)}.help dd{margin:0;color:var(--text-2)}
kbd{font-family:var(--mono);font-size:11px;border:1px solid var(--hair-2);border-bottom-width:2px;border-radius:4px;padding:0 5px;color:var(--text-2)}

@media (max-width:1279px){
  .app{display:block;height:auto}
  .pane-l{border-right:0;min-height:auto}
  .stage-wrap{height:min(62vh,720px)}
  .pane-r{overflow:visible}
}
</style>
</head>
<body>
<noscript><p style="padding:24px">This review board needs JavaScript. It runs locally and makes no network requests.</p></noscript>
<div class="app" id="app"></div>
<div class="tip" id="tip" hidden></div>
<div class="toast" id="toast" role="status" aria-live="polite"></div>
<script type="application/json" id="board-data">__DATA__</script>
<script id="board-logic">
var BoardLogic = (function () {
  'use strict';
  function pad(value, width) {
    var s = String(Math.abs(value));
    while (s.length < width) s = '0' + s;
    return (value < 0 ? '-' : '') + s;
  }
  function timecode(frame, nominal) {
    var f = Math.abs(frame), ff = f % nominal, total = Math.floor(f / nominal);
    return (frame < 0 ? '−' : '') + [Math.floor(total / 3600), Math.floor(total / 60) % 60, total % 60, ff]
      .map(function (x) { return pad(x, 2); }).join(':');
  }
  function signed(n) { return n === 0 ? '±0' : (n > 0 ? '+' : '−') + Math.abs(n); }
  function nearestBeat(frame, beats, named) {
    var best = null;
    named.forEach(function (name) {
      var d = frame - beats[name];
      if (best === null || Math.abs(d) < Math.abs(best.offset)) best = {name: name, frame: beats[name], offset: d};
    });
    return best;
  }
  function lines(text) {
    return String(text == null ? '' : text).split(/\r?\n/).map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
  }
  function isText(value, limit) { return typeof value === 'string' && value.trim().length > 0 && Array.from(value).length <= limit; }

  function confirmedModes(saved, modes) {
    return Object.fromEntries(modes.map(function (mode) {
      return [mode, !!(saved.touched && saved.touched[mode] === true && saved.modes && saved.modes[mode] === true)];
    }));
  }

  function followerRate(drift, fps, speed) {
    var gapFrames = drift * fps;
    if (Math.abs(gapFrames) > 1.5) return null;
    if (Math.abs(gapFrames) < 0.2) return speed;
    return speed * (1 - Math.max(-0.15, Math.min(0.15, gapFrames * 0.16)));
  }

  function fitGrid(count, width, height, aspect, gap, caption) {
    var best = {columns: 1, width: 0};
    for (var cols = 1; cols <= count; cols++) {
      var rows = Math.ceil(count / cols);
      var tile = Math.floor(Math.min((width - gap * (cols - 1)) / cols,
        ((height - gap * (rows - 1)) / rows - caption) * aspect));
      if (tile > best.width) best = {columns: cols, width: tile};
    }
    best.width = Math.max(40, best.width);
    return best;
  }

  function validateNotes(D, notes) {
    var errors = [], components = {};
    D.takes.forEach(function (t) { components[t.take] = t.components.length; });
    var top = ['schema', 'pass', 'recorded_by', 'takes', 'viewing', 'next', 'recorded_at'];
    Object.keys(notes).forEach(function (k) { if (top.indexOf(k) < 0) errors.push('Unknown notes field ' + k); });
    if (notes.schema !== D.notes_schema) errors.push('Notes schema must be ' + D.notes_schema);
    if (notes.pass !== D.pass) errors.push('Notes must be for pass ' + D.pass);
    var who = notes.recorded_by || {};
    if (Object.keys(who).sort().join() !== 'name,type') errors.push('recorded_by needs exactly type and name');
    if (who.type !== 'human' && who.type !== 'agent') errors.push('recorded_by.type must be human or agent');
    if (!isText(who.name, 120)) errors.push('Enter the reviewer name (at most 120 characters).');
    if ('recorded_at' in notes && !isText(notes.recorded_at, 64)) errors.push('recorded_at must be text');
    if ('viewing' in notes) {
      var v = notes.viewing || {};
      Object.keys(v).forEach(function (k) { if (k !== 'modes' && k !== 'display') errors.push('Unknown viewing field ' + k); });
      if (!Array.isArray(v.modes) || v.modes.some(function (m) { return D.viewing_modes.indexOf(m) < 0; })
          || new Set(v.modes).size !== v.modes.length) errors.push('Viewing modes must be distinct known modes');
      if ('display' in v && !isText(v.display, 300)) errors.push('Display must be text (at most 300 characters)');
    }
    var takes = notes.takes;
    if (!takes || typeof takes !== 'object' || !Object.keys(takes).length) errors.push('Record at least one take');
    else Object.keys(takes).forEach(function (take) {
      var e = takes[take];
      if (!(take in components)) { errors.push('Unknown take ' + take); return; }
      Object.keys(e).forEach(function (k) {
        if (['verdict', 'strengths', 'problems', 'keep_components', 'notes'].indexOf(k) < 0) errors.push(take + ': unknown field ' + k);
      });
      if (D.verdicts.indexOf(e.verdict) < 0) errors.push(take + ': choose a verdict');
      ['strengths', 'problems'].forEach(function (field) {
        if (field in e && (!Array.isArray(e[field]) || e[field].some(function (s) { return !isText(s, 2000); })))
          errors.push(take + ': ' + field + ' must be nonempty lines');
      });
      if ('keep_components' in e && (!Array.isArray(e.keep_components) || new Set(e.keep_components).size !== e.keep_components.length
          || e.keep_components.some(function (i) { return !Number.isInteger(i) || i < 0 || i >= components[take]; })))
        errors.push(take + ': keep_components must index its components');
      if ('notes' in e && (typeof e.notes !== 'string' || Array.from(e.notes).length > 8000)) errors.push(take + ': notes must be text');
    });
    if ('next' in notes) {
      var n = notes.next || {};
      Object.keys(n).forEach(function (k) { if (k !== 'request' && k !== 'combine') errors.push('Unknown next field ' + k); });
      if (!isText(n.request, 4000)) errors.push('Describe what the next pass should try.');
      (n.combine || []).forEach(function (c) {
        if (Object.keys(c).sort().join() !== 'component,take,why') errors.push('combine entries need take, component and why');
        if (!(c.take in components) || !Number.isInteger(c.component) || c.component < 0 || c.component >= components[c.take])
          errors.push('combine names an unknown take or component');
        if (!isText(c.why, 2000)) errors.push('Say why ' + c.take + ' component ' + c.component + ' should carry forward, or untick it.');
      });
    }
    return errors;
  }

  function buildNotes(D, state, recordedAt) {
    state = state || {};
    var notes = {schema: D.notes_schema, pass: D.pass,
                 recorded_by: {type: 'human', name: String(state.reviewer || '').trim()}};
    if (recordedAt) notes.recorded_at = recordedAt;
    var modes = D.viewing_modes.filter(function (m) { return state.modes && state.modes[m] === true; });
    notes.viewing = {modes: modes};
    var display = String(state.display || '').trim();
    if (display) notes.viewing.display = display;
    notes.takes = {};
    D.takes.forEach(function (t) {
      var s = (state.takes && state.takes[t.take]) || {};
      var keep = (Array.isArray(s.keep) ? s.keep : []).filter(function (i) {
        return Number.isInteger(i) && i >= 0 && i < t.components.length;
      });
      keep = Array.from(new Set(keep)).sort(function (a, b) { return a - b; });
      var entry = {verdict: D.verdicts.indexOf(s.verdict) >= 0 ? s.verdict : 'undecided',
                   strengths: lines(s.strengths), problems: lines(s.problems), keep_components: keep};
      var text = String(s.notes || '').trim();
      if (text) entry.notes = text;
      notes.takes[t.take] = entry;
    });
    var next = state.next || {}, request = String(next.request || '').trim(), combine = [];
    D.takes.forEach(function (t) {
      notes.takes[t.take].keep_components.forEach(function (i) {
        var row = (next.combine && next.combine[t.take + ':' + i]) || {};
        if (row.include !== true) return;
        combine.push({take: t.take, component: i, why: String(row.why || '').trim()});
      });
    });
    if (request || combine.length) notes.next = {request: request, combine: combine};
    return {notes: notes, errors: validateNotes(D, notes)};
  }
  return {pad: pad, timecode: timecode, signed: signed, nearestBeat: nearestBeat, lines: lines,
          confirmedModes: confirmedModes, followerRate: followerRate, fitGrid: fitGrid,
          buildNotes: buildNotes, validateNotes: validateNotes};
})();
</script>
<script id="board-ui">
(function () {
'use strict';
var D = JSON.parse(document.getElementById('board-data').textContent);
var L = BoardLogic;
var FPS = D.rate.numerator / D.rate.denominator;
var NOMINAL = Math.max(1, Math.round(FPS));
var START = D.start_frame, COUNT = D.frame_count, END = START + COUNT - 1;
var TAKES = D.takes, NAMED = D.named_beats, BEATS = D.beats;
var MACHINE = D.protected.filter(function (p) { return p.kind !== 'note'; });
var HAS_AUDIO = D.has_reference_audio === true;
var P = {frame: START, playing: false, dir: 1, speed: 1, loop: false, inF: null, outF: null, audio: 0, sound: HAS_AUDIO, focus: -1};
var ICON = {
  play: 'M4 2.5v11l9-5.5z', pause: 'M3.5 2.5h3v11h-3zM9.5 2.5h3v11h-3z', prev: 'M11 3v10L4 8zM3 3h1.6v10H3z',
  next: 'M5 3v10l7-5zM11.4 3H13v10h-1.4z', start: 'M3 3h1.6v10H3zM13 3v10L5.5 8z', end: 'M12.4 3H14v10h-1.4zM3 3v10l7.5-5z',
  loop: 'M4 5h7l-2-2 1-1 4 3.5L10 9 9 8l2-2H4.5A1.5 1.5 0 0 0 3 7.5V9H1.5V7.5A2.5 2.5 0 0 1 4 5zm8 6H5l2 2-1 1-4-3.5L6 7l1 1-2 2h6.5A1.5 1.5 0 0 0 13 8.5V7h1.5v1.5A2.5 2.5 0 0 1 12 11z',
  sound: 'M2 6h3l4-3v10l-4-3H2zM11 5.2a4 4 0 0 1 0 5.6l-1-1a2.6 2.6 0 0 0 0-3.6zM12.8 3.4a6.5 6.5 0 0 1 0 9.2l-1-1a5 5 0 0 0 0-7.2z',
  mute: 'M2 6h3l4-3v10l-4-3H2zM10.5 6l1 -1L13 6.5 14.5 5l1 1L14 7.5 15.5 9l-1 1L13 8.5 11.5 10l-1-1L12 7.5z'
};

function h(tag, attrs) {
  var el = document.createElement(tag);
  if (attrs) Object.keys(attrs).forEach(function (k) {
    var v = attrs[k];
    if (v == null || v === false) return;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k === 'style') el.style.cssText = v;
    else if (k.slice(0, 2) === 'on') el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : v);
  });
  for (var i = 2; i < arguments.length; i++) append(el, arguments[i]);
  return el;
}
function append(el, kid) {
  if (kid == null || kid === false) return;
  if (Array.isArray(kid)) { kid.forEach(function (k) { append(el, k); }); return; }
  el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
}
function sv(tag, attrs) {
  var el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  Object.keys(attrs || {}).forEach(function (k) { el.setAttribute(k, attrs[k]); });
  for (var i = 2; i < arguments.length; i++) if (arguments[i]) el.append(arguments[i]);
  return el;
}
function icon(name) { return sv('svg', {viewBox: '0 0 16 16', 'aria-hidden': 'true'}, sv('path', {d: ICON[name]})); }
function clampF(f) { return Math.max(START, Math.min(END, Math.round(f))); }
function tOf(f) { return (f - START + 0.5) / FPS; }
function fOf(t) { return clampF(START + Math.floor(t * FPS + 1e-4)); }
function pct(f) { return ((f - START + 0.5) / COUNT) * 100; }
function fmt(v, digits) { return v == null ? '—' : (typeof v === 'number' ? (Number.isInteger(v) ? String(v) : v.toFixed(digits == null ? 3 : digits)) : JSON.stringify(v)); }
function pad2(n) { return L.pad(n, 2); }
function phrase(v) {
  if (v == null) return '—';
  if (Array.isArray(v)) return v.map(phrase).join(', ');
  if (typeof v === 'object') return Object.keys(v).map(function (k) { return k.replace(/_/g, ' ') + ' ' + phrase(v[k]); }).join(', ');
  return typeof v === 'string' ? v : fmt(v);
}
function digits() { return Math.max(3, String(Math.abs(END)).length); }
function toast(text) {
  var el = document.getElementById('toast'); el.textContent = text; el.classList.add('on');
  clearTimeout(toast.timer); toast.timer = setTimeout(function () { el.classList.remove('on'); }, 1800);
}

/* ---------------- persistent direction state ---------------- */
var S = (function () {
  var base = {reviewer: '', display: '', modes: {}, touched: {}, takes: {}, next: {request: '', combine: {}}};
  try {
    var saved = JSON.parse(localStorage.getItem(D.storage_key) || 'null');
    if (saved && typeof saved === 'object') Object.keys(base).forEach(function (k) { if (saved[k] != null) base[k] = saved[k]; });
  } catch (e) { /* storage unavailable: the form still works for this visit */ }
  base.modes = L.confirmedModes(base, D.viewing_modes);
  TAKES.forEach(function (t) { base.takes[t.take] = base.takes[t.take] || {verdict: 'undecided', strengths: '', problems: '', keep: [], notes: ''}; });
  if (!base.display) base.display = autoDisplay();
  return base;
})();
function save() { try { localStorage.setItem(D.storage_key, JSON.stringify(S)); } catch (e) { /* ignore */ } }
function autoDisplay() {
  var ua = navigator.userAgentData && navigator.userAgentData.brands
    ? navigator.userAgentData.brands.filter(function (b) { return !/Not/.test(b.brand); }).map(function (b) { return b.brand + ' ' + b.version; }).slice(-1)[0]
    : navigator.userAgent.replace(/^.*\) /, '').split(' ').slice(-1)[0];
  return screen.width + '×' + screen.height + ' @' + (window.devicePixelRatio || 1) + 'x, ' + (ua || 'browser')
    + (location.protocol === 'file:' ? ', local file' : '');
}
var seen = {}, modeHints = {};
function observe(mode) {
  if (seen[mode]) return;
  seen[mode] = true;
  if (modeHints[mode]) modeHints[mode].hidden = false;
}

/* ---------------- layout ---------------- */
var app = document.getElementById('app');
var left = h('div', {class: 'pane-l'}), right = h('div', {class: 'pane-r'});
app.append(left, right);

var beatText = NAMED.map(function (n) { return n + ' ' + BEATS[n]; }).join(' · ');
left.append(h('header', {class: 'mast'},
  h('div', null,
    h('div', {class: 'eyebrow', text: 'Treatment exploration · pass ' + pad2(D.pass) + ' · ' + TAKES.length + ' takes'}),
    h('h1', {text: D.shot}),
    h('p', {class: 'q', text: D.question, title: D.question})),
  h('dl', {class: 'facts'},
    h('div', null, h('dt', {text: 'Range'}), h('dd', {text: START + '–' + END + ' · ' + COUNT + ' f'})),
    h('div', null, h('dt', {text: 'Rate'}), h('dd', {text: (D.rate.denominator === 1 ? D.rate.numerator : FPS.toFixed(3)) + ' fps'})),
    h('div', null, h('dt', {text: 'Beats'}), h('dd', {text: beatText || '—'})),
    h('div', null, h('dt', {text: 'Review'}), h('dd', null, h('span', {class: 'status', title: 'No creative verdict is recorded until a person exports and files direction.'}, h('i'), 'creative review unrecorded'))))));

/* stage */
var stageWrap = h('div', {class: 'stage-wrap'});
var stage = h('div', {class: 'stage'});
var loading = h('div', {class: 'loading', role: 'status', text: 'Loading clips…'});
stageWrap.append(stage, loading);
left.append(stageWrap);
var AR = D.width / D.height;
var tiles = TAKES.map(function (t, i) {
  var video = h('video', {preload: 'auto', playsinline: true, muted: true, src: t.media, 'aria-label': t.take + ' ' + t.name});
  video.muted = true;
  var tile = h('div', {class: 'tile', title: 'Click to select this take · double-click to enlarge'},
    video,
    h('div', {class: 'cap'}, h('span', {class: 'id', text: t.take}), h('span', {class: 'nm', text: t.name, title: t.name})));
  tile.addEventListener('click', function () { setAudio(i); });
  tile.addEventListener('dblclick', function () { setFocus(P.focus === i ? -1 : i); });
  video.addEventListener('error', function () {
    if (!tile.querySelector('.err')) tile.append(h('div', {class: 'err', text: 'Cannot load ' + t.take + '. Keep the board beside its pass, or rebuild it.'}));
    readyCheck();
  });
  ['loadeddata', 'canplay'].forEach(function (ev) { video.addEventListener(ev, readyCheck); });
  stage.append(tile);
  return {tile: tile, video: video};
});
function readyCheck() {
  if (tiles.some(function (x) { return x.video.error; })) {
    bPlay.disabled = true;
    pause();
    loading.textContent = 'A take failed to load. Open the comparison movie below or rebuild the board.';
    return;
  }
  if (readyCheck.done) return;
  var ready = tiles.filter(function (x) { return x.video.readyState >= 2; }).length;
  bPlay.disabled = ready < tiles.length;
  loading.textContent = bPlay.disabled ? 'Loading clips … ' + ready + ' / ' + tiles.length : '';
  if (!bPlay.disabled) { readyCheck.done = true; seekAll(P.frame); }
}
function fitStage() {
  var r = stageWrap.getBoundingClientRect(), cs = getComputedStyle(stageWrap), gs = getComputedStyle(stage);
  var w = r.width - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  var hh = r.height - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
  var cap = parseFloat(gs.getPropertyValue('--caption-h'));
  var fit = L.fitGrid(P.focus >= 0 ? 1 : TAKES.length, w, hh, AR, parseFloat(gs.columnGap), cap);
  var tw = fit.width;
  stage.style.gridTemplateColumns = 'repeat(' + fit.columns + ', ' + tw + 'px)';
  tiles.forEach(function (x) { x.tile.style.width = tw + 'px'; x.tile.style.height = Math.round(tw / AR + cap) + 'px'; });
  if (P.focus >= 0 && !P.playing && tw * (window.devicePixelRatio || 1) >= 0.9 * D.width) observe('full-size-still');
}
new ResizeObserver(fitStage).observe(stageWrap);

/* transport */
var bPlay = h('button', {class: 'ib play', disabled: true, title: 'Play / pause (Space, K, L)', 'aria-label': 'Play'}, icon('play'));
var fNum = h('span', {class: 'f'}), tcEl = h('span', {class: 'tc'}), relEl = h('span', {class: 'rel'});
var scrubber = h('input', {type: 'range', class: 'scrubber', min: START, max: END, step: 1, 'aria-label': 'Review frame'});
scrubber.addEventListener('input', function () { var frame = Number(scrubber.value); pause(); seekAll(frame); observe('frame-step'); });
var speedSeg = h('div', {class: 'seg', role: 'group', 'aria-label': 'Playback speed'});
[0.25, 0.5, 1].forEach(function (s) {
  speedSeg.append(h('button', {'data-s': s, 'aria-pressed': String(s === P.speed), text: s === 1 ? '1×' : (s === 0.5 ? '½' : '¼'),
    title: 'Playback speed ' + s + '×', onclick: function () { setSpeed(s); }}));
});
var bLoop = h('button', {class: 'ib', title: 'Loop (R) — the in/out range when set', 'aria-pressed': 'false', onclick: function () { setLoop(!P.loop); }}, icon('loop'));
var bSound = h('button', {class: 'ib', title: 'Sound on / off (M)', disabled: !HAS_AUDIO,
  'aria-label': 'Reference sound', onclick: function () { setSound(!P.sound); }}, icon('sound'));
var bFocus = h('button', {class: 'btn quiet', 'aria-pressed': 'false', text: 'Enlarge take',
  onclick: function () { setFocus(P.focus >= 0 ? -1 : masterIndex()); }});
var ioEl = h('span', {class: 'io-readout'});
var srcEl = h('span', {class: 'tgroup'});
left.append(h('div', {class: 'transport'},
  h('div', {class: 'btns'},
    h('button', {class: 'ib', title: 'First frame (Home)', onclick: function () { pause(); seekAll(region()[0]); }}, icon('start')),
    h('button', {class: 'ib', title: 'Previous frame (←)', onclick: function () { step(-1); }}, icon('prev')),
    bPlay,
    h('button', {class: 'ib', title: 'Next frame (→)', onclick: function () { step(1); }}, icon('next')),
    h('button', {class: 'ib', title: 'Last frame (End)', onclick: function () { pause(); seekAll(region()[1]); }}, icon('end'))),
  h('div', {class: 'readout'}, fNum, h('span', {class: 'of', text: '/ ' + END}), tcEl, relEl),
  h('div', {class: 'spacer'}),
  speedSeg,
  h('div', {class: 'btns'}, bLoop, bSound, bFocus),
  ioEl, srcEl,
  h('button', {class: 'ib', title: 'Keyboard (?)', onclick: function () { toggleHelp(); }, text: '?'}), scrubber));
bPlay.addEventListener('click', function () { if (P.playing) pause(); else play(); });

/* timeline */
var curveState = {motion: true, lock: true, readable: true, luma: false};
var curveBar = h('div', {class: 'curvebar'}, h('span', {class: 'eyebrow', text: 'Curves'}));
var chips = h('div', {class: 'chips'});
[['motion', 'motion'], ['lock', 'lock'], ['readable', 'readable'], ['luma', 'luma']].forEach(function (c) {
  chips.append(h('button', {class: 'cchip', style: '--c:var(--' + c[0] + ')', 'aria-pressed': String(curveState[c[0]]),
    title: {motion: 'Frame-to-frame visual change (normalised to the pass maximum)', lock: 'Similarity to the take’s final frame',
            readable: 'OCR match of the title text', luma: 'Mean luma'}[c[0]],
    onclick: function (e) { curveState[c[0]] = !curveState[c[0]]; e.currentTarget.setAttribute('aria-pressed', String(curveState[c[0]])); applyCurves(); observe('metrics'); }},
    h('i'), c[1]));
});
curveBar.append(chips, h('span', {class: 'spacer'}),
  h('span', {text: D.motion_peak != null ? 'motion scale: pass maximum ' + fmt(D.motion_peak, 4) : 'metrics: not measured'}));
left.append(curveBar);
var timeline = h('div', {class: 'timeline'});
left.append(timeline);
function track(cls, label) {
  var t = h('div', {class: 'tl-track'});
  var row = h('div', {class: 'tl-row ' + cls}, label, t);
  timeline.append(row);
  return t;
}
var ruler = track('tl-ruler', h('div', {class: 'tl-label', text: 'frame'}));
(function () {
  var svg = sv('svg', {viewBox: '0 0 ' + COUNT + ' 30', preserveAspectRatio: 'none'});
  var major = NOMINAL, minorEvery = COUNT <= 480 ? 1 : (COUNT <= 2400 ? Math.max(1, Math.round(NOMINAL / 4)) : NOMINAL);
  for (var f = START; f <= END; f++) {
    var isMajor = (f - START) % major === 0;
    if (!isMajor && (f - START) % minorEvery) continue;
    var x = f - START + 0.5;
    svg.append(sv('line', {class: 'tick' + (isMajor ? ' major' : ''), x1: x, x2: x, y1: isMajor ? 18 : 25, y2: 30}));
    var nearBeat = NAMED.some(function (n) { return Math.abs(f - BEATS[n]) < Math.max(2, major * 0.6); });
    if (isMajor && !nearBeat && COUNT / major <= 60) ruler.append(h('span', {class: 'rlabel', style: 'left:' + pct(f) + '%', text: String(f)}));
  }
  ruler.prepend(svg);
})();
var wave = track('tl-wave', h('div', {class: 'tl-label', text: D.waveform ? 'reference cue' : 'no reference audio'}));
if (D.waveform) {
  (function () {
    var w = D.waveform, n = w.peak.length, top = w.peak.reduce(function (a, b) { return Math.max(a, b); }, 1e-6);
    var svg = sv('svg', {viewBox: '0 0 ' + n + ' 100', preserveAspectRatio: 'none'});
    function area(values) {
      var up = [], down = [];
      for (var i = 0; i < n; i++) { var a = (values[i] / top) * 44; up.push((i + 0.5) + ' ' + (50 - a).toFixed(2)); down.push((i + 0.5) + ' ' + (50 + a).toFixed(2)); }
      return 'M' + up.join(' L') + ' L' + down.reverse().join(' L') + 'Z';
    }
    svg.append(sv('path', {class: 'wave-peak', d: area(w.peak)}), sv('path', {class: 'wave-rms', d: area(w.rms)}));
    wave.append(svg);
  })();
}
var lanes = TAKES.map(function (t, i) {
  var dots = h('span', {class: 'dots'});
  MACHINE.forEach(function (p) {
    var r = t.metrics ? (t.metrics.protected.filter(function (c) { return c.id === p.id; })[0] || null) : null;
    dots.append(h('i', {class: r ? r.status : 'na', title: p.id + ': ' + (r ? r.status : 'not measured')}));
  });
  var label = h('button', {class: 'tl-label lane-label', 'aria-label': 'Select ' + t.take + ' ' + t.name,
    'aria-pressed': String(i === P.audio)},
    h('span', {class: 't'}, h('b', {text: t.take}), t.name), dots);
  label.addEventListener('click', function () { selectTake(i); });
  var lane = track('tl-lane', label);
  if (!t.metrics) { lane.append(h('span', {class: 'lane-note', text: 'not measured'})); return lane; }
  var svg = sv('svg', {viewBox: '0 0 ' + COUNT + ' 100', preserveAspectRatio: 'none'});
  var m = t.metrics.curves, peak = D.motion_peak || 1;
  function path(values, scale, closed) {
    var parts = [], run = [];
    function flush() {
      if (run.length > 1) parts.push(closed ? 'M' + run[0][0] + ' 96 L' + run.map(function (p) { return p.join(' '); }).join(' L') + ' L' + run[run.length - 1][0] + ' 96Z'
                                            : 'M' + run.map(function (p) { return p.join(' '); }).join(' L'));
      run = [];
    }
    values.forEach(function (v, k) {
      if (v == null) { flush(); return; }
      run.push([(k + 0.5).toFixed(2), (96 - Math.max(0, Math.min(1, v / scale)) * 84).toFixed(2)]);
    });
    flush();
    return parts.join(' ');
  }
  svg.append(sv('path', {class: 'curve c-motion area', d: path(m.motion, peak, true)}));
  [['luma', m.luma, 1], ['lock', m.lock, 1], ['readable', m.readable, 1], ['motion', m.motion, peak]].forEach(function (c) {
    if (c[1]) svg.append(sv('path', {class: 'curve c-' + c[0], d: path(c[1], c[2], false)}));
  });
  lane.append(svg);
  if (!m.readable) lane.append(h('span', {class: 'lane-note', style: 'left:auto;right:10px', text: 'OCR unavailable'}));
  [['first_readable', 'r', '--readable'], ['readable', 'R', '--readable'], ['lock', 'L', '--lock'], ['hit', 'H', '--motion']].forEach(function (e) {
    var f = t.metrics.events[e[0]];
    if (f == null) return;
    var rel = L.nearestBeat(f, BEATS, NAMED);
    lane.append(h('div', {class: 'ev ev-' + e[0], style: 'left:' + pct(f) + '%;--c:var(' + e[2] + ')'},
      h('span', {text: e[1], title: e[0] + ' at ' + f + (rel ? ' (' + rel.name + ' ' + L.signed(rel.offset) + ')' : '')})));
  });
  return lane;
});
var overlay = h('div', {class: 'tl-overlay'});
var ioShade = h('div', {class: 'io', hidden: true});
var playhead = h('div', {class: 'playhead'});
overlay.append(ioShade);
NAMED.forEach(function (n) { overlay.append(h('div', {class: 'beat', style: 'left:' + pct(BEATS[n]) + '%'}, h('span', {text: n + ' ' + BEATS[n]}))); });
overlay.append(playhead);
timeline.append(overlay);
function applyCurves() { Object.keys(curveState).forEach(function (k) { timeline.classList.toggle('hide-' + k, !curveState[k]); }); }
applyCurves();

/* scrub + hover */
var tip = document.getElementById('tip');
function frameAt(clientX) {
  var r = ruler.getBoundingClientRect();
  return clampF(START + Math.floor(((clientX - r.left) / r.width) * COUNT));
}
var scrubbing = false, wasPlaying = false, hoverTimer = null;
timeline.addEventListener('pointerdown', function (e) {
  if (!e.isPrimary || e.button !== 0 || !e.target.closest('.tl-track')) return;
  scrubbing = true; wasPlaying = P.playing; pause();
  timeline.setPointerCapture(e.pointerId);
  seekAll(frameAt(e.clientX));
  if (e.target.closest('.tl-lane')) observe('metrics');
});
timeline.addEventListener('pointermove', function (e) {
  if (scrubbing) { seekAll(frameAt(e.clientX)); return; }
  var lane = e.target.closest('.tl-lane .tl-track');
  if (!lane) { tip.hidden = true; clearTimeout(hoverTimer); hoverTimer = null; return; }
  var i = lanes.indexOf(lane), t = TAKES[i], f = frameAt(e.clientX), k = f - START;
  var rel = L.nearestBeat(f, BEATS, NAMED);
  var text = t.take + '  f ' + f + (rel ? '  ' + rel.name + ' ' + L.signed(rel.offset) : '');
  if (t.metrics) {
    var c = t.metrics.curves;
    text += '\nmotion    ' + fmt(c.motion[k], 4) + '\nlock      ' + fmt(c.lock[k]) + '\nreadable  ' + (c.readable ? fmt(c.readable[k]) : 'n/a') + '\nluma      ' + fmt(c.luma[k]);
  } else text += '\nnot measured';
  tip.textContent = text; tip.hidden = false;
  tip.style.left = Math.min(window.innerWidth - tip.offsetWidth - 8, e.clientX + 14) + 'px';
  tip.style.top = (e.clientY - tip.offsetHeight - 10) + 'px';
  if (!hoverTimer) hoverTimer = setTimeout(function () { observe('metrics'); }, 700);
});
timeline.addEventListener('pointerleave', function () { tip.hidden = true; clearTimeout(hoverTimer); hoverTimer = null; });
function endScrub() { if (!scrubbing) return; scrubbing = false; if (wasPlaying) play(); }
timeline.addEventListener('pointerup', endScrub);
timeline.addEventListener('pointercancel', endScrub);
timeline.addEventListener('lostpointercapture', endScrub);

/* ---------------- playback engine ---------------- */
function region() {
  var lo = P.inF != null ? P.inF : START, hi = P.outF != null ? P.outF : END;
  return lo <= hi ? [lo, hi] : [hi, lo];
}
function masterIndex() { return P.audio >= 0 ? P.audio : 0; }
function seekAll(f) {
  P.frame = clampF(f);
  var t = tOf(P.frame);
  tiles.forEach(function (x) { if (!x.video.error && Math.abs(x.video.currentTime - t) > 1e-4) x.video.currentTime = t; });
  render();
}
function applyAudio() {
  var selected = timeline.querySelectorAll('.lane-label');
  // Mute the old track before unmuting the new one.
  tiles.forEach(function (x, i) {
    var on = HAS_AUDIO && P.sound && i === P.audio;
    if (!on) x.video.muted = true;
    x.tile.classList.toggle('audible', on);
    selected[i].setAttribute('aria-pressed', String(i === P.audio));
    var card = document.getElementById('card-' + TAKES[i].take);
    if (card) card.classList.toggle('audible', on);
  });
  if (HAS_AUDIO && P.sound) tiles[P.audio].video.muted = false;
  bSound.replaceChildren(icon(P.sound ? 'sound' : 'mute'));
  bSound.setAttribute('aria-pressed', String(P.sound));
  srcEl.textContent = !HAS_AUDIO ? 'no reference audio' : P.sound ? 'cue from ' + TAKES[P.audio].take : 'sound off';
}
function setAudio(i) {
  if (i === P.audio) return;
  var old = tiles[masterIndex()].video, next = tiles[i].video;
  P.audio = i;
  if (P.playing && P.dir > 0) {
    if (!next.error && Math.abs(old.currentTime - next.currentTime) > 0.5 / FPS) next.currentTime = old.currentTime;
    next.playbackRate = P.speed;
    watchFrames();
  }
  applyAudio();
}
function selectTake(i) { if (P.focus >= 0) setFocus(i); else setAudio(i); }
function setSound(on) { P.sound = HAS_AUDIO && on; applyAudio(); }
function setSpeed(s) {
  P.speed = s;
  Array.prototype.forEach.call(speedSeg.children, function (b) { b.setAttribute('aria-pressed', String(Number(b.dataset.s) === s)); });
  if (P.playing && P.dir > 0) tiles.forEach(function (x) { x.video.playbackRate = s; });
  if (P.playing && P.dir < 0) { stopReverse(); reverse(); }
}
function setLoop(on) { P.loop = on; bLoop.setAttribute('aria-pressed', String(on)); bLoop.style.color = on ? 'var(--accent)' : ''; }
function setFocus(i) {
  P.focus = i;
  stage.classList.toggle('focus', i >= 0);
  tiles.forEach(function (x, k) { x.tile.classList.toggle('focused', k === i); });
  bFocus.setAttribute('aria-pressed', String(i >= 0));
  bFocus.textContent = i >= 0 ? 'Back to grid' : 'Enlarge take';
  if (i >= 0) setAudio(i);
  fitStage();
}
var run = 0, lastFrame = null, revTimer = null, frameCallback = null;
var animationId = null, playbackId = 0, frameWatch = null;
function resumeVideos(id) {
  Promise.all(tiles.map(function (x) { return x.video.play(); })).catch(function () {
    if (id !== playbackId) return;
    pause();
    loading.textContent = 'Playback did not start for every take. Press Play to retry or open the comparison movie below.';
  });
}
function play() {
  if (bPlay.disabled || (P.playing && P.dir > 0)) return;
  stopReverse();
  var r = region();
  if (P.frame >= r[1] || P.frame < r[0]) P.frame = r[0];
  loading.textContent = '';
  tiles.forEach(function (x) { x.video.playbackRate = P.speed; });
  P.playing = true; P.dir = 1;
  seekAll(P.frame);
  resumeVideos(++playbackId);
  lastFrame = null; run = 0;
  animationId = requestAnimationFrame(tick);
  watchFrames();
}
function pause() {
  var wasPlaying = P.playing;
  stopReverse();
  if (!wasPlaying) return;
  P.playing = false;
  playbackId++;
  if (animationId != null) { cancelAnimationFrame(animationId); animationId = null; }
  stopFrameWatch();
  tiles.forEach(function (x) { x.video.pause(); });
  seekAll(P.frame);
}
function stopFrameWatch() {
  if (frameWatch && frameWatch.video.cancelVideoFrameCallback) frameWatch.video.cancelVideoFrameCallback(frameWatch.id);
  frameWatch = null;
  frameCallback = null;
}
function watchFrames() {
  stopFrameWatch();
  var m = tiles[masterIndex()].video;
  if (!m.requestVideoFrameCallback) return;
  var watch = frameWatch = {video: m, id: null};
  watch.id = m.requestVideoFrameCallback(function cb(now, meta) {
    if (frameWatch !== watch || !P.playing || P.dir < 0) return;
    frameCallback = fOf(meta.mediaTime + 0.5 / FPS);
    watch.id = m.requestVideoFrameCallback(cb);
  });
}
function tick() {
  animationId = null;
  if (P.playing && P.dir > 0 && sync()) animationId = requestAnimationFrame(tick);
}
/* The selected take is the clock, including on a silent pass. */
function sync() {
  var m = tiles[masterIndex()].video, r = region();
  if (m.ended || m.currentTime >= tOf(r[1]) + 0.5 / FPS - 1e-3) {
    if (P.loop) {
      seekAll(r[0]);
      tiles.forEach(function (x) { x.video.playbackRate = P.speed; });
      if (tiles.some(function (x) { return x.video.paused; })) resumeVideos(playbackId);
      lastFrame = null; run = 0; watchFrames();
    } else { pause(); seekAll(r[1]); return false; }
  } else if (!m.seeking) {
    tiles.forEach(function (x) {
      var v = x.video;
      if (v === m || v.error || v.seeking) return;
      var rate = L.followerRate(v.currentTime - m.currentTime, FPS, P.speed);
      if (rate === null) { v.currentTime = m.currentTime; v.playbackRate = P.speed; }
      else if (Math.abs(v.playbackRate - rate) > 0.005) v.playbackRate = rate;
    });
    var current = fOf(m.currentTime);
    var frame = frameCallback != null && Math.abs(current - frameCallback) <= 1 ? frameCallback : current;
    frame = Math.min(r[1], Math.max(P.frame, frame));
    if (frame !== P.frame) { P.frame = frame; render(); }
    if (!document.hidden && P.speed === 1 && lastFrame != null && P.frame > lastFrame && P.frame - lastFrame <= 3) {
      run += P.frame - lastFrame;
      if (run >= Math.min(COUNT - 1, NOMINAL)) {
        observe('normal-speed-playback');
        if (HAS_AUDIO && P.sound && !m.muted && m.volume > 0) observe('listening');
      }
    }
    lastFrame = P.frame;
  }
  return true;
}
function reverse() {
  if (bPlay.disabled) return;
  pause();
  P.playing = true; P.dir = -1;
  revTimer = setInterval(function () {
    if (tiles.some(function (x) { return x.video.seeking; })) return;
    var r = region();
    if (P.frame <= r[0]) { if (P.loop) seekAll(r[1]); else { stopReverse(); render(); } return; }
    seekAll(P.frame - 1);
  }, 1000 / (FPS * P.speed));
  render();
}
function stopReverse() { if (revTimer) { clearInterval(revTimer); revTimer = null; } if (P.dir < 0) { P.playing = false; P.dir = 1; } }
function step(n) { pause(); seekAll(P.frame + n); observe('frame-step'); }
function beatJump(dir) {
  var marks = [START].concat(NAMED.map(function (n) { return BEATS[n]; }), [END]).sort(function (a, b) { return a - b; });
  var target = dir > 0 ? marks.filter(function (f) { return f > P.frame; })[0] : marks.filter(function (f) { return f < P.frame; }).pop();
  if (target != null) { pause(); seekAll(target); }
}
function render() {
  fNum.textContent = L.pad(P.frame, digits());
  tcEl.textContent = L.timecode(P.frame, NOMINAL);
  var rel = L.nearestBeat(P.frame, BEATS, NAMED);
  relEl.textContent = rel ? rel.name + ' ' + L.signed(rel.offset) : '';
  relEl.classList.toggle('on', !!rel && rel.offset === 0);
  playhead.style.left = pct(P.frame) + '%';
  scrubber.value = P.frame;
  scrubber.setAttribute('aria-valuetext', 'Frame ' + P.frame + (rel ? ', ' + rel.name + ' ' + L.signed(rel.offset) : ''));
  var glyph = P.playing ? 'pause' : 'play';
  if (render.glyph !== glyph) { render.glyph = glyph; bPlay.replaceChildren(icon(glyph)); bPlay.setAttribute('aria-label', glyph === 'pause' ? 'Pause' : 'Play'); }
  if (P.inF != null || P.outF != null) {
    var r = region();
    ioShade.hidden = false;
    ioShade.style.left = ((r[0] - START) / COUNT * 100) + '%';
    ioShade.style.width = ((r[1] - r[0] + 1) / COUNT * 100) + '%';
    ioEl.textContent = 'in ' + r[0] + ' · out ' + r[1];
  } else { ioShade.hidden = true; ioEl.textContent = ''; }
}

/* ---------------- keyboard ---------------- */
var help = h('div', {class: 'help', hidden: true, onclick: function (e) { if (e.target === help) toggleHelp(); }},
  h('div', {class: 'box'}, h('h3', {text: 'Keyboard'}),
    h('dl', null, [
      ['Space', 'play / pause'], ['L', 'play forward · again: 1× ↔ ½×'], ['J', 'shuttle backward (silent)'], ['K', 'pause'],
      ['←  →', 'step one frame · Shift: ten frames'], ['↑  ↓', 'previous / next beat'],
      ['Home  End', 'first / last frame'], ['I  O  X', 'set in / set out / clear'], ['R', 'loop'],
      ['1–9', 'select take N'], ['M', 'sound on / off'], ['F  Esc', 'enlarge the selected take / back to grid'], ['?', 'this panel']
    ].map(function (r) { return [h('dt', {text: r[0]}), h('dd', {text: r[1]})]; }))));
document.body.append(help);
function toggleHelp() { help.hidden = !help.hidden; }
document.addEventListener('keydown', function (e) {
  if (e.defaultPrevented || e.isComposing) return;
  if (e.target.closest) {
    if (e.target.closest('input, textarea, select, [contenteditable]')) return;
    if ((e.key === ' ' || e.key === 'Spacebar') && e.target.closest('button, a, summary')) return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  var k = e.key, handled = true;
  if (k === ' ' || k === 'Spacebar') { if (P.playing) pause(); else play(); }
  else if (k === 'k' || k === 'K') pause();
  else if (k === 'l' || k === 'L') { if (P.playing && P.dir > 0) setSpeed(P.speed === 1 ? 0.5 : 1); else play(); }
  else if (k === 'j' || k === 'J') { if (P.playing && P.dir < 0) { stopReverse(); render(); } else reverse(); }
  else if (k === 'ArrowLeft') step(e.shiftKey ? -10 : -1);
  else if (k === 'ArrowRight') step(e.shiftKey ? 10 : 1);
  else if (k === 'ArrowUp') beatJump(-1);
  else if (k === 'ArrowDown') beatJump(1);
  else if (k === 'Home') { pause(); seekAll(START); }
  else if (k === 'End') { pause(); seekAll(END); }
  else if (k === 'i' || k === 'I') { P.inF = P.frame; render(); }
  else if (k === 'o' || k === 'O') { P.outF = P.frame; render(); }
  else if (k === 'x' || k === 'X') { P.inF = P.outF = null; render(); }
  else if (k === 'r' || k === 'R') setLoop(!P.loop);
  else if (k === 'm' || k === 'M') setSound(!P.sound);
  else if (k === 'f' || k === 'F') setFocus(P.focus >= 0 ? -1 : masterIndex());
  else if (k === 'Escape') { if (!help.hidden) toggleHelp(); else setFocus(-1); }
  else if (k === '?') toggleHelp();
  else if (/^[1-9]$/.test(k) && Number(k) <= TAKES.length) selectTake(Number(k) - 1);
  else handled = false;
  if (handled) e.preventDefault();
});

/* ---------------- right pane: brief ---------------- */
function describe(p) {
  var tol = p.tolerance_frames || 0;
  if (p.kind === 'not_legible_before') return 'Not legible before ' + p.beat + ' − ' + tol + ' f';
  if (p.kind === 'legible_by') return 'Legible by ' + p.beat + ' + ' + tol + ' f';
  if (p.kind === 'legible_hold') return 'Legible for at least ' + p.min_frames + ' f to the end';
  if (p.kind === 'peak_motion_near') return 'Strongest motion within ±' + tol + ' f of ' + p.beat;
  return p.text || p.kind;
}
var briefSec = h('section', null, h('h2', null, 'Brief', D.links.contact_sheet ? h('a', {href: D.links.contact_sheet, target: '_blank', rel: 'noopener', text: 'contact sheet ↗', onclick: function () { observe('contact-sheet'); }}) : null),
  h('p', {class: 'lede', text: D.intent}),
  h('div', {class: 'beatline'}, D.title_text ? h('span', null, 'Title ', h('b', {class: 'mono', style: 'color:var(--text)', text: D.title_text})) : null,
    NAMED.map(function (n) { return h('span', null, h('b', {text: n}), ' frame ' + BEATS[n]); })),
  h('ul', {class: 'plist'}, D.protected.map(function (p) {
    return h('li', null, h('span', {class: 'pid', text: p.id}), h('span', {class: 'pd', text: describe(p)}), p.why ? h('span', {class: 'pw', text: p.why}) : null);
  })));
right.append(briefSec);

/* dispersion */
var disp = D.dispersion, dispSec = h('section', null, h('h2', null, 'Measured similarity'));
if (disp.near_duplicates.length) disp.near_duplicates.forEach(function (row) {
  dispSec.append(h('p', {class: 'warn', text: row.pair[0] + ' and ' + row.pair[1] + ' have similar measured curves (' + row.distance.toFixed(3) + ' < ' + disp.threshold + '). Compare their staging and motion in playback.'}));
});
if (disp.status === 'measured' || disp.status === 'partial') {
  var ids = TAKES.map(function (t) { return t.take; }).filter(function (id) { return disp.unmeasured.indexOf(id) < 0; });
  var dist = {}, maxD = 1e-9;
  disp.pairs.forEach(function (p) { dist[p.pair[0] + '|' + p.pair[1]] = dist[p.pair[1] + '|' + p.pair[0]] = p; maxD = Math.max(maxD, p.distance); });
  dispSec.append(h('table', {class: 'disp'}, h('tr', null, h('th'), ids.map(function (id) { return h('th', {text: id}); })),
    ids.map(function (a) {
      return h('tr', null, h('th', {text: a}), ids.map(function (b) {
        if (a === b) return h('td', {class: 'self', text: '—'});
        var p = dist[a + '|' + b];
        return h('td', {class: p.near_duplicate ? 'near' : '', style: '--a:' + (0.04 + 0.22 * (1 - p.distance / maxD)).toFixed(3), text: p.distance.toFixed(3), title: p.near_duplicate ? 'near-duplicate' : 'RMS descriptor distance'});
      }));
    })));
  dispSec.append(h('p', {class: 'muted', text: 'Mean distance ' + disp.spread.toFixed(3) + ' · near-duplicate below ' + disp.threshold + ' · brighter = closer. ' + disp.method + '.' + (disp.unmeasured.length ? ' Unmeasured: ' + disp.unmeasured.join(', ') + '.' : '')}));
} else {
  dispSec.append(h('p', {class: 'muted', text: 'Output space: not measured. ' + (disp.reason || '') + (disp.unmeasured.length ? ' Missing metrics: ' + disp.unmeasured.join(', ') + '.' : '')}));
}
var overlapping = D.structure.filter(function (r) { return r.component_overlap > 0 || r.shared_buildup.length || r.shared_landing.length || r.variation; });
if (D.structure.length) {
  dispSec.append(h('div', {class: 'sub', style: 'margin-top:14px'}, 'Structure', h('span', {text: 'shared components and qualities'})));
  if (!overlapping.length) dispSec.append(h('p', {class: 'muted', text: 'No two takes share a component, a buildup quality or a landing quality (' + D.structure.length + ' pairs).'}));
  else dispSec.append(h('div', {class: 'srows'}, overlapping.map(function (r) {
    var shared = r.shared_buildup.concat(r.shared_landing);
    return h('div', null, h('span', {class: 'mono', text: r.pair[0] + ' × ' + r.pair[1] + '  '}),
      'overlap ' + r.component_overlap.toFixed(2) + (shared.length ? ' · shares ' + shared.join(', ') : ' · nothing shared') + (r.variation ? ' · same components' : ''));
  })));
}
right.append(dispSec);

/* take cards */
var takesSec = h('section', null, h('h2', null, 'Takes', h('span', {class: 'aside', text: 'evidence and direction'})));
right.append(takesSec);
var nearTakes = {};
disp.near_duplicates.forEach(function (r) { nearTakes[r.pair[0]] = r.pair[1]; nearTakes[r.pair[1]] = r.pair[0]; });
function paramList(params) {
  return h('div', {class: 'pr'}, Object.keys(params).map(function (k) {
    var v = params[k];
    return h('span', null, h('b', {text: k}), typeof v === 'number' && !Number.isInteger(v) ? String(Math.round(v * 1000) / 1000) : String(v));
  }));
}
TAKES.forEach(function (t, i) {
  var st = S.takes[t.take];
  var origin = t.origin, lineage = origin.kind + ' · ' + origin.by + (origin.parents ? ' of ' + origin.parents.join(', ') : '');
  var card = h('article', {class: 'card', id: 'card-' + t.take});
  card.append(h('header', {class: 'card-head'}, h('span', {class: 'id', text: t.take}), h('h3', {text: t.name}),
    h('span', {class: 'meta', text: lineage + ' · take ' + L.pad(t.take_number, 3)})));
  if (nearTakes[t.take]) card.append(h('span', {class: 'flag', text: 'measured curves close to ' + nearTakes[t.take]}));
  card.append(h('p', {class: 'intent', text: t.intent}));
  var kv = h('dl', {class: 'kv'});
  if (t.mechanism) kv.append(h('dt', {text: 'Mechanism'}), h('dd', {text: t.mechanism}));
  if (t.watch_for) kv.append(h('dt', {text: 'Watch for'}), h('dd', {text: t.watch_for}));
  if (origin.reason) kv.append(h('dt', {text: 'Reason'}), h('dd', {text: origin.reason}));
  if (origin.note) kv.append(h('dt', {text: 'Origin'}), h('dd', {text: origin.note}));
  card.append(kv);
  card.append(h('div', {class: 'sub'}, 'Components', h('span', {text: t.components.length + ''})));
  t.components.forEach(function (c) {
    var q = c.qualities || {}, qual = [q.buildup, q.landing].filter(Boolean).join(' → ');
    card.append(h('div', {class: 'comp'}, h('span', {class: 'ix', text: c.index}),
      h('div', null, h('span', {class: 'use', text: c.use}), qual ? h('span', {class: 'ql', text: qual}) : null),
      paramList(c.params),
      c.from ? h('div', {class: 'from', text: 'from ' + c.from.take + ' component ' + c.from.component + (c.why ? ' — ' + c.why : '')}) : null));
  });
  var m = t.metrics;
  card.append(h('div', {class: 'sub'}, 'Evidence', h('span', {text: m ? 'relative to ' + D.primary_beat : 'not measured'})));
  if (m) {
    var rel = m.relative[D.primary_beat] || {}, evs = h('div', {class: 'events'});
    ['first_readable', 'readable', 'lock', 'hit'].forEach(function (k) {
      if (k === 'first_readable' && !(k in m.events)) return;
      var v = rel[k], label = k === 'first_readable' ? 'first read' : k;
      evs.append(h('span', {title: label + ' event at frame ' + (m.events[k] == null ? 'none' : m.events[k])}, h('b', {text: label}), v == null ? '—' : L.signed(v) + ' f'));
    });
    if (m.restraint[D.primary_beat] != null) evs.append(h('span', {title: '(after − before) / (after + before): motion energy 1 s before vs 0.5 s after the beat; +1 = held back until the beat'},
      h('b', {text: 'restraint'}), (m.restraint[D.primary_beat] >= 0 ? '+' : '') + m.restraint[D.primary_beat].toFixed(2)));
    card.append(evs);
  }
  var results = {};
  if (m) m.protected.forEach(function (c) { results[c.id] = c; });
  card.append(h('ul', {class: 'checks'}, D.protected.map(function (p) {
    var r = results[p.id], status = r ? r.status : 'not measured';
    var cls = p.kind === 'note' ? 'note' : (r ? r.status : 'na');
    var obs = p.kind !== 'note' && r && (r.expected != null || r.observed != null) ? 'expected ' + phrase(r.expected) + ' · observed ' + phrase(r.observed) : (r && r.why ? r.why : null);
    return h('li', null, h('span', {class: 'chip ' + cls, text: p.kind === 'note' ? 'for review' : status}),
      h('span', {class: 'd'}, h('b', {text: p.id}), describe(p)), obs ? h('span', {class: 'o', text: obs}) : null);
  })));
  var prov = h('dl', {class: 'kv'},
    h('dt', {text: 'Sequence'}), h('dd', {text: t.sequence}),
    h('dt', {text: 'Package'}), h('dd', {text: t.package_sha256}),
    h('dt', {text: 'Plan'}), h('dd', {text: t.plan_sha256}),
    h('dt', {text: 'Clip'}), h('dd', {text: t.media_identity.sha256 + ' (' + t.media_identity.size_bytes + ' B)'}),
    h('dt', {text: 'Render'}), h('dd', {text: t.render.engine_version + ' · pid ' + t.render.editor_pid}));
  card.append(h('details', {class: 'prov'}, h('summary', {text: 'Native take and identities'}), prov,
    t.observation ? h('p', {class: 'muted', style: 'margin-top:8px'}, h('a', {href: t.observation, target: '_blank', rel: 'noopener', text: 'observation sheet ↗', onclick: function () { observe('sampled-frames'); }})) : null));

  /* direction */
  var dir = h('div', {class: 'direction'}, h('div', {class: 'sub', style: 'margin-top:0'}, 'Direction'));
  var vseg = h('div', {class: 'verdict', role: 'radiogroup', 'aria-label': t.take + ' verdict'});
  D.verdicts.forEach(function (v) {
    var radio = h('input', {type: 'radio', name: t.take + '-verdict', value: v});
    radio.checked = st.verdict === v;
    radio.addEventListener('change', function () { if (radio.checked) { st.verdict = v; save(); } });
    vseg.append(h('label', {'data-v': v}, radio, v));
  });
  dir.append(vseg);
  function area(field, label, placeholder) {
    var ta = h('textarea', {rows: 2, placeholder: placeholder});
    ta.value = st[field] || '';
    ta.addEventListener('input', function () { st[field] = ta.value; save(); });
    return h('label', {class: 'f'}, h('span', {text: label}), ta);
  }
  dir.append(area('strengths', 'What works', 'One point per line'), area('problems', 'What needs work', 'One point per line'));
  var keep = h('div', {class: 'keep'}, h('span', {class: 'eyebrow', style: 'margin-bottom:2px', text: 'Keep components'}));
  t.components.forEach(function (c) {
    var box = h('input', {type: 'checkbox'});
    box.checked = (st.keep || []).indexOf(c.index) >= 0;
    box.addEventListener('change', function () {
      var set = (st.keep || []).filter(function (x) { return x !== c.index; });
      if (box.checked) set.push(c.index);
      st.keep = set.sort(function (a, b) { return a - b; }); save(); renderCombine();
    });
    keep.append(h('label', null, box, h('code', {text: c.index + '  ' + c.use})));
  });
  dir.append(keep, area('notes', 'Notes', 'Anything else for this take'));
  card.append(dir);
  takesSec.append(card);
});

/* next pass + export */
var nextSec = h('section', null, h('h2', null, 'Next pass'));
var request = h('textarea', {rows: 3, placeholder: 'What should the next pass try? Name the hybrid, the variation or the new direction.'});
request.value = S.next.request || '';
request.addEventListener('input', function () { S.next.request = request.value; save(); });
nextSec.append(h('label', {class: 'f'}, h('span', {text: 'Request'}), request));
var combineBox = h('div', {class: 'combine'});
nextSec.append(h('div', {class: 'sub', style: 'margin-top:6px'}, 'Carry forward', h('span', {text: 'from kept components'})), combineBox);
function renderCombine() {
  combineBox.replaceChildren();
  var any = false;
  TAKES.forEach(function (t) {
    (S.takes[t.take].keep || []).forEach(function (i) {
      any = true;
      var key = t.take + ':' + i, row = S.next.combine[key] = S.next.combine[key] || {include: false, why: ''};
      var box = h('input', {type: 'checkbox'}); box.checked = row.include === true;
      box.addEventListener('change', function () { row.include = box.checked; save(); });
      var why = h('input', {type: 'text', placeholder: 'Why carry it into the next pass?',
        'aria-label': 'Reason to carry ' + t.take + ' component ' + i}); why.value = row.why || '';
      why.addEventListener('input', function () { row.why = why.value; save(); });
      combineBox.append(h('div', {class: 'row'}, h('label', null, box, h('code', {text: t.take + ' · ' + i + ' ' + t.components[i].use})), why));
    });
  });
  if (!any) combineBox.append(h('p', {class: 'muted', text: 'Tick “keep” on a component to carry it into a hybrid.'}));
}
renderCombine();
right.append(nextSec);

var recSec = h('section', null, h('h2', null, 'Record direction', h('button', {class: 'linkish', text: 'clear form', title: 'Forget the direction stored for this board in this browser', onclick: function () {
  if (!confirm('Clear the direction recorded on this board?')) return;
  try { localStorage.removeItem(D.storage_key); } catch (e) { /* ignore */ }
  location.reload();
}})));
var who = h('input', {type: 'text', placeholder: 'Your name', autocomplete: 'name'}); who.value = S.reviewer || '';
who.addEventListener('input', function () { S.reviewer = who.value; save(); });
var disp2 = h('input', {type: 'text'}); disp2.value = S.display || '';
disp2.addEventListener('input', function () { S.display = disp2.value; save(); });
var modesBox = h('div', {class: 'modes'});
D.viewing_modes.forEach(function (mode) {
  var box = h('input', {type: 'checkbox'}); box.checked = S.modes[mode] === true;
  box.addEventListener('change', function () { S.modes[mode] = box.checked; S.touched[mode] = true; save(); });
  var hint = modeHints[mode] = h('span', {class: 'seen', hidden: !seen[mode],
    text: mode === 'listening' ? 'cue played here' : 'used here'});
  modesBox.append(h('label', null, box, mode.replaceAll('-', ' '), hint));
});
var errorsEl = h('ul', {class: 'errors', role: 'alert', tabindex: '-1'});
var preview = h('pre', {class: 'preview', hidden: true});
function stamp() { var d = new Date(); return d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) + '-' + pad2(d.getHours()) + pad2(d.getMinutes()); }
function build() {
  var out = L.buildNotes(D, S, new Date().toISOString());
  errorsEl.replaceChildren.apply(errorsEl, out.errors.map(function (e) { return h('li', {text: e}); }));
  preview.textContent = JSON.stringify(out.notes, null, 2); preview.hidden = false;
  return out;
}
recSec.append(h('label', {class: 'f'}, h('span', {text: 'Reviewer'}), who),
  h('div', {class: 'sub', style: 'margin-top:4px'}, 'How you watched', h('span', {text: 'select all modes you used'})), modesBox,
  h('label', {class: 'f'}, h('span', {text: 'Display'}), disp2),
  h('div', {class: 'actions'},
    h('button', {class: 'btn primary', text: 'Export direction JSON', onclick: function () {
      var out = build();
      if (out.errors.length) { errorsEl.focus(); return; }
      var blob = new Blob([JSON.stringify(out.notes, null, 2) + '\n'], {type: 'application/json'});
      var a = h('a', {href: URL.createObjectURL(blob), download: D.shot + '-pass-' + pad2(D.pass) + '-direction-' + stamp() + '.json'});
      document.body.append(a); a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
      toast('Direction exported');
    }}),
    h('button', {class: 'btn', text: 'Copy', onclick: function () {
      var out = build();
      if (out.errors.length) { errorsEl.focus(); return; }
      (navigator.clipboard ? navigator.clipboard.writeText(preview.textContent) : Promise.reject())
        .then(function () { toast('Copied'); }, function () { var r = document.createRange(); r.selectNodeContents(preview); getSelection().removeAllRanges(); getSelection().addRange(r); toast('Selected — press Ctrl+C'); });
    }}),
    h('button', {class: 'btn quiet', text: 'Preview', onclick: build}),
    h('span', {class: 'muted', style: 'margin-left:auto;font-size:11px', text: D.notes_schema})),
  errorsEl, preview);
right.append(recSec);
right.append(h('footer', {class: 'scope'}, h('p', {text: D.scope}),
  h('p', null, h('a', {href: D.links.grid, target: '_blank', rel: 'noopener', text: 'grid.mp4'}), ' · ',
    h('a', {href: D.links.manifest, target: '_blank', rel: 'noopener', text: 'board.json'}),
    D.links.contact_sheet ? [' · ', h('a', {href: D.links.contact_sheet, target: '_blank', rel: 'noopener', text: 'contact sheet', onclick: function () { observe('contact-sheet'); }})] : null)));

applyAudio();
render();
readyCheck();
window.__board = {state: P, seekAll: seekAll, play: play, pause: pause, step: step, setAudio: setAudio, setFocus: setFocus,
                  videos: tiles.map(function (x) { return x.video; }), buildNotes: function () { return L.buildNotes(D, S, new Date().toISOString()); },
                  direction: S, seen: seen};
})();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
