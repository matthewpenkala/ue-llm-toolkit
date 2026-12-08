"""Compose a one-key or cue-based native revision request from a saved inspection."""

import argparse
from fractions import Fraction
import json
from pathlib import Path

from shot_revision import (GUID, MAX_EDITS, SCALAR, SHA256, digest, fields, file_digest, integer,
                           package_file, plan_revision, read_json, validate_request, write_new_json)


def exact_rate(record):
    for key in ("numerator", "denominator"):
        integer(record[key], f"rate {key}", 1)
    return Fraction(record["numerator"], record["denominator"])


def display_tick(frame, ticks_per_frame):
    position = frame * ticks_per_frame
    if position.denominator != 1:
        raise ValueError(f"Display frame {frame} falls between native ticks")
    return integer(position.numerator, "native key tick")


def one_match(items, predicate, label):
    matches = [(i, item) for i, item in enumerate(items) if predicate(item)]
    if len(matches) != 1:
        raise ValueError(f"Expected one {label}, found {len(matches)}")
    return matches[0]


def inspection_identity(inspection):
    if inspection.get("status") != "succeeded" or inspection.get("operation") != "inspect":
        raise ValueError("A successful native inspection receipt is required")
    if "launcher_completion" in inspection and inspection["launcher_completion"] != "verified":
        raise ValueError("The inspection launcher has not verified a clean commandlet exit")
    identity = {k: inspection[k] for k in ("project_file", "sequence", "source_file_sha256", "snapshot")}
    if not SHA256.fullmatch(identity["source_file_sha256"]) or digest(identity) != inspection["snapshot_sha256"]:
        raise ValueError("Stale or invalid native inspection digest")
    return identity


def ticks_per_display_frame(snapshot):
    return exact_rate(snapshot["tick_resolution"]) / exact_rate(snapshot["display_rate"])


def select_display_key(snapshot, binding_id, property_path, at_frame, rate, channel_name=None):
    if (not isinstance(binding_id, str) or not GUID.fullmatch(binding_id)
            or not isinstance(property_path, str) or not property_path):
        raise ValueError("Supply a 32-digit binding GUID and an exact property path")
    integer(at_frame, "source display frame")
    old_tick = display_tick(at_frame, rate)
    _, binding = one_match(snapshot["bindings"], lambda b: b["binding_id"].casefold() == binding_id.casefold(),
                           f"binding {binding_id}")
    track_index, track = one_match(binding["tracks"], lambda t: t.get("property_path") == property_path,
                                   f"track for property {property_path!r}")
    if len(track["sections"]) != 1:
        raise ValueError("The property must have a single section")
    channels = track["sections"][0]["channels"]
    if channel_name is None:
        if track["class"] not in SCALAR or len(channels) != 1:
            raise ValueError("Supply an exact transform channel name or select a single-channel scalar track")
        channel_index, channel = 0, channels[0]
    else:
        if not isinstance(channel_name, str) or not channel_name:
            raise ValueError("Supply an exact native channel name")
        channel_index, channel = one_match(channels, lambda c: c.get("name") == channel_name,
                                           f"channel {channel_name!r}")
    keys = channel["keys"]
    key_index, key = one_match(keys, lambda k: k["tick"] == old_tick, f"key at display frame {at_frame}")
    control = {
        "binding_id": binding["binding_id"], "track_index": track_index, "section_index": 0,
        "channel_index": channel_index,
        "key_index": key_index, "expected_tick": old_tick, "expected_value": key["value"],
    }
    return control


def build_request(inspection, identity, output_sequence, *, verify_existing=False, **change):
    request = {
        "operation": "verify_existing" if verify_existing else "revise",
        "project_file": identity["project_file"], "sequence": identity["sequence"],
        "output_sequence": output_sequence, "expected_snapshot_sha256": inspection["snapshot_sha256"],
        **change,
    }
    validate_request(request)
    content = (Path(identity["project_file"]).parent / "Content").resolve(strict=True)
    source = package_file(content, identity["sequence"])
    if file_digest(source) != identity["source_file_sha256"]:
        raise ValueError("The saved sequence has changed since inspection")
    if package_file(content, output_sequence).exists() and not verify_existing:
        raise FileExistsError(f"The output sequence already exists: {output_sequence}")
    plan_revision(identity["snapshot"], request)
    return request


