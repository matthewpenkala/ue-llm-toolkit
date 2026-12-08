import contextlib
import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import explore  # noqa: E402
import treatment_spec as spec  # noqa: E402


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


BRIEF = {
    "schema": spec.BRIEF_SCHEMA, "shot": "Threshold", "intent": "Held back, then lands on the downbeat.",
    "title_text": "THRESHOLD",
    "display_rate": {"numerator": 24, "denominator": 1}, "tick_resolution": {"numerator": 24000, "denominator": 1},
    "frame_range": {"start_frame": 0, "end_frame_exclusive": 192}, "beats": {"downbeat": 96},
    "protected": [{"id": "restraint", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 6}],
    "stage": {
        "map": "/Game/T/Stage/Map.Map", "preset": "/Game/T/Stage/Preset.Preset", "content_path": "/Game/T/Shot",
        "roles": {
            "camera": {"kind": "camera", "location": [-1150, 0, 104], "rotation": [0, 0, 0]},
            "title": {"kind": "text3d_glyphs", "location": [0, 0, 80], "rotation": [0, 0, 0],
                      "settings": {"glyph_offsets": [[0, -160 + 40 * i, 0] for i in range(9)]}},
            "key": {"kind": "spot_light", "location": [-500, -650, 520], "rotation": [0, -27, 52]},
            "flag": {"kind": "mesh", "location": [-225, 300, 291], "rotation": [0, 0, 0]},
        },
    },
}


def treatment(tid, uses, origin=None):
    return {"id": tid, "name": f"T{tid}", "intent": "intent", "components": uses,
            "origin": origin or {"kind": "proposal", "by": "agent"}}


PASS1 = {"schema": spec.PASS_SCHEMA, "pass": 1, "question": "Which mechanism?", "treatments": [
    treatment("A", [{"use": "camera.push", "params": {"distance": 2000}}, {"use": "light.key_swell"}]),
    treatment("B", [{"use": "type.converge", "params": {"spread": 3.0}}]),
    treatment("C", [{"use": "light.flag_sweep", "params": {"travel": 550, "direction": -1}}]),
]}


class ExploreTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "stage").mkdir()
        brief = self.root / "brief.json"
        brief.write_text(json.dumps(BRIEF), encoding="utf-8")
        measured = self.root / "stage" / "brief.measured.json"
        measured.write_text(json.dumps(BRIEF), encoding="utf-8")
        receipt = self.root / "stage" / "stage-build_stage.json"
        receipt.write_text("{}", encoding="utf-8")
        record = {
            "schema": explore.EXPLORATION_SCHEMA, "created": "x", "shot": "Threshold",
            "project_file": "C:/P/P.uproject", "editor": "C:/E/UnrealEditor-Cmd.exe",
            "brief": {"path": "brief.json", "sha256": sha(brief)},
            "measured_brief": {"path": "stage/brief.measured.json", "sha256": sha(measured)},
            "stage_receipt": {"path": "stage/stage-build_stage.json", "sha256": sha(receipt)},
            "beats": None, "tools": {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}, "slate": "Threshold",
        }
        (self.root / "exploration.json").write_text(json.dumps(record), encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                explore.main([*argv])
            except SystemExit as exit_:
                if exit_.code:
                    raise AssertionError(err.getvalue()) from None
        return out.getvalue()

    def plan(self, payload, name="pass.json"):
        path = self.root / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return self.run_cli("plan", "--workspace", str(self.root), "--pass-file", str(path))

    def test_plan_allocates_takes_and_refuses_replanning(self):
        printed = self.plan(PASS1)
        plans = json.loads((self.root / "passes" / "01" / "plans.json").read_text(encoding="utf-8"))
        self.assertEqual([p["take"] for p in plans], ["01-A", "01-B", "01-C"])
        self.assertEqual([p["take_number"] for p in plans], [1, 2, 3])
        self.assertEqual(plans[1]["sequence"], "/Game/T/Shot/Threshold_002.Threshold_002")
        self.assertIn("01-B", printed)
        stored = json.loads((self.root / "passes" / "01" / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["brief_sha256"], spec.digest(BRIEF))
        with self.assertRaises(AssertionError):
            self.plan(PASS1, "again.json")

    def test_pass_numbers_must_follow(self):
        skipped = dict(PASS1, pass_=None)
        skipped.pop("pass_")
        skipped["pass"] = 2
        with self.assertRaisesRegex(AssertionError, "next pass number is 1"):
            self.plan(skipped)

    def test_divergence_refuses_same_components(self):
        twin = copy.deepcopy(PASS1)
        twin["treatments"].append(treatment("D", [{"use": "type.converge", "params": {"spread": 5.0}}]))
        with self.assertRaisesRegex(AssertionError, "same components"):
            self.plan(twin)

    def test_hybrid_lineage_is_checked_and_take_numbers_continue(self):
        self.plan(PASS1)
        hybrid = treatment("H1", [
            {"use": "light.flag_sweep", "params": {"travel": 550, "direction": -1}, "from": {"take": "01-C", "component": 0}},
            {"use": "type.converge", "params": {"spread": 2.2}, "from": {"take": "01-B", "component": 0}},
        ], {"kind": "hybrid", "by": "agent", "parents": ["01-C", "01-B"], "reason": "C buildup, B landing"})
        self.plan({"schema": spec.PASS_SCHEMA, "pass": 2, "question": "Combine?", "treatments": [hybrid]}, "p2.json")
        plans = json.loads((self.root / "passes" / "02" / "plans.json").read_text(encoding="utf-8"))
        self.assertEqual(plans[0]["take_number"], 4)
        report = json.loads((self.root / "passes" / "02" / "plan-report.json").read_text(encoding="utf-8"))
        changes = report["lineage"]["H1"]
        self.assertEqual(changes[1]["changed_params"], {"spread": {"parent": 3.0, "now": 2.2}})

    def test_hybrid_from_wrong_component_is_refused(self):
        self.plan(PASS1)
        bad = treatment("H1", [
            {"use": "type.converge", "from": {"take": "01-C", "component": 0}},
            {"use": "camera.push", "from": {"take": "01-A", "component": 0}},
        ], {"kind": "hybrid", "by": "agent", "parents": ["01-C", "01-A"], "reason": "x"})
        with self.assertRaisesRegex(AssertionError, "parent's is light.flag_sweep"):
            self.plan({"schema": spec.PASS_SCHEMA, "pass": 2, "question": "q", "treatments": [bad]}, "p2.json")

    def test_compose_copies_parent_components_and_detects_conflicts(self):
        self.plan(PASS1)
        printed = self.run_cli("compose", "--workspace", str(self.root), "--take-component", "01-C:0",
                               "--take-component", "01-B:0", "--set", "1.spread=2.2", "--id", "H1",
                               "--name", "Eclipse into Converge", "--intent", "gather in the dark",
                               "--reason", "C held the read; B landed")
        drafted = json.loads(printed)
        self.assertEqual(drafted["origin"]["kind"], "hybrid")
        self.assertEqual(drafted["origin"]["parents"], ["01-C", "01-B"])
        self.assertEqual(drafted["components"][1]["params"]["spread"], 2.2)
        self.assertEqual(drafted["components"][0]["from"], {"take": "01-C", "component": 0})
        with self.assertRaisesRegex(AssertionError, "both animate"):
            self.run_cli("compose", "--workspace", str(self.root), "--take-component", "01-B:0",
                         "--take-component", "01-B:0", "--id", "H2", "--name", "n", "--intent", "i", "--reason", "r")

    def test_notes_require_the_director_for_human_direction(self):
        self.plan(PASS1)
        notes = {"schema": explore.NOTES_SCHEMA, "pass": 1, "recorded_by": {"type": "human", "name": "Director"},
                 "takes": {"01-B": {"verdict": "keep", "strengths": ["lands hard"], "keep_components": [0]}}}
        path = self.root / "notes.json"
        path.write_text(json.dumps(notes), encoding="utf-8")
        with self.assertRaisesRegex(AssertionError, "i-am-the-director"):
            self.run_cli("note", "--workspace", str(self.root), "--pass", "1", "--notes", str(path))
        filed = self.run_cli("note", "--workspace", str(self.root), "--pass", "1", "--notes", str(path),
                             "--i-am-the-director").strip()
        self.assertTrue(filed.endswith("human-1.json"))
        agent = dict(notes, recorded_by={"type": "agent", "name": "Claude Code"})
        path.write_text(json.dumps(agent), encoding="utf-8")
        self.assertTrue(self.run_cli("note", "--workspace", str(self.root), "--pass", "1",
                                     "--notes", str(path)).strip().endswith("agent-1.json"))

    def test_notes_validation(self):
        self.plan(PASS1)
        plans = json.loads((self.root / "passes" / "01" / "plans.json").read_text(encoding="utf-8"))
        good = {"schema": explore.NOTES_SCHEMA, "pass": 1, "recorded_by": {"type": "agent", "name": "a"},
                "takes": {"01-A": {"verdict": "develop", "keep_components": [1]}}}
        explore.validate_notes(good, plans)
        for mutate, message in (
            (lambda n: n["takes"].update({"09-Z": {"verdict": "keep"}}), "unknown take"),
            (lambda n: n["takes"]["01-A"].update(verdict="maybe"), "verdict"),
            (lambda n: n["takes"]["01-A"].update(keep_components=[5]), "keep_components"),
            (lambda n: n.update(viewing={"modes": ["vibes"]}), "viewing modes"),
            (lambda n: n["takes"]["01-A"].update(strengths="good"), "strengths"),
        ):
            bad = copy.deepcopy(good)
            mutate(bad)
            with self.assertRaisesRegex(ValueError, message):
                explore.validate_notes(bad, plans)

    def test_workspace_detects_changed_identity_files(self):
        (self.root / "stage" / "brief.measured.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(AssertionError, "changed after init"):
            self.run_cli("status", "--workspace", str(self.root))

    def test_init_rejects_the_wrong_cue_and_keeps_the_input_brief(self):
        folder = self.root / "uninitialised"
        folder.mkdir()
        path = folder / "brief.json"
        audio = folder / "cue.wav"
        audio.write_bytes(b"wrong cue")
        brief = {**BRIEF, "audio": {"path": audio.name, "origin_frame": 0, "sha256": "0" * 64}}
        path.write_text(json.dumps(brief), encoding="utf-8")
        argv = ("init", "--workspace", str(folder), "--brief", str(path), "--project", "fixture.uproject",
                "--editor", "UnrealEditor-Cmd.exe", "--inspect-stage")
        with patch.object(explore, "find_ffmpeg", return_value=(Path("ffmpeg"), Path("ffprobe"))), \
                patch.object(explore, "run_job") as editor:
            with self.assertRaisesRegex(AssertionError, "differs from the digest"):
                self.run_cli(*argv)
            brief["audio"]["sha256"] = sha(audio)
            path.write_text(json.dumps(brief), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "paths distinct"):
                self.run_cli(*argv)
            self.assertEqual(explore.read_json(path), brief)
            editor.assert_not_called()

    def test_status_and_observe_without_renders(self):
        self.plan(PASS1)
        status = self.run_cli("status", "--workspace", str(self.root))
        self.assertIn("01-C", status)
        self.assertIn("[planned]", status)
        observed = json.loads(self.run_cli("observe", "--workspace", str(self.root), "--pass", "1", "--json"))
        self.assertEqual([t["take"] for t in observed["takes"]], ["01-A", "01-B", "01-C"])

    def test_observe_reports_carry_over_from_parents(self):
        self.plan(PASS1)
        hybrid = treatment("H1", [
            {"use": "light.flag_sweep", "params": {"travel": 550, "direction": -1}, "from": {"take": "01-C", "component": 0}},
            {"use": "type.converge", "params": {"spread": 2.2}, "from": {"take": "01-B", "component": 0}},
        ], {"kind": "hybrid", "by": "agent", "parents": ["01-C", "01-B"], "reason": "C buildup, B landing"})
        self.plan({"schema": spec.PASS_SCHEMA, "pass": 2, "question": "Combine?", "treatments": [hybrid]}, "p2.json")
        for take, readable, hit in (("01-C", 0, 2), ("01-B", -3, 1), ("02-H1", 1, 0)):
            folder = self.root / "passes" / take[:2] / "takes" / take
            folder.mkdir(parents=True)
            (folder / "metrics.json").write_text(json.dumps({
                "relative": {"downbeat": {"readable": readable, "lock": 4, "hit": hit}},
                "restraint": {"downbeat": 0.5}, "events": {}, "protected": []}), encoding="utf-8")
        observed = json.loads(self.run_cli("observe", "--workspace", str(self.root), "--pass", "2", "--json"))
        rows = observed["takes"][0]["carry_over"]
        flag_readable = [r for r in rows if r["component"] == "light.flag_sweep" and r["measure"] == "readable"][0]
        self.assertEqual((flag_readable["parent"], flag_readable["parent_value"], flag_readable["child_value"]),
                         ("01-C", 0, 1))
        snap_hit = [r for r in rows if r["component"] == "type.converge" and r["measure"] == "hit"][0]
        self.assertEqual((snap_hit["parent"], snap_hit["parent_value"], snap_hit["child_value"]), ("01-B", 1, 0))

    def test_suggest_retimes_and_borrows_buildup(self):
        from test_review_board import PassFixture, write_json

        fixture = PassFixture(self.root)
        identity = self.root / "exploration.json"
        setup = explore.read_json(identity)
        setup["measured_brief"]["sha256"] = sha(fixture.brief_path)
        write_json(identity, setup)
        for take, readable, hit, statuses in (("01-A", 12, 12, ("pass", "pass", "unmeasured")),
                                              ("01-B", 8, 12, ("fail", "pass", "unmeasured")),
                                              ("01-C", 4, 10, ("fail", "fail", "unmeasured"))):
            metrics = fixture.metrics(take, readable=readable, hit=hit, statuses=statuses)
            metrics["events"].update(first_readable=readable, peak=hit)
            write_json(fixture.take_dir(take) / "metrics.json", metrics)
        suggest = ("suggest", "--workspace", str(self.root), "--pass", "1")
        rows = json.loads(self.run_cli(*suggest, "--json"))
        retime = next(r for r in rows if r["take"] == "01-C" and "camera.punch retimed" in r["suggestion"])
        self.assertIn('0.at="downbeat+2"', retime["compose"])
        withholding = next(r for r in rows if r["take"] == "01-C" and "withheld" in r["suggestion"])
        self.assertEqual([c["use"] for c in withholding["treatment"]["components"]],
                         ["camera.punch", "light.key_swell"])
        self.assertIn("1.floor=0.1", withholding["compose"])
        hybrid = next(r for r in rows if r["take"] == "01-C" and r["suggestion"].startswith("Hybrid"))
        self.assertEqual(hybrid["treatment"]["origin"]["parents"], ["01-A", "01-C"])
        self.assertEqual(len(hybrid["treatment"]["components"]), 3)
        pins = hybrid["treatment"]["origin"]["render_feedback"]["sources"]
        self.assertEqual(pins[1]["metrics_sha256"], sha(fixture.take_dir("01-C") / "metrics.json"))
        self.assertEqual(pins[0]["render_sha256"], sha(fixture.manifest("01-A")))

        draft = self.root / "draft.json"
        self.run_cli(*suggest, "--draft", str(draft), "--select", hybrid["id"])
        plan = explore.read_json(draft)
        self.assertEqual(plan["treatments"], [hybrid["treatment"]])
        with self.assertRaisesRegex(AssertionError, "different brief"):
            self.plan({**plan, "brief_sha256": "0" * 64}, "foreign-draft.json")
        metrics_path = fixture.take_dir("01-C") / "metrics.json"
        original = metrics_path.read_bytes()
        metrics_path.write_bytes(original + b"\n")
        with self.assertRaisesRegex(AssertionError, "rendered feedback for 01-C changed"):
            self.plan(plan, "stale-draft.json")
        metrics_path.write_bytes(original)
        (fixture.take_dir("01-B") / "clip" / "review.mp4").unlink()
        self.run_cli("plan", "--workspace", str(self.root), "--pass-file", str(draft))

    def test_run_refuses_plan_redirect_and_changed_stage_before_native_authoring(self):
        from treatment_stage import RECEIPT_SCHEMA, package_file

        self.plan(PASS1)
        workspace = explore.Workspace(self.root)
        project = self.root / "project" / "P.uproject"
        project.parent.mkdir()
        project.write_text("{}", encoding="utf-8")
        setup = workspace.load()
        setup["project_file"] = str(project)
        stage = {"schema": RECEIPT_SCHEMA, "status": "succeeded", "launcher_completion": "verified",
                 "project_file": str(project), "packages": {}}
        for name, suffix in (("map", ".umap"), ("preset", ".uasset")):
            asset = BRIEF["stage"][name]
            path = package_file(project.parent / "Content", asset, suffix)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
            stage["packages"][name] = {"object_path": asset, "sha256": sha(path)}
        receipt = self.root / setup["stage_receipt"]["path"]
        receipt.write_text(json.dumps(stage), encoding="utf-8")
        setup["stage_receipt"]["sha256"] = sha(receipt)
        workspace.identity_file.write_text(json.dumps(setup), encoding="utf-8")
        compiled_path = workspace.pass_dir(1) / "plans.json"
        original = compiled_path.read_bytes()
        compiled = workspace.plans(1)
        compiled[0]["sequence"] = "/Game/Other/Unexpected.Unexpected"
        compiled_path.write_text(json.dumps(compiled), encoding="utf-8")
        cli = ("run", "--workspace", str(self.root), "--pass", "1", "--no-board")
        with patch.object(explore, "author_pass") as author:
            with self.assertRaisesRegex(AssertionError, "compiled plan differs"):
                self.run_cli(*cli)
            compiled_path.write_bytes(original)
            path.write_bytes(b"artist update")
            with self.assertRaisesRegex(AssertionError, "stage preset differs"):
                self.run_cli(*cli)
            author.assert_not_called()

    def test_components_lists_vocabulary(self):
        table = json.loads(self.run_cli("components", "--json"))
        self.assertIn("type.converge", table)
        self.assertIn("spread", table["type.converge"]["params"])


if __name__ == "__main__":
    unittest.main()
