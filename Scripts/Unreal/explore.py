"""Explore treatments of one Unreal shot: author, render, measure, review, direct, recombine.

Workspace layout (every file is written once; a later step never edits an earlier one):

  exploration.json            identity: brief, beats, stage receipt, project, editor, tools
  brief.json                  the brief as supplied (copied)
  beats.json                  reference-audio onsets and the brief's beats snapped to them
  stage/stage-<op>.json       treatment_stage receipt (rest pose of the shared stage map)
  stage/brief.measured.json   the brief with the measured rest pose; every treatment compiles against it
  passes/NN/plan.json         the pass as planned (treatments, question, origin and lineage)
  passes/NN/plans.json        compiled native track plans (take ids and native take numbers)
  passes/NN/author.json       Unreal authoring receipt (saved, reloaded and re-inspected takes)
  passes/NN/takes/<T>/render  isolated MRQ render (review.json + PNG frames)
  passes/NN/takes/<T>/clip    H.264 + reference-audio review clip and receipt
  passes/NN/takes/<T>/metrics.json   timing / legibility / motion evidence and protected checks
  passes/NN/board/            N-way review: grid.mp4, contact sheet, observation sheets, index.html
  passes/NN/notes/agent-K.json, human-K.json   observations and direction, attributed

Commands (run `explore.py COMMAND --help`):
  components   print the treatment vocabulary (what each component does, its parameters)
  init         copy the brief, analyse the reference audio, build or inspect the stage
  plan         validate a pass, enforce divergence, allocate take numbers, compile native plans
  run          author takes in Unreal, render, encode, measure and build the review board (resumable)
  reel         author a native review reel: one shot track holding every take of a pass
  observe      print the evidence an agent should look at before proposing the next pass
  note         file agent observations or human direction for a pass
  suggest      turn failed protected checks into proposed retimes, withholding changes and hybrids
  compose      draft a hybrid or variation that reuses components from named parent takes
  status       passes, takes, lineage and progress
  export-emotiongraph   write (and optionally run) the eMotionGraph filing for a pass
"""

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import treatment_spec as spec  # noqa: E402
from editor_job import run_job  # noqa: E402

EXPLORATION_SCHEMA = "ue-llm-toolkit.treatment-exploration.v1"
NOTES_SCHEMA = "ue-llm-toolkit.treatment-notes.v1"
VERDICTS = ("keep", "develop", "drop", "undecided")
VIEWING_MODES = ("normal-speed-playback", "listening", "frame-step", "sampled-frames", "full-size-still",
                 "metrics", "native-inspection", "contact-sheet")


class ExploreError(RuntimeError):
    pass


# --------------------------------------------------------------------------- files