def compose(inspection, binding_id, property_path, at_frame, move_frames, output_sequence, *, verify_existing=False):
    identity = inspection_identity(inspection)
    snapshot = identity["snapshot"]
    rate = ticks_per_display_frame(snapshot)
    integer(at_frame, "source display frame")
    if integer(move_frames, "display frame displacement") == 0:
        raise ValueError("--move-frames must be nonzero")
    new_tick = display_tick(at_frame + move_frames, rate)
    control = select_display_key(snapshot, binding_id, property_path, at_frame, rate)
    return build_request(inspection, identity, output_sequence, verify_existing=verify_existing,
                         control=control, new_tick=new_tick)


def compose_cues(inspection, recipe, output_sequence, *, verify_existing=False):
    identity = inspection_identity(inspection)
    snapshot = identity["snapshot"]
    rate = ticks_per_display_frame(snapshot)
    fields(recipe, "cues edits")
    cues, edits = recipe["cues"], recipe["edits"]
    if not isinstance(cues, dict) or not cues or any(not name.strip() for name in cues):
        raise ValueError("cues must map nonempty names to sequence-local display frames")
    for name, frame in cues.items():
        integer(frame, f"cue {name!r}")
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_EDITS:
        raise ValueError(f"edits must contain 1 to {MAX_EDITS} cue-based key moves")
    moves = []
    required = set("binding_id property_path at_frame cue".split())
    for edit in edits:
        if not isinstance(edit, dict) or not required <= edit.keys() <= required | {"offset_frames", "channel"}:
            raise ValueError("Each edit requires binding_id, property_path, at_frame and cue; offset_frames and channel are optional")
        name = edit["cue"]
        if not isinstance(name, str) or name not in cues:
            raise ValueError(f"Unknown cue {name!r}")
        if "channel" in edit and (not isinstance(edit["channel"], str) or not edit["channel"]):
            raise ValueError("Supply an exact native channel name")
        control = select_display_key(snapshot, edit["binding_id"], edit["property_path"], edit["at_frame"],
                                     rate, edit.get("channel"))
        frame = cues[name] + integer(edit.get("offset_frames", 0), "cue offset_frames")
        moves.append({**control, "new_tick": display_tick(frame, rate)})
    return build_request(inspection, identity, output_sequence, verify_existing=verify_existing, edits=moves)


def write_plan(inspection, write_request, *, verify_existing=False, **options):
    destination = Path(write_request)
    if destination.suffix.lower() != ".json":
        raise ValueError("--write-request must name a new JSON file")
    receipt = json.loads(Path(inspection).read_text(encoding="utf-8-sig"))
    recipe = options.pop("cue_sheet", None)
    if recipe is None:
        request = compose(receipt, **options, verify_existing=verify_existing)
    else:
        request = compose_cues(receipt, read_json(recipe), options["output_sequence"], verify_existing=verify_existing)
    return write_new_json(destination, request)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspection", required=True, type=Path, help="Successful native inspect receipt JSON")
    parser.add_argument("--binding-id", help="32-digit binding GUID from the inspection")
    parser.add_argument("--property-path", help="Exact native scalar property path")
    parser.add_argument("--at-frame", type=int, help="Existing key's sequence-local display frame")
    parser.add_argument("--move-frames", type=int, help="Signed displacement in display frames")
    parser.add_argument("--cue-sheet", type=Path, help="JSON named cues and key moves for a single new take")
    parser.add_argument("--output-sequence", required=True, help="Distinct /Game/Folder/Name.Name candidate path")
    parser.add_argument("--verify-existing", action="store_true", help="Check a separately authored, saved candidate")
    parser.add_argument("--write-request", required=True, type=Path, help="New revision request JSON path")
    args = parser.parse_args()
    single_edit = [value is not None for value in (args.binding_id, args.property_path, args.at_frame, args.move_frames)]
    if (args.cue_sheet and any(single_edit)) or (not args.cue_sheet and not all(single_edit)):
        parser.error("Supply either --cue-sheet or all of --binding-id, --property-path, --at-frame and --move-frames")
    try:
        print(write_plan(**vars(args)))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
