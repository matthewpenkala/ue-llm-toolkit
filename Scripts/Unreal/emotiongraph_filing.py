"""File one exploration pass into a private eMotionGraph ledger with explicit authority.

Uses only eMotionGraph's existing commands (workflow.py ingest-file / register-artifact and
emotiongraph.py add / validate). For each take of the pass it records:

  concept     the treatment's premise, mechanism and what to watch for (authority of its author)
  artifact    the saved Level Sequence take, its PNG frame tree and its review clip, with sources
  artifact    a treatment declaration superseding the clip record (idea, audience relationship,
              dimension; hybrids carry lineage from their parents' declarations)
  evidence    the brief, measured brief, stage receipt, beats, plan, authoring receipt, metrics
  review      agent observations, with agent authority and the viewing modes actually used
  feedback    human direction, with human authority backed by the ingested notes file

Agent observations never become feedback or decisions, and nothing is approved here.
A filing receipt (`passes/NN/emotiongraph/filed.json`) keeps the record IDs so later passes
can link hybrids to their parents. Exercise stages remain engineering evidence only.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from explore import Workspace, read_json, sha256_file, take_dir, write_new  # noqa: E402

MODES = {"sampled-frames": "sampled-frames", "contact-sheet": "thumbnail", "full-size-still": "full-size-still",
         "normal-speed-playback": "normal-speed-playback", "listening": "listening",
         "native-inspection": "native-inspection", "frame-step": "sampled-frames"}  # "metrics" is not a viewing mode
DIMENSIONS = {"camera": "structure", "type": "structure", "light": "occlusion"}


class Ledger:
    def __init__(self, package, project, python, namespace=""):
        self.package = Path(package).resolve(strict=True)
        self.project = Path(project).resolve()
        self.python = python
        self.log = []
        self.scratch = self.project / ".ue-toolkit-filing"
        self.namespace = namespace

    def call(self, script, *args, data=None, links=None, label=""):
        command = [self.python, "-B", str(self.package / "scripts" / script), "--project", str(self.project), *map(str, args)]
        self.scratch.mkdir(parents=True, exist_ok=True)
        for name, payload in (("data", data), ("links", links)):
            if payload is not None:
                path = self.scratch / f"{len(self.log):04d}-{label}.{name}.json"
                path.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
                command += [f"--{name}", str(path)]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.log.append({"label": label, "args": command[3:], "returncode": result.returncode,
                         "stderr": result.stderr.strip()[-800:]})
        if result.returncode:
            raise RuntimeError(f"eMotionGraph {label} failed: {result.stderr.strip() or result.stdout.strip()}")
        text = result.stdout.strip()
        return json.loads(text) if text.startswith(("{", "[")) else text

    def ensure(self, name):
        if not (self.project / ".emotiongraph" / "state.json").is_file():
            self.project.mkdir(parents=True, exist_ok=True)
            self.call("emotiongraph.py", "init", "--name", name, label="init")

    def ingest(self, path, label):
        return self.call("workflow.py", "ingest-file", path, label=label)["id"]

    def register(self, path, role, sources, label, tree=False):
        args = ["register-artifact"]
        args += ["--tree", path, "--include", "*.png"] if tree else [path]
        args += ["--role", role]
        for source in sources:
            args += ["--source", source]
        return self.call("workflow.py", *args, label=label)

    def add(self, kind, data, links, label):
        # A stable key makes a retry after a partial filing return the same record, not a duplicate.
        key = f"ue-llm-toolkit:{self.namespace}:{label}"
        return self.call("emotiongraph.py", "add", kind, "--idempotency-key", key, data=data, links=links, label=label)


def depends(*ids):
    return [{"relation": "depends_on", "target": i} for i in ids if i]


def authority(by):
    """Proposals are recorded with agent authority; only filed human notes carry human authority."""
    return {"actor": f"UE LLM Toolkit (proposed by {by})", "type": "agent"}


def file_pass(workspace, number, ledger_dir, package, python=sys.executable, name=None):
    ws = Workspace(workspace)
    record = ws.load()
    folder = ws.pass_dir(number)
    out = folder / "emotiongraph" / "filed.json"
    if out.exists():
        raise FileExistsError(f"Pass {number} is already filed: {out}")
    ledger = Ledger(package, ledger_dir, python,
                    namespace=hashlib.sha256(f"{ws.root}|{record['created']}|{number}".encode()).hexdigest()[:16])
    ledger.ensure(name or f"{record['shot']} treatment exploration")
    previous = {}
    for earlier in ws.passes():
        receipt = ws.pass_dir(earlier) / "emotiongraph" / "filed.json"
        if earlier < number and receipt.is_file():
            previous.update(read_json(receipt)["takes"])
    evidence = {}
    for label, path in (("brief", ws.root / record["brief"]["path"]),
                        ("measured_brief", ws.root / record["measured_brief"]["path"]),
                        ("stage_receipt", ws.root / record["stage_receipt"]["path"]),
                        ("beats", ws.root / record["beats"]["path"] if record.get("beats") else None),
                        ("plan", folder / "plan.json"), ("plan_report", folder / "plan-report.json"),
                        ("author", folder / "author.json")):
        if path is not None and Path(path).is_file():
            evidence[label] = ledger.ingest(path, f"ingest-{label}")
    treatments = {t["id"]: t for t in read_json(folder / "plan.json")["treatments"]}
    authored = {t["take"]: t for t in read_json(folder / "author.json")["takes"]}
    content = Path(record["project_file"]).parent / "Content"
    filed = {}
    for plan in ws.plans(number):
        take = plan["take"]
        t = treatments[take.split("-", 1)[1]]
        tdir = take_dir(ws, plan)
        package_file = content / (plan["sequence"].split(".", 1)[0].removeprefix("/Game/") + ".uasset")
        if sha256_file(package_file) != authored[take]["package_sha256"]:
            raise RuntimeError(f"{take}: the saved take no longer matches its authoring receipt")
        concept = ledger.add("concept", {
            "title": f"{take} {t['name']}", "premise": t["intent"][:1200],
            "audience_discovery": t.get("mechanism", t["intent"])[:1200],
            "failure_in_motion": t.get("watch_for", "Not stated before rendering.")[:1200],
            "components": [c["use"] for c in t["components"]], "origin": t["origin"],
            "authority": authority(t["origin"]["by"]),
            "scope_note": "Engineering exploration record; not a creative selection."},
            depends(evidence.get("brief"), evidence.get("plan")), f"concept-{take}")["id"]
        seq = ledger.register(package_file, "editable-level-sequence-take", [concept, evidence["author"]], f"take-{take}")
        frames = ledger.register(tdir / "render" / "frames", "review-frames", [seq["id"]], f"frames-{take}", tree=True)
        clip = ledger.register(tdir / "clip" / "review.mp4", "review-clip", [seq["id"], frames["id"]], f"clip-{take}")
        parents = t["origin"].get("parents", [])
        treatment = {"idea": t["intent"][:600], "audience_relationship": (t.get("mechanism") or t["intent"])[:600],
                     "dimension": "pacing" if parents else DIMENSIONS.get(t["components"][0]["use"].split(".")[0],
                                                                         "transition-state")}
        parent_decls = [previous[p]["declaration"] for p in parents if p in previous]
        if parent_decls:
            treatment["carries"] = {"from_artifact_id": parent_decls[0], "disposition": "changed",
                                    "note": f"{t['origin']['kind']} of {', '.join(parents)}: {t['origin']['reason']}"[:600]}
        declaration = ledger.add("artifact", {
            "role": "review-clip", "identity": clip["data"]["identity"], "inspection": "not_yet_reviewed",
            "treatment": treatment, "native_take": {"sequence": plan["sequence"], "take_number": plan["take_number"],
                                                    "package_sha256": authored[take]["package_sha256"]}},
            depends(concept, seq["id"], frames["id"], *parent_decls)
            + [{"relation": "supersedes", "target": clip["id"]}], f"declare-{take}")
        metrics = None
        if (tdir / "metrics.json").is_file():
            metrics = ledger.ingest(tdir / "metrics.json", f"metrics-{take}")
        filed[take] = {"concept": concept, "sequence": seq["id"], "frames": frames["id"], "clip": clip["id"],
                       "declaration": declaration["id"], "declaration_sha256": declaration["data"]["identity"]["sha256"],
                       "metrics": metrics, "parents": parents}
    notes_filed = []
    for note_file in sorted((folder / "notes").glob("*.json")) if (folder / "notes").is_dir() else []:
        notes = read_json(note_file)
        kind = notes["recorded_by"]["type"]
        note_evidence = ledger.ingest(note_file, f"notes-{note_file.stem}")
        modes = sorted({MODES[m] for m in notes.get("viewing", {}).get("modes", []) if m in MODES})
        foreign = sorted(set(notes["takes"]) - set(filed))
        if foreign:
            raise RuntimeError(f"{note_file.name} names takes outside pass {number}: {', '.join(foreign)}")
        for take, entry in notes["takes"].items():
            target = filed[take]
            summary = {"verdict": entry["verdict"], "strengths": entry.get("strengths", []),
                       "problems": entry.get("problems", []), "keep_components": entry.get("keep_components", []),
                       "notes": entry.get("notes", "")}
            if kind == "agent":
                rec = ledger.add("review", {
                    "artifact_id": target["declaration"], "artifact_identity": {"sha256": target["declaration_sha256"]},
                    "method": f"Agent observation ({', '.join(modes) or 'unspecified modes'}); see the notes evidence.",
                    "findings": json.dumps(summary, ensure_ascii=False)[:4000],
                    "authority": {"actor": notes["recorded_by"]["name"], "type": "agent"},
                    "creative_review": {"disposition": {"keep": "retain", "develop": "refine", "drop": "redo"}.get(
                        entry["verdict"], "undecided"),
                        **({"treatment_witness": {"artifact_id": target["declaration"],
                                                  "observed": "; ".join(summary["strengths"] + summary["problems"])[:600]
                                                  or "No observation text.", "modes": modes}} if modes else {})}},
                    depends(target["declaration"], note_evidence, target["metrics"]), f"review-{take}")
            else:
                rec = ledger.add("feedback", {
                    "note": json.dumps(summary, ensure_ascii=False)[:4000],
                    "scope": {"artifact_id": target["declaration"], "aspect": "treatment"},
                    "authority": {"actor": notes["recorded_by"]["name"], "type": "human", "evidence_id": note_evidence},
                    "interpretation": "Director's notes exported from the treatment review board."},
                    depends(target["declaration"], note_evidence), f"feedback-{take}")
            notes_filed.append({"notes": note_file.name, "take": take, "kind": kind, "record": rec["id"]})
    findings = ledger.call("emotiongraph.py", "validate", label="validate")
    receipt = {"schema": "ue-llm-toolkit.emotiongraph-filed.v1", "pass": number, "ledger": str(ledger.project),
               "package": str(ledger.package), "evidence": evidence, "takes": filed, "notes": notes_filed,
               "validate": findings, "commands": ledger.log,
               "scope": "Engineering records with explicit authority. No creative verdict, selection or approval."}
    write_new(out, receipt)
    return out, findings


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--pass", dest="pass_number", type=int, required=True)
    parser.add_argument("--ledger", required=True, help="Private eMotionGraph project directory")
    parser.add_argument("--package", required=True, help="eMotionGraph package root (contains scripts/)")
    parser.add_argument("--python", default=sys.executable, help="Verified interpreter for eMotionGraph")
    parser.add_argument("--name", help="Ledger name when initialising a new ledger")
    args = parser.parse_args()
    try:
        out, findings = file_pass(args.workspace, args.pass_number, args.ledger, args.package, args.python, args.name)
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    print(out)
    if findings not in ([], "[]", ""):
        print(f"eMotionGraph validate reported: {findings}", file=sys.stderr)


if __name__ == "__main__":
    main()