def sha256_file(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity(path):
    path = Path(path)
    return {"path": str(path), "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_new(path, payload):
    """Write JSON to a path that must not exist yet (no step rewrites another's record)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(data)
    return path


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve()

    @property
    def identity_file(self):
        return self.root / "exploration.json"

    def load(self):
        if not self.identity_file.is_file():
            raise ExploreError(f"No exploration at {self.root}; run init first")
        record = read_json(self.identity_file)
        if record.get("schema") != EXPLORATION_SCHEMA:
            raise ExploreError("exploration.json has an unexpected schema")
        for name in ("brief", "measured_brief", "stage_receipt", "beats", "audio"):
            ref = record.get(name)
            if ref and sha256_file(self.root / ref["path"]) != ref["sha256"]:
                raise ExploreError(f"{ref['path']} changed after init; start a new exploration instead")
        return record

    def brief(self):
        return read_json(self.root / "stage" / "brief.measured.json")

    def pass_dir(self, number):
        return self.root / "passes" / f"{int(number):02d}"

    def passes(self):
        base = self.root / "passes"
        return sorted(int(p.name) for p in base.iterdir() if p.is_dir() and re.fullmatch(r"\d{2}", p.name)) \
            if base.is_dir() else []

    def plans(self, number):
        path = self.pass_dir(number) / "plans.json"
        return read_json(path) if path.is_file() else []

    def all_plans(self):
        return {plan["take"]: plan for number in self.passes() for plan in self.plans(number)}

    def next_pass(self):
        planned = [n for n in self.passes() if (self.pass_dir(n) / "plan.json").is_file()]
        return max(planned, default=0) + 1

    def treatments(self):
        out = {}
        for number in self.passes():
            plan_file = self.pass_dir(number) / "plan.json"
            if plan_file.is_file():
                for t in read_json(plan_file)["treatments"]:
                    out[spec.take_id(number, t["id"])] = t
        return out

    def rel(self, path):
        return Path(os.path.relpath(path, self.root)).as_posix()


# --------------------------------------------------------------------------- tools


def find_ffmpeg(explicit=None):
    from review_clip import media_tools
    ffprobe = Path(explicit).with_name("ffprobe" + Path(explicit).suffix) if explicit else None
    if ffprobe and ffprobe.is_file():
        return media_tools(explicit, str(ffprobe))
    return media_tools(None, "ffprobe")


def run_script(script, *args):
    command = [sys.executable, "-B", str(HERE / script), *map(str, args)]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise ExploreError(f"{script} failed ({result.returncode}): {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


# --------------------------------------------------------------------------- init


def cmd_init(args):
    ws = Workspace(args.workspace)
    if ws.identity_file.exists():
        raise ExploreError(f"{ws.identity_file} exists; an exploration is initialised once")
    source = Path(args.brief).resolve(strict=True)
    brief = read_json(source)
    spec.validate_brief(brief)
    audio = brief.get("audio")
    wav = (source.parent / audio["path"]).resolve(strict=True) if audio else None
    audio_sha256 = sha256_file(wav) if wav else None
    if audio and audio.get("sha256", audio_sha256) != audio_sha256:
        raise ExploreError("The reference WAV differs from the digest declared in the brief")
    ffmpeg, ffprobe = find_ffmpeg(args.ffmpeg)
    init_outputs = [ws.root / "brief.json", ws.root / "beats.json", ws.root / "stage" / "brief.measured.json",
                    *(ws.root / "stage" / f"stage-{op}.json" for op in ("build_stage", "inspect_stage"))]
    if any(path.resolve() in (source, wav) for path in init_outputs):
        raise ExploreError("The input brief and WAV must have paths distinct from the work files created by init")
    ws.root.mkdir(parents=True, exist_ok=True)
    # A failed init leaves only its own files (exploration.json is written last); clear them to retry.
    for leftover in init_outputs:
        if leftover.is_file():
            print(f"Removing {leftover.name} from an earlier incomplete init", file=sys.stderr)
            leftover.unlink()
    brief_copy = write_new(ws.root / "brief.json", brief)
    beats_ref = None
    if audio:
        local = ws.root / Path(audio["path"]).name
        if not local.exists():
            shutil.copyfile(wav, local)
        if sha256_file(local) != audio_sha256:
            raise ExploreError("The workspace already holds a different reference WAV")
        import audio_beats
        rate = spec.rate(brief["display_rate"], "display_rate")
        try:
            report = audio_beats.analyse(local, rate, audio["origin_frame"], hints=brief["beats"])
        except TypeError:  # older analyser without hint support
            report = audio_beats.analyse(local, rate, audio["origin_frame"])
        beats_ref = write_new(ws.root / "beats.json", report)
        for name, snap in (report.get("snapped") or {}).items():
            print(f"Beat {name}: brief frame {snap['hint_frame']}, nearest onset at {snap['frame_exact']:.2f} "
                  f"({snap['offset_ms']:+.1f} ms from the frame)", file=sys.stderr)
        for row in report.get("disagreements") or []:
            print(f"Note: {row}. The brief stays authoritative; listen and correct it if the detector is right.",
                  file=sys.stderr)
    stage_op = "build_stage" if args.build_stage else "inspect_stage"
    request = {"operation": stage_op, "project_file": str(Path(args.project).resolve(strict=True)), "brief": brief}
    if args.build_stage and audio:
        request["wav"] = str((ws.root / Path(audio["path"]).name).resolve())
    (ws.root / "stage").mkdir(exist_ok=True)
    receipt_path = ws.root / "stage" / f"stage-{stage_op}.json"
    run_job(args.editor, args.project, HERE / "treatment_stage.py", "UE_TOOLKIT_STAGE_REQUEST", request,
            receipt_path, timeout=args.timeout)
    measured = spec.apply_stage_receipt(brief, read_json(receipt_path))
    if audio:
        measured = {**measured, "audio": {**measured["audio"], "sha256": audio_sha256}}
    measured_path = write_new(ws.root / "stage" / "brief.measured.json", measured)
    record = {
        "schema": EXPLORATION_SCHEMA, "created": now(), "shot": brief["shot"],
        "project_file": str(Path(args.project).resolve()), "editor": str(Path(args.editor).resolve()),
        "brief": {"path": ws.rel(brief_copy), "sha256": sha256_file(brief_copy), "source": str(source)},
        "measured_brief": {"path": ws.rel(measured_path), "sha256": sha256_file(measured_path)},
        "stage_receipt": {"path": ws.rel(receipt_path), "sha256": sha256_file(receipt_path)},
        "beats": {"path": ws.rel(beats_ref), "sha256": sha256_file(beats_ref)} if beats_ref else None,
        "audio": ({"path": Path(audio["path"]).name, "sha256": audio_sha256}
                  if audio else None),
        "tools": {"ffmpeg": str(ffmpeg), "ffprobe": str(ffprobe), "python": sys.version.split()[0]},
        "slate": brief["shot"],
        "scope": "Engineering record of an exploration. Creative review is recorded only in human notes.",
    }
    write_new(ws.identity_file, record)
    print(ws.identity_file)


# --------------------------------------------------------------------------- plan


def resolve_lineage(ws, plan, number):
    """Check that variations and hybrids name existing parent takes and copy their components faithfully."""
    known = ws.treatments()
    report = {}
    feedback_views_by_take = {}
    for treatment in plan["treatments"]:
        origin = treatment["origin"]
        if origin["kind"] == "proposal":
            continue
        for parent in origin["parents"]:
            if parent not in known:
                raise ExploreError(f"Treatment {treatment['id']} names unknown parent take {parent}")
            if int(parent[:2]) >= number:
                raise ExploreError(f"Treatment {treatment['id']} can only descend from an earlier pass")
        if feedback := origin.get("render_feedback"):
            for source in feedback["sources"]:
                take = source["take"]
                parent_pass = int(take[:2])
                if take not in feedback_views_by_take:
                    feedback_views_by_take[take] = feedback_views(ws, parent_pass, takes=[take]).get(take)
                view = feedback_views_by_take[take]
                if view is None or feedback_source(view) != source:
                    raise ExploreError(f"{treatment['id']}: the rendered feedback for {take} changed; draft again")
                if not any(check["id"] == feedback["check"] for check in view["metrics"]["protected"]):
                    raise ExploreError(f"{treatment['id']}: no measured check {feedback['check']!r} for {take}")
        changes = []
        for index, use in enumerate(treatment["components"]):
            if "from" not in use:
                changes.append({"component": index, "use": use["use"], "source": "new"})
                continue
            source = known.get(use["from"]["take"])
            if use["from"]["take"] not in origin["parents"]:
                raise ExploreError(f"{treatment['id']} component {index} comes from a take outside its parents")
            parent_components = source["components"]
            if use["from"]["component"] >= len(parent_components):
                raise ExploreError(f"{treatment['id']} component {index}: parent has no such component")
            parent_use = parent_components[use["from"]["component"]]
            if parent_use["use"] != use["use"]:
                raise ExploreError(f"{treatment['id']} component {index} is {use['use']} but the parent's is "
                                   f"{parent_use['use']}")
            before, after = parent_use.get("params", {}), use.get("params", {})
            delta = {k: {"parent": before.get(k), "now": after.get(k)}
                     for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)}
            changes.append({"component": index, "use": use["use"], "source": use["from"], "changed_params": delta})
        if origin["kind"] == "variation" and not any("from" in use for use in treatment["components"]):
            raise ExploreError(f"Variation {treatment['id']} reuses nothing from {origin['parents'][0]}; "
                               "plan it as a new proposal instead")
        report[treatment["id"]] = changes
    return report


def cmd_plan(args):
    ws = Workspace(args.workspace)
    ws.load()
    brief = ws.brief()
    plan = read_json(args.pass_file)
    spec.validate_pass(plan, spec.digest(brief) if "brief_sha256" in plan else None)
    number = plan["pass"]
    target = ws.pass_dir(number)
    if (target / "plan.json").exists():
        raise ExploreError(f"Pass {number} is already planned; plan the next pass instead")
    if number != ws.next_pass():
        raise ExploreError(f"The next pass number is {ws.next_pass()}")
    divergence = spec.enforce_divergence(plan)
    lineage = resolve_lineage(ws, plan, number)
    first = max((p["take_number"] for p in ws.all_plans().values()), default=0) + 1
    plans = [spec.compile_treatment(t, brief, number, first + i) for i, t in enumerate(plan["treatments"])]
    stored = {**plan, "brief_sha256": spec.digest(brief)}
    planned_at = now()
    write_new(target / "plan.json", stored)
    write_new(target / "plan-report.json", {"pass": number, "planned": planned_at, "divergence": divergence,
                                            "lineage": lineage,
                                            "takes": [{"take": p["take"], "take_number": p["take_number"],
                                                       "sequence": p["sequence"]} for p in plans]})
    write_new(target / "plans.json", plans)
    for p in plans:
        print(f"{p['take']}  take {p['take_number']:03d}  {p['sequence']}  {p['provenance']['name']}")


# --------------------------------------------------------------------------- run


def take_dir(ws, plan):
    return ws.pass_dir(int(plan["take"][:2])) / "takes" / plan["take"]


def verify_stage_packages(ws, record, brief):
    from treatment_stage import RECEIPT_SCHEMA, package_file

    receipt = read_json(ws.root / record["stage_receipt"]["path"])
    if (receipt.get("schema"), receipt.get("status"), receipt.get("launcher_completion")) != (
            RECEIPT_SCHEMA, "succeeded", "verified"):
        raise ExploreError("The stage needs a verified inspection before authoring or rendering")
    project = Path(record["project_file"]).resolve(strict=True)
    if Path(receipt["project_file"]).resolve() != project:
        raise ExploreError("The stage was measured in a different project; inspect this project copy first")
    content = project.parent / "Content"
    for role, suffix in (("map", ".umap"), ("preset", ".uasset"), ("sound", ".uasset")):
        asset = brief["stage"].get(role)
        if asset is None:
            continue
        ref = receipt.get("packages", {}).get(role, {})
        path = package_file(content, asset, suffix)
        if (ref.get("object_path") != asset or not path.is_file() or sha256_file(path) != ref.get("sha256")):
            raise ExploreError(f"The stage {role} differs from its measured package ({asset}); "
                               "inspect the intended stage in a new exploration before running")


def author_pass(ws, record, number, plans, timeout):
    receipt = ws.pass_dir(number) / "author.json"
    if receipt.exists():
        result = read_json(receipt)
        if result.get("status") != "succeeded" or result.get("launcher_completion") != "verified":
            raise ExploreError(f"{receipt} is not a verified authoring receipt; inspect it and remove the "
                               "half-made takes from the project before retrying in a new pass")
        return result
    request = {"operation": "author", "project_file": record["project_file"],
               "takes": [{"plan": p, "slate": record["slate"]} for p in plans]}
    return run_job(record["editor"], record["project_file"], HERE / "treatment_author.py",
                   "UE_TOOLKIT_AUTHOR_REQUEST", request, receipt, timeout=timeout)


def render_take(ws, record, plan, brief, timeout, no_cef=True):
    folder = take_dir(ws, plan)
    manifest = folder / "render" / "review.json"
    if manifest.exists():
        data = read_json(manifest)
        if data.get("status") == "succeeded" and data.get("launcher_completion") == "verified":
            return manifest
        raise ExploreError(f"{manifest} is not a verified render; move it aside to re-render")
    folder.mkdir(parents=True, exist_ok=True)
    request = {"project_file": record["project_file"], "map": plan["map"], "sequence": plan["sequence"],
               "preset": brief["stage"]["preset"], "start_frame": plan["frame_range"]["start_frame"],
               "end_frame_exclusive": plan["frame_range"]["end_frame_exclusive"],
               "run_dir": (folder / "render").as_posix()}
    request_file = folder / "render-request.json"
    if not request_file.exists():
        write_new(request_file, request)
    from run_review import run as run_review
    return run_review(Path(record["editor"]), request_file, timeout, local_ddc=True, no_cef=no_cef)


def clip_take(ws, record, plan, brief):
    folder = take_dir(ws, plan)
    receipt = folder / "clip" / "review-clip.json"
    if receipt.exists():
        return receipt
    from review_clip import build_clip
    audio = brief.get("audio")
    wav = ws.root / Path(audio["path"]).name if audio else None
    return build_clip(folder / "render" / "review.json", folder / "clip",
                      audio_file=wav, audio_origin_frame=audio["origin_frame"] if audio else None,
                      ffmpeg=record["tools"]["ffmpeg"], ffprobe=record["tools"]["ffprobe"])


def measure_take(ws, record, plan, ocr):
    folder = take_dir(ws, plan)
    output = folder / "metrics.json"
    if output.exists():
        return output
    if not (HERE / "treatment_metrics.py").is_file():
        print("treatment_metrics.py is not installed; skipping measurement", file=sys.stderr)
        return None
    args = ["--render", folder / "render", "--brief", ws.root / "stage" / "brief.measured.json",
            "--take", plan["take"], "--output", output, "--ffmpeg", record["tools"]["ffmpeg"]]
    if not ocr:
        args.append("--no-ocr")
    run_script("treatment_metrics.py", *args)
    return output


def cmd_run(args):
    ws = Workspace(args.workspace)
    record = ws.load()
    brief = ws.brief()
    number = args.pass_number
    plans = ws.plans(number)
    if not plans:
        raise ExploreError(f"Pass {number} has no compiled plans; run plan first")
    from review_board import authored_takes, compiled_plans
    from treatment_stage import package_file

    pass_record = spec.validate_pass(read_json(ws.pass_dir(number) / "plan.json"), spec.digest(brief))
    if pass_record["pass"] != number:
        raise ExploreError(f"Requested pass {number} differs from the stored pass {pass_record['pass']}")
    treatments = {spec.take_id(number, t["id"]): t for t in pass_record["treatments"]}
    compiled = compiled_plans(plans, treatments, brief, spec.beat_table(brief))
    for plan in plans:
        if (plan["map"] != brief["stage"]["map"] or plan["sound"] != brief["stage"].get("sound")
                or plan["tick_resolution"] != brief["tick_resolution"]
                or plan["audio_origin_frame"] != brief.get("audio", {}).get("origin_frame", 0)
                or plan["sequence"] != spec.take_sequence(brief, plan["take_number"])):
            raise ExploreError(f"{plan['take']}: compiled plan differs from the measured stage, clock or take path")
    unknown = set(args.take or ()) - compiled.keys()
    if unknown:
        raise ExploreError(f"Unknown take ids for pass {number}: {', '.join(sorted(unknown))}")
    selected = [p for p in plans if not args.take or p["take"] in args.take]
    verify_stage_packages(ws, record, brief)
    author = author_pass(ws, record, number, plans, args.timeout)
    authored = authored_takes(author, [p["take"] for p in selected], compiled)
    content = Path(record["project_file"]).parent / "Content"
    for plan in selected:
        path = package_file(content, plan["sequence"], ".uasset")
        if not path.is_file() or sha256_file(path) != authored[plan["take"]]["package_sha256"]:
            raise ExploreError(f"{plan['take']}: saved sequence differs from its authored package; "
                               "keep the artist edit on a separate take before running again")
        print(f"{plan['take']}: rendering", flush=True)
        render_take(ws, record, plan, brief, args.timeout, no_cef=not args.allow_cef)
        print(f"{plan['take']}: encoding review clip", flush=True)
        clip_take(ws, record, plan, brief)
        print(f"{plan['take']}: measuring", flush=True)
        measure_take(ws, record, plan, not args.no_ocr)
    if args.no_board:
        return
    board = next_board(ws, number)
    if board is None:
        return
    if (HERE / "review_board.py").is_file():
        print("building review board", flush=True)
        run_script("review_board.py", "--pass-dir", ws.pass_dir(number), "--brief",
                   ws.root / "stage" / "brief.measured.json", "--output-dir", board,
                   "--ffmpeg", record["tools"]["ffmpeg"])
        print(board / "index.html")


def boards(ws, number):
    folder = ws.pass_dir(number)
    found = [p for p in folder.glob("board*") if p.is_dir() and re.fullmatch(r"board(-\d+)?", p.name)]
    return sorted(found, key=lambda p: int(p.name.split("-")[1]) if "-" in p.name else 1)


def latest_board(ws, number):
    found = boards(ws, number)
    return found[-1] if found else None


def next_board(ws, number):
    """The folder for a new board, or None when the latest board is newer than every take input."""
    latest = latest_board(ws, number)
    if latest is None:
        return ws.pass_dir(number) / "board"
    manifest = latest / "board.json"
    inputs = [p for plan in ws.plans(number) for p in (take_dir(ws, plan) / "metrics.json",
                                                         take_dir(ws, plan) / "clip" / "review-clip.json") if p.is_file()]
    if manifest.is_file() and all(p.stat().st_mtime <= manifest.stat().st_mtime for p in inputs):
        return None
    print(f"{latest.name} predates newer take evidence; writing a new board beside it", file=sys.stderr)
    return ws.pass_dir(number) / f"board-{len(boards(ws, number)) + 1}"


# --------------------------------------------------------------------------- reel


def cmd_reel(args):
    ws = Workspace(args.workspace)
    record = ws.load()
    brief = ws.brief()
    number = args.pass_number
    plans = ws.plans(number)
    takes = [p for p in plans if not args.take or p["take"] in args.take]
    if not takes:
        raise ExploreError("No takes selected for the reel")
    name = f"{brief['shot']}_Reel_P{number:02d}"
    reel = f"{brief['stage']['content_path']}/{name}.{name}"
    receipt = ws.pass_dir(number) / "reel.json"
    request = {"operation": "reel", "project_file": record["project_file"], "reel": reel,
               "gap_frames": args.gap, "display_rate": brief["display_rate"],
               "takes": [{"take": p["take"], "sequence": p["sequence"],
                          "frames": p["frame_range"]["end_frame_exclusive"] - p["frame_range"]["start_frame"],
                          "label": f"{p['take']} {p['provenance']['name']}"} for p in takes]}
    result = run_job(record["editor"], record["project_file"], HERE / "treatment_author.py",
                     "UE_TOOLKIT_AUTHOR_REQUEST", request, receipt, timeout=args.timeout)
    print(result["reel"]["sequence"])


# --------------------------------------------------------------------------- observe / note


def load_metrics(ws, plan):
    path = take_dir(ws, plan) / "metrics.json"
    return read_json(path) if path.is_file() else None


def carry_over(ws, plan, treatment, beat):
    """Compare a child take with the parents it borrowed components from, on the borrowed qualities.

    buildup qualities are judged by when the title becomes readable (later is more withheld) and by
    the restraint index; landing qualities by the hit and lock timing relative to the beat.
    """
    metrics = load_metrics(ws, plan)
    rows = []
    for use in treatment["components"]:
        source = use.get("from")
        if not source:
            continue
        parent_plan = ws.all_plans().get(source["take"])
        parent = load_metrics(ws, parent_plan) if parent_plan else None
        qualities = spec.COMPONENTS[use["use"]].qualities
        for role, fields in (("buildup", ("readable", "restraint")), ("landing", ("hit", "lock"))):
            if role not in qualities:
                continue
            for field in fields:
                def value(m):
                    if not m:
                        return None
                    if field == "restraint":
                        return (m.get("restraint") or {}).get(beat)
                    return ((m.get("relative") or {}).get(beat) or {}).get(field)
                rows.append({"component": use["use"], "quality": f"{role}: {qualities[role]}", "measure": field,
                             "parent": source["take"], "parent_value": value(parent), "child_value": value(metrics)})
    return rows


def cmd_observe(args):
    ws = Workspace(args.workspace)
    ws.load()
    brief = ws.brief()
    number = args.pass_number
    plan_record = read_json(ws.pass_dir(number) / "plan.json")
    lines = [f"PASS {number}: {plan_record['question']}", f"Brief intent: {brief['intent']}",
             f"Beats: {json.dumps(spec.beat_table(brief))}", ""]
    summary = {"pass": number, "question": plan_record["question"], "takes": []}
    treatments = {t["id"]: t for t in plan_record["treatments"]}
    for plan in ws.plans(number):
        t = treatments[plan["take"].split("-", 1)[1]]
        metrics = load_metrics(ws, plan)
        folder = take_dir(ws, plan)
        board = latest_board(ws, number)
        look = [str(p) for p in sorted(board.glob(f"observation-{plan['take']}*.png"))] if board else []
        entry = {"take": plan["take"], "name": t["name"], "intent": t["intent"], "watch_for": t.get("watch_for"),
                 "components": [c["use"] for c in t["components"]], "origin": t["origin"],
                 "clip": str(folder / "clip" / "review.mp4"), "look_at": look}
        lines.append(f"[{plan['take']}] {t['name']} — {t['intent']}")
        lines.append(f"    components: {', '.join(entry['components'])}; origin: {t['origin']['kind']}")
        if t.get("watch_for"):
            lines.append(f"    watch for: {t['watch_for']}")
        if metrics:
            entry["events"] = metrics.get("events")
            entry["relative"] = metrics.get("relative")
            entry["restraint"] = metrics.get("restraint")
            entry["protected"] = [{k: c.get(k) for k in ("id", "status", "expected", "observed")}
                                  for c in metrics.get("protected", [])]
            lines.append(f"    events: {json.dumps(metrics.get('events'))}  relative: {json.dumps(metrics.get('relative'))}")
            lines.append(f"    restraint: {json.dumps(metrics.get('restraint'))}")
            for check in entry["protected"]:
                lines.append(f"    protected {check['id']}: {check['status']} (expected {check['expected']}, "
                             f"observed {check['observed']})")
        else:
            lines.append("    not measured yet")
        if t["origin"]["kind"] != "proposal":
            beat = "downbeat" if "downbeat" in brief["beats"] else next(iter(brief["beats"]))
            entry["carry_over"] = carry_over(ws, plan, t, beat)
            for row in entry["carry_over"]:
                lines.append(f"    carries {row['quality']} from {row['parent']} ({row['component']}): "
                             f"{row['measure']} parent {row['parent_value']} -> this take {row['child_value']}")
        for path in look:
            lines.append(f"    look: {path}")
        summary["takes"].append(entry)
        lines.append("")
    board_dir = latest_board(ws, number)
    board_manifest = board_dir / "board.json" if board_dir else None
    if board_manifest and board_manifest.is_file():
        board = read_json(board_manifest)
        for row in board.get("dispersion", {}).get("near_duplicates", []) if isinstance(board.get("dispersion"), dict) else []:
            lines.append(f"Near-duplicate in output space: {row}")
        summary["board"] = str(board_manifest.parent / "index.html")
        lines.append(f"Board: {summary['board']}")
    lines.append("")
    lines.append("Before proposing the next pass: watch every clip at normal speed with sound (or the grid), "
                 "then record what each take does well and what it gives away. Measurements are evidence, "
                 "not verdicts; agent notes are not direction.")
    print(json.dumps(summary, indent=2) if args.json else "\n".join(lines))


def validate_notes(notes, plans, pass_number=None):
    """Validate treatment notes with the same rules the review board's export uses."""
    from review_board import validate_notes as board_validate
    board_validate(notes, {p["take"]: len(p["provenance"]["components"]) for p in plans}, pass_number)


def cmd_note(args):
    ws = Workspace(args.workspace)
    ws.load()
    number = args.pass_number
    notes = read_json(args.notes)
    validate_notes(notes, ws.plans(number), number)
    kind = notes["recorded_by"]["type"]
    if kind == "human" and not args.i_am_the_director:
        raise ExploreError("Human direction must be filed by the person who gave it (pass --i-am-the-director). "
                           "An agent files its own observations with recorded_by.type 'agent'.")
    folder = ws.pass_dir(number) / "notes"
    folder.mkdir(parents=True, exist_ok=True)
    index = len(list(folder.glob(f"{kind}-*.json"))) + 1
    path = write_new(folder / f"{kind}-{index}.json", {**notes, "recorded_at": notes.get("recorded_at") or now(),
                                                       "source_sha256": sha256_file(args.notes)})
    print(path)


# --------------------------------------------------------------------------- compose


def cmd_compose(args):
    """Draft a hybrid or variation treatment from explicit parent components (aspects chosen, not merged)."""
    ws = Workspace(args.workspace)
    ws.load()
    known = ws.treatments()
    sources = []
    for item in args.take_component:
        take, colon, index = item.partition(":")
        if not colon or not index.isdecimal():
            raise ExploreError(f"Expected TAKE:INDEX, got {item!r}")
        sources.append((take, int(index)))
    changes = []
    for assignment in args.set or []:
        target, equals, value = assignment.partition("=")
        index, dot, name = target.partition(".")
        if not equals or not dot or not index.isdecimal() or not name:
            raise ExploreError(f"Expected INDEX.PARAM=JSON, got {assignment!r}")
        changes.append((int(index), name, json.loads(value)))
    treatment = compose_treatment(known, sources, changes, args.id, args.name, args.intent, args.reason, by=args.by,
                                  additions=[json.loads(item) for item in args.add or []])
    if args.direction:
        treatment["origin"]["direction"] = args.direction
    if args.mechanism:
        treatment["mechanism"] = args.mechanism
    if args.watch_for:
        treatment["watch_for"] = args.watch_for
    spec.validate_treatment(treatment, f"treatment {args.id}")
    # Compile against the brief now so a conflict is caught before the pass is planned.
    spec.compile_treatment(treatment, ws.brief(), ws.next_pass(), 999)
    print(json.dumps(treatment, indent=2))


def compose_treatment(known, sources, changes, tid, name, intent, reason, *, by="agent", additions=()):
    components, parents = [], []
    for take, index in sources:
        if take not in known:
            raise ExploreError(f"Unknown take {take}")
        options = known[take]["components"]
        if not 0 <= index < len(options):
            raise ExploreError(f"{take} has no component {index}")
        use = copy.deepcopy(options[index])
        use["from"] = {"take": take, "component": index}
        components.append(use)
        if take not in parents:
            parents.append(take)
    for index, param, value in changes:
        if not 0 <= index < len(components):
            raise ExploreError(f"No borrowed component {index} to change")
        components[index].setdefault("params", {})[param] = value
    components.extend(additions)
    return {"id": tid, "name": name, "intent": intent, "components": components,
            "origin": {"kind": "hybrid" if len(parents) >= 2 else "variation", "by": by,
                       "parents": parents, "reason": reason}}


# --------------------------------------------------------------------------- suggest

TIME_PARAMS = {"camera.push": "arrive", "camera.punch": "at", "camera.rack": "land", "camera.orbit": "arrive",
               "type.converge": "land", "type.rise": "land", "type.stand": "land", "light.flag_sweep": "clear",
               "light.key_swell": "at"}
# How to withhold the read longer with each buildup component: (param, factor or delta, explanation)
WITHHOLD = {
    "type.converge": ("spread", 1.35, "start the letters further apart"),
    "camera.push": ("distance", 1.4, "start the camera further back"),
    "camera.rack": ("soft_cm", 0.6, "hold focus nearer the lens"),
    "light.key_swell": ("floor", 0.5, "start the light lower"),
    "light.flag_sweep": ("creep", 0.5, "creep the shadow edge less before the release"),
    "camera.orbit": ("angle", 1.3, "start further round the arc"),
    "type.stand": ("stagger", 0.5, "stand the letters closer together in time"),
}


def shift_time(value, delta, beats):
    frame = spec.resolve_time(value, beats, "time")
    for name, at in sorted(beats.items(), key=lambda item: item[1]):
        if isinstance(value, str) and value.split("+")[0].split("-")[0] == name:
            offset = frame + delta - at
            return name if offset == 0 else f"{name}{offset:+d}"
    return frame + delta


def feedback_views(ws, number, *, takes=None):
    from review_board import load_pass

    plans = ws.plans(number)
    if not plans:
        raise ExploreError(f"Pass {number} has no compiled plans; run plan first")
    measured = []
    for plan in plans:
        take = plan["take"]
        if takes is not None and take not in takes:
            continue
        directory = take_dir(ws, plan)
        if not (directory / "metrics.json").is_file():
            continue
        if not (directory / "render" / "frames").is_dir():
            raise ExploreError(f"{take}: feedback needs the original render frames; use the complete workspace")
        measured.append(take)
    if not measured:
        return {}
    loaded = load_pass(ws.pass_dir(number), ws.root / "stage" / "brief.measured.json", takes=measured)
    return {view["take"]: view for view in loaded["takes"]}


def feedback_source(view):
    return {"take": view["take"], "metrics_sha256": view["metrics_id"]["sha256"],
            "render_sha256": view["manifest_id"]["sha256"]}


def suggest_for_pass(ws, number):
    brief = ws.brief()
    beats = spec.beat_table(brief)
    views = feedback_views(ws, number)
    known = {take: view["treatment"] for take, view in views.items()}
    out = []
    signatures = set()
    next_pass = ws.next_pass()

    def emit(sources, changes, take, check, finding, label, evidence):
        parents = list(dict.fromkeys(parent for parent, _ in sources))
        hybrid = len(parents) > 1
        tid = f"{'H' if hybrid else 'V'}{len(out) + 1}"
        name = f"{known[take]['name']} — {label}"[:80]
        treatment = compose_treatment(known, sources, changes, tid, name,
                                      known[take]["intent"], finding)
        treatment["origin"]["render_feedback"] = {
            "check": check["id"], "sources": [feedback_source(views[parent]) for parent in parents],
        }
        try:
            compiled = spec.compile_treatment(treatment, brief, next_pass, 999)
        except spec.SpecError:
            return False  # A conflicting or out-of-range guess is not an executable proposal.
        signature = spec.digest(compiled["bindings"])
        if signature in signatures or signature == spec.digest(views[take]["plan"]["bindings"]):
            return False
        signatures.add(signature)
        args = []
        for parent, index in sources:
            args += ["--take-component", f"{parent}:{index}"]
        for index, param, value in changes:
            args += ["--set", f"{index}.{param}={json.dumps(value)}"]
        args += ["--id", tid, "--name", name, "--intent", treatment["intent"], "--reason", finding]
        out.append({"id": tid, "take": take, "finding": finding,
                    "evidence": {**evidence, "check": check},
                    "suggestion": f"{'Hybrid' if hybrid else 'Variation'}: {label}",
                    "treatment": treatment, "compose": args})
        return True

    for take, view in views.items():
        components = known[take]["components"]
        sources = [(take, index) for index in range(len(components))]
        metrics = view["metrics"]
        checks = {check["id"]: check for check in metrics["protected"]}
        for source in brief["protected"]:
            check = checks[source["id"]]
            if check.get("status") != "fail":
                continue
            kind, at = source["kind"], source.get("beat")
            if kind == "peak_motion_near":
                peak = (metrics.get("events") or {}).get("peak")
                if peak is None:
                    continue
                hit = peak - beats[at]
                for index, use in enumerate(components):
                    param = TIME_PARAMS.get(use["use"])
                    if param is None or "landing" not in spec.COMPONENTS[use["use"]].qualities:
                        continue
                    supplied = use.get("params", {}).get(param, spec.COMPONENTS[use["use"]].params[param].default)
                    new = shift_time(supplied, -hit, beats)
                    emit(sources, [(index, param, new)], take, check,
                         f"Strongest visual change was {hit:+d} frames from {at}. "
                         f"Test whether shifting {use['use']}.{param} moves the hit.",
                         f"{use['use']} retimed", {"relative_hit": hit})
            elif kind == "not_legible_before":
                readable = metrics["events"].get("first_readable")
                if readable is None:
                    continue
                offset = readable - beats[at]
                for index, use in enumerate(components):
                    rule = WITHHOLD.get(use["use"])
                    if rule is None:
                        continue
                    param, factor, why = rule
                    current = view["plan"]["provenance"]["components"][index]["params"][param]
                    limit = spec.COMPONENTS[use["use"]].params[param]
                    new = current * factor
                    if limit.maximum is not None:
                        new = min(new, limit.maximum)
                    if limit.minimum is not None:
                        new = max(new, limit.minimum)
                    new = int(round(new)) if limit.kind == "int" else round(new, 3)
                    if new != current:
                        emit(sources, [(index, param, new)], take, check,
                             f"OCR first read was {offset:+d} frames from {at}. Test whether we can {why}.",
                             f"withheld via {use['use']}", {"relative_readable": offset})
                suggest_buildup(emit, views, take, sources, check, at, beats[at], readable)
    return out


def suggest_buildup(emit, views, take, sources, check, beat, at, first_read):
    donors = []
    for donor, view in views.items():
        metrics = view["metrics"]
        first = metrics["events"].get("first_readable")
        by_id = {row["id"]: row["status"] for row in metrics["protected"]}
        if (donor == take or first is None or first <= first_read or by_id[check["id"]] != "pass"
                or metrics["events"].get("readable") is None
                or any(row["status"] != "pass" for row in metrics["protected"]
                       if row["kind"] in ("legible_by", "legible_hold"))):
            continue
        donors.append((first, donor, view))
    for first, donor, view in sorted(donors, key=lambda row: (-row[0], row[1])):
        for index, use in enumerate(view["treatment"]["components"]):
            if "buildup" not in spec.COMPONENTS[use["use"]].qualities:
                continue
            if emit([(donor, index), *sources], [], take, check,
                    f"OCR first read: {take} at {beat}{first_read - at:+d}, {donor} at {beat}{first - at:+d}. "
                    f"Test {donor}'s {use['use']} with the original treatment intact.",
                    f"{donor} {use['use']} into {take}",
                    {"donor_relative_readable": first - at, "relative_readable": first_read - at}):
                return


def cmd_suggest(args):
    ws = Workspace(args.workspace)
    ws.load()
    rows = suggest_for_pass(ws, args.pass_number)
    if args.select:
        selection = set(args.select)
        unknown = selection - {row["id"] for row in rows}
        if unknown:
            raise ExploreError(f"Unknown proposal ids: {', '.join(sorted(unknown))}")
        rows = [row for row in rows if row["id"] in selection]
    if args.draft:
        draft = {"schema": spec.PASS_SCHEMA, "pass": ws.next_pass(),
                 "question": f"Which of these changes addresses the measured misses in pass {args.pass_number}?",
                 "brief_sha256": spec.digest(ws.brief()), "treatments": [row["treatment"] for row in rows]}
        spec.validate_pass(draft)
        spec.enforce_divergence(draft)
        print(write_new(args.draft, draft))
        return
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("No runnable proposals from the available measurements.")
    for row in rows:
        print(f"[{row['id']} from {row['take']}] {row['finding']}\n    {row['suggestion']}")
    if rows:
        print("\nUse --draft PATH and optional repeated --select ID to write a pass with its evidence lineage.")


# --------------------------------------------------------------------------- status


def cmd_status(args):
    ws = Workspace(args.workspace)
    record = ws.load()
    print(f"Exploration {record['shot']} — {ws.root}")
    treatments = ws.treatments()
    for number in ws.passes():
        folder = ws.pass_dir(number)
        plan = read_json(folder / "plan.json") if (folder / "plan.json").is_file() else None
        print(f"\nPass {number:02d}: {plan['question'] if plan else '(not planned)'}")
        for p in ws.plans(number):
            t = take_dir(ws, p)
            state = [name for name, ok in (
                ("authored", (folder / "author.json").is_file()),
                ("rendered", (t / "render" / "review.json").is_file()),
                ("clip", (t / "clip" / "review-clip.json").is_file()),
                ("measured", (t / "metrics.json").is_file())) if ok]
            origin = treatments[p["take"]]["origin"]
            lineage = "" if origin["kind"] == "proposal" else f"  <- {origin['kind']} of {', '.join(origin['parents'])}"
            print(f"  {p['take']:7s} take {p['take_number']:03d}  {p['provenance']['name']:14s} "
                  f"[{', '.join(state) or 'planned'}]{lineage}")
        notes = sorted((folder / "notes").glob("*.json")) if (folder / "notes").is_dir() else []
        for n in notes:
            print(f"  notes: {n.name}")
        board = latest_board(ws, number)
        if board and (board / "index.html").is_file():
            print(f"  board: {board / 'index.html'}")


# --------------------------------------------------------------------------- eMotionGraph


def cmd_export_emotiongraph(args):
    """Write the filing plan for a pass: evidence, editable takes, clips, treatments, notes, hybrids.

    eMotionGraph keeps authority explicit: agent observations become agent-authored reviews,
    human direction becomes human feedback, and a hybrid is recorded through a synthesis map
    whose decision stays 'recommended' until a person approves a selection there.
    """
    ws = Workspace(args.workspace)
    record = ws.load()
    number = args.pass_number
    folder = ws.pass_dir(number)
    plans = ws.plans(number)
    treatments = ws.treatments()
    author = read_json(folder / "author.json")
    authored = {t["take"]: t for t in author["takes"]}
    project = Path(record["project_file"]).parent / "Content"
    out = folder / "emotiongraph"
    if (out / "filing.json").exists():
        raise ExploreError(f"{out / 'filing.json'} exists; the export is written once")
    out.mkdir(parents=True, exist_ok=True)  # emotiongraph_filing.py may already have written filed.json here
    takes = []
    for plan in plans:
        t = treatments[plan["take"]]
        package = project / (plan["sequence"].split(".", 1)[0].removeprefix("/Game/") + ".uasset")
        tdir = take_dir(ws, plan)
        dims = {"camera": "structure", "type": "structure", "light": "occlusion"}
        dimension = "pacing" if t["origin"]["kind"] != "proposal" else \
            dims.get(t["components"][0]["use"].split(".", 1)[0], "transition-state")
        takes.append({
            "take": plan["take"], "take_number": plan["take_number"], "name": t["name"],
            "sequence_package": str(package), "package_sha256": authored[plan["take"]]["package_sha256"],
            "frames": str(tdir / "render" / "frames"), "clip": str(tdir / "clip" / "review.mp4"),
            "clip_receipt": str(tdir / "clip" / "review-clip.json"),
            "metrics": str(tdir / "metrics.json") if (tdir / "metrics.json").is_file() else None,
            "concept": {"title": f"{plan['take']} {t['name']}", "premise": t["intent"][:600],
                        "mechanism": t.get("mechanism", ""), "watch_for": t.get("watch_for", ""),
                        "authority": {"actor": t["origin"]["by"], "type": "agent" if t["origin"]["by"] == "agent" else "human"}},
            "treatment": {"idea": t["intent"][:600], "audience_relationship": (t.get("mechanism") or t["intent"])[:600],
                          "dimension": dimension},
            "origin": t["origin"],
        })
    brief = ws.brief()
    passages = out / "passages"
    passages.mkdir(exist_ok=True)
    candidates = []
    for i, x in enumerate(takes):
        # Re-mux to fresh bytes (no metadata) so a sealed packet cannot be matched to the clips by hash.
        passage = passages / f"passage-{i + 1:02d}.mp4"
        if not passage.exists():
            subprocess.run([record["tools"]["ffmpeg"], "-nostdin", "-v", "error", "-i", x["clip"], "-map", "0",
                            "-c", "copy", "-map_metadata", "-1", "-fflags", "+bitexact", str(passage)], check=True)
        candidates.append({"id": f"cand-{i + 1}", "take": x["take"], "passage": str(passage.resolve())})
    blind = {"schema": "emotiongraph.blind_review.v1", "id": f"{record['shot']}-pass-{number:02d}",
             "question": read_json(folder / "plan.json")["question"],
             "brief": brief["intent"],
             "instructions": "Watch each passage at normal speed with sound. Note what it does to the read of the "
                             "title before the downbeat and how the downbeat lands. Judge each on its own terms.",
             "candidates": [{"id": c["id"], "passage": c["passage"]} for c in candidates]}
    key = {c["id"]: c["take"] for c in candidates}
    filing = {
        "schema": "ue-llm-toolkit.emotiongraph-filing.v1", "pass": number, "shot": record["shot"],
        "ledger_rules": [
            "Engineering exercises and synthetic stages are never creative evidence or references.",
            "Agent observations are filed as agent-authority reviews; only human notes become feedback.",
            "Hybrids are recorded with a synthesis map whose decision stays 'recommended' (agent).",
            "Unreal stays an unreviewed execution route in eMotionGraph until the user adopts this runner.",
        ],
        "evidence": [identity(ws.root / record["brief"]["path"]), identity(ws.root / record["measured_brief"]["path"]),
                     identity(ws.root / record["stage_receipt"]["path"]),
                     *( [identity(ws.root / record["beats"]["path"])] if record.get("beats") else []),
                     identity(folder / "plan.json"), identity(folder / "author.json")],
        "takes": takes,
        "notes": [str(p) for p in sorted((folder / "notes").glob("*.json"))] if (folder / "notes").is_dir() else [],
        "blind_review_manifest": "blind-review.json (seal with eMotionGraph blind_review.py seal)",
        "blind_review_key": "blind-review-key.json (keep away from reviewers)",
    }
    write_new(out / "filing.json", filing)
    write_new(out / "blind-review.json", blind)
    write_new(out / "blind-review-key.json", key)
    hybrids = [x for x in takes if x["origin"]["kind"] == "hybrid"]
    if hybrids:
        smap = {"schema": "emotiongraph.synthesis-map/1", "candidates": [], "qualities": [], "statements": [],
                "note": "Skeleton: fill parent witnesses (normal-speed-playback-with-audio) and human statements "
                        "with their evidence ids before running synthesis_map.py check."}
        for x in takes:
            smap["candidates"].append({"id": x["take"], "kind": "synthesis" if x in hybrids else "candidate",
                                       "artifact_sha256": x["package_sha256"]})
        for h in hybrids:
            for use in treatments[h["take"]]["components"]:
                if "from" in use:
                    smap["qualities"].append({"candidate": h["take"], "quality": use["use"],
                                              "parent": use["from"]["take"],
                                              "carried_by": {"construction": "native-reauthor",
                                                             "controls": [use["use"]]}})
        write_new(out / "synthesis-map.json", smap)
    print(out / "filing.json")


# --------------------------------------------------------------------------- components


def cmd_components(args):
    table = {name: c.describe() for name, c in sorted(spec.COMPONENTS.items())}
    if args.json:
        print(json.dumps(table, indent=2))
        return
    for name, info in table.items():
        print(f"{name}\n    {info['summary']}\n    roles: {', '.join(info['roles'])}; qualities: {info['qualities']}")
        for pname, p in info["params"].items():
            extra = f" [{p.get('minimum')}..{p.get('maximum')}]" if "minimum" in p else ""
            extra += f" choices {p['choices']}" if "choices" in p else ""
            print(f"      {pname} ({p['kind']}, default {p['default']!r}{extra}): {p['doc']}")
        print()


# --------------------------------------------------------------------------- CLI


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            # Windows pipes default to a legacy code page; treatment text is UTF-8.
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("components", help="Print the treatment vocabulary")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_components)

    p = sub.add_parser("init", help="Start an exploration")
    p.add_argument("--workspace", required=True)
    p.add_argument("--brief", required=True)
    p.add_argument("--project", required=True, help=".uproject of a trusted project copy")
    p.add_argument("--editor", required=True, help="UnrealEditor-Cmd executable")
    stage = p.add_mutually_exclusive_group(required=True)
    stage.add_argument("--build-stage", action="store_true", help="Create the stage map, preset and sound")
    stage.add_argument("--inspect-stage", action="store_true", help="Measure an existing stage map")
    p.add_argument("--ffmpeg", help="FFmpeg executable with libx264 (its ffprobe sibling is used)")
    p.add_argument("--timeout", type=int, default=900)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("plan", help="Validate and compile a pass")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass-file", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="Author, render, encode, measure and review a pass")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass", dest="pass_number", type=int, required=True)
    p.add_argument("--take", action="append", help="Limit to these take ids")
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--no-board", action="store_true")
    p.add_argument("--allow-cef", action="store_true", help="Keep the embedded browser enabled in render processes")
    p.add_argument("--timeout", type=int, default=900)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("reel", help="Author a native review reel of a pass")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass", dest="pass_number", type=int, required=True)
    p.add_argument("--take", action="append")
    p.add_argument("--gap", type=int, default=12, help="Black frames between takes")
    p.add_argument("--timeout", type=int, default=900)
    p.set_defaults(func=cmd_reel)

    p = sub.add_parser("observe", help="Summarise a pass for review")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass", dest="pass_number", type=int, required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_observe)

    p = sub.add_parser("note", help="File agent observations or human direction")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass", dest="pass_number", type=int, required=True)
    p.add_argument("--notes", required=True)
    p.add_argument("--i-am-the-director", action="store_true",
                   help="Required for human notes: confirms a person, not an agent, is filing their own direction")
    p.set_defaults(func=cmd_note)

    p = sub.add_parser("compose", help="Draft a hybrid or variation from parent components")
    p.add_argument("--workspace", required=True)
    p.add_argument("--take-component", action="append", required=True, metavar="TAKE:INDEX")
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--intent", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--by", choices=spec.AUTHORS, default="agent",
                   help="Who proposed it (a label only: proposals never carry human authority in records)")
    p.add_argument("--direction", help="Reference to the human note this follows")
    p.add_argument("--mechanism")
    p.add_argument("--watch-for")
    p.add_argument("--set", action="append", metavar="INDEX.PARAM=JSON")
    p.add_argument("--add", action="append", metavar="COMPONENT_JSON", help="A new component (no parent)")
    p.set_defaults(func=cmd_compose)

    p = sub.add_parser("suggest", help="Turn failed protected checks into proposed variations and hybrids")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass", dest="pass_number", type=int, required=True)
    output = p.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--draft", help="Write a new next-pass JSON with the selected proposals and evidence digests")
    p.add_argument("--select", action="append", metavar="ID", help="Keep only these proposal ids")
    p.set_defaults(func=cmd_suggest)

    p = sub.add_parser("status", help="Show passes, takes and lineage")
    p.add_argument("--workspace", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("export-emotiongraph", help="Write the eMotionGraph filing for a pass")
    p.add_argument("--workspace", required=True)
    p.add_argument("--pass", dest="pass_number", type=int, required=True)
    p.set_defaults(func=cmd_export_emotiongraph)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except (ExploreError, spec.SpecError, OSError, ValueError, RuntimeError, KeyError) as error:
        parser.exit(1, f"{type(error).__name__}: {error}\n")


if __name__ == "__main__":
    main()
