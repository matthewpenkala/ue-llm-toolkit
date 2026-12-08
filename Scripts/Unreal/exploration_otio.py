"""Export one treatment-exploration pass as an N-way OpenTimelineIO timeline.

Every take of the pass becomes one picture track named "<TAKE> <name>", aligned on the pass's
shared display range, above one reference-audio track. The brief's named beats are markers on
the timeline and on the reference audio; measured events (readable, lock, hit) are markers on
each take's clip. Each clip carries its native identity: Level Sequence path, saved package
SHA-256, native take number, compiled plan and treatment digests, lineage and components.

--active enables one picture track and disables the others (all stay in the timeline, so an
editor can switch takes by toggling tracks). The enabled take sits on top of the stack for
readers that flatten tracks. The pass is verified exactly as the review board verifies it
(review_board.load_pass) before anything is written.

Writes native .otio JSON; the OpenTimelineIO SDK is not required.
"""

import argparse

from review_board import EVENTS, OPTIONAL_EVENTS, beat_names, load_pass
from review_otio import NAMESPACE, media_url, rational_time, time_range, track
from shot_review_handoff import local_path, require
from shot_revision import write_new_json

SCHEMA = "ue-llm-toolkit.exploration-otio.v1"
BEAT_COLOR = "YELLOW"
EVENT_COLORS = {"first_readable": "YELLOW", "readable": "GREEN", "lock": "CYAN", "hit": "ORANGE"}


def marker(name, frame, rate, color, comment, metadata):
    return {"OTIO_SCHEMA": "Marker.2", "name": name, "marked_range": time_range(frame, 0, rate),
            "color": color, "comment": comment, "metadata": {NAMESPACE: metadata}}


def beat_markers(loaded):
    start, rate = loaded["start"], loaded["rate"]
    return [marker(name, loaded["beats"][name] - start, rate, BEAT_COLOR, f"{name} at frame {loaded['beats'][name]}",
                   {"beat": name, "native_frame": loaded["beats"][name]})
            for name in beat_names(loaded["brief"])]


def event_markers(view, loaded):
    metrics = view["metrics"]
    if metrics is None:
        return []
    markers = []
    for name in OPTIONAL_EVENTS + EVENTS:
        frame = metrics["events"].get(name)
        if frame is not None:
            markers.append(marker(name, frame - loaded["start"], loaded["rate"], EVENT_COLORS[name],
                                  f"measured {name.replace('_', ' ')} event at frame {frame}",
                                  {"event": name, "native_frame": frame, "source": "treatment_metrics"}))
    return markers


def provenance(view):
    treatment, plan, metrics = view["treatment"], view["plan"], view["metrics"]
    record = {
        "take": view["take"], "take_number": plan["take_number"], "treatment": treatment["id"],
        "name": treatment["name"], "intent": treatment["intent"], "sequence": plan["sequence"],
        "package_sha256": view["authored"]["package_sha256"], "plan_sha256": view["authored"]["plan_sha256"],
        "treatment_sha256": plan["provenance"]["treatment_sha256"], "origin": treatment["origin"],
        "components": [{key: item[key] for key in ("index", "use", "params", "from") if key in item}
                       for item in plan["provenance"]["components"]],
        "review_media": view["movie_id"], "clip_receipt_sha256": view["receipt_id"]["sha256"],
        "render_manifest_sha256": view["manifest_id"]["sha256"],
        "metrics": None,
    }
    if metrics is not None:
        record["metrics"] = {"sha256": view["metrics_id"]["sha256"], "events": metrics["events"],
                             "relative": metrics["relative"], "restraint": metrics["restraint"],
                             "protected": {check["id"]: check["status"] for check in metrics["protected"]}}
    return record


def build_timeline(pass_dir, brief, output, *, active=None, relative_media=False, takes=None):
    destination = local_path(output)
    directory = destination.parent.resolve(strict=True)
    local_path(directory)
    destination = directory / destination.name
    require(destination.suffix.lower() == ".otio", "Timeline output must have an .otio extension")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a fresh output file: {destination}")
    loaded = load_pass(pass_dir, brief, takes=takes, output_dir=directory)
    views = loaded["takes"]
    order = [view["take"] for view in views]
    active = order[0] if active is None else active
    require(active in order, f"--active must name a take on this timeline: {', '.join(order)}")
    rate, start, end = loaded["rate"], loaded["start"], loaded["end"]
    # Review encodes start at PTS zero; the sequence clock belongs to the timeline.
    media_range = time_range(0, end - start, rate)
    urls = {view["take"]: media_url(view["movie"], directory, relative_media) for view in views}
    by_take = {view["take"]: view for view in views}
    tracks = []
    for take in [t for t in order if t != active] + [active]:
        view = by_take[take]
        tracks.append(track(f"{take} {view['treatment']['name']}", "Video", take == active, urls[take], media_range,
                            provenance(view), event_markers(view, loaded)))
    audio = loaded["audio"]
    if audio is not None:
        # Every take carries the same aligned cue (verified); reference it from the enabled take.
        tracks.append(track("Reference audio", "Audio", True, urls[active], media_range,
                            {"source": "aligned_review_mp4_audio", "take": active,
                             "review_media": by_take[active]["movie_id"],
                             "reference_audio": {k: v for k, v in audio.items() if k != "path"}},
                            beat_markers(loaded)))
    brief_record = loaded["brief"]
    metadata = {
        "schema": SCHEMA, "pass": loaded["number"], "shot": brief_record["shot"], "question": loaded["plan"]["question"],
        "brief": loaded["brief_id"], "plan_sha256": loaded["plan_id"]["sha256"],
        "plans_sha256": loaded["plans_id"]["sha256"], "author_sha256": loaded["author_id"]["sha256"],
        "active_take": active, "takes": order, "omitted_takes": loaded["omitted"],
        "native_start_frame": start, "native_end_frame_exclusive": end,
        "display_rate": {"numerator": rate.numerator, "denominator": rate.denominator},
        "beats": loaded["beats"], "width": loaded["shared"]["width"], "height": loaded["shared"]["height"],
        "stage": {"map": loaded["shared"]["map"], "preset": loaded["shared"]["preset"],
                  "engine_version": loaded["shared"]["engine_version"]},
        "reference_audio": None if audio is None else {k: v for k, v in audio.items() if k != "path"},
        "creative_review": "unrecorded",
    }
    timeline = {"OTIO_SCHEMA": "Timeline.1", "name": f"{brief_record['shot']} pass {loaded['number']:02d} exploration",
                "metadata": {NAMESPACE: metadata}, "global_start_time": rational_time(start, rate),
                "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "metadata": {}, "source_range": None,
                           "effects": [], "markers": beat_markers(loaded), "enabled": True, "color": None,
                           "children": tracks}}
    return write_new_json(destination, timeline)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pass-dir", required=True, help="Pass directory (plan.json, plans.json, author.json, takes/)")
    parser.add_argument("--brief", required=True, help="Measured brief the pass compiled against")
    parser.add_argument("--output", required=True, help="New local .otio file")
    parser.add_argument("--active", help="Take whose picture track is enabled (default: the first take)")
    parser.add_argument("--take", action="append", help="Limit the timeline to this take (repeat); default: all takes")
    parser.add_argument("--relative-media", action="store_true", help="Reference media relative to the .otio file")
    args = parser.parse_args()
    try:
        print(build_timeline(args.pass_dir, args.brief, args.output, active=args.active,
                             relative_media=args.relative_media, takes=args.take))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
