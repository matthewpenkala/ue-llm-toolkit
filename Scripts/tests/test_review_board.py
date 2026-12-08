import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import review_board as rb  # noqa: E402
import treatment_spec as spec  # noqa: E402
from review_clip import build_clip, file_identity  # noqa: E402

RATE = {"numerator": 24, "denominator": 1}
FRAMES = 24
BEAT = 12
WIDTH, HEIGHT = 64, 36
SAMPLE_RATE = 48000


def png(width, height, base, bar):
    """An RGB PNG with a bright vertical bar at column `bar` (gives the frames real motion)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = b"".join(bytes((250, 250, 245)) if x in (bar, bar + 1) else bytes(base) for x in range(width))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + row) * height)) + chunk(b"IEND", b""))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1), encoding="utf-8")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def brief_record():
    return {
        "schema": spec.BRIEF_SCHEMA, "shot": "Gate", "intent": "Hold the title back, then land it on the downbeat.",
        "title_text": "GATE", "display_rate": RATE, "tick_resolution": {"numerator": 24000, "denominator": 1},
        "frame_range": {"start_frame": 0, "end_frame_exclusive": FRAMES}, "beats": {"downbeat": BEAT},
        "protected": [
            {"id": "restraint", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 2,
             "why": "Do not give the title away."},
            {"id": "hit", "kind": "peak_motion_near", "beat": "downbeat", "tolerance_frames": 1},
            {"id": "wordmark", "kind": "note", "text": "Never re-letter the word."},
        ],
        "audio": {"path": "cue.wav", "origin_frame": 0},
        "stage": {"map": "/Game/T/Stage.Stage", "preset": "/Game/T/Review.Review", "content_path": "/Game/T/Takes",
                  "roles": {"camera": {"kind": "camera", "location": [-500, 0, 100], "rotation": [0, 0, 0]},
                            "key": {"kind": "spot_light", "location": [0, -300, 300], "rotation": [0, 0, 0]}}},
    }


TREATMENTS = {
    "A": ("Approach", [{"use": "camera.push", "params": {"distance": 300}}]),
    "B": ("Swell", [{"use": "light.key_swell", "params": {"ramp": 4}}]),
    "C": ("Punch", [{"use": "camera.punch", "params": {"decay": 4}},
                    {"use": "light.key_swell", "params": {"ramp": 2, "floor": 0.2}}]),
}


class PassFixture:
    """A small, fully linked pass on disk: brief, plan, compiled plans, author receipt, renders and clips.

    real_media=True encodes genuine review clips with FFmpeg (review_clip.build_clip); otherwise the
    clip receipts are fabricated consistently around placeholder MP4 bytes.
    """

    def __init__(self, root, ids=("A", "B", "C"), *, real_media=False, ffmpeg=None, ffprobe=None):
        self.root = root
        self.brief = brief_record()
        self.brief_path = root / "stage" / "brief.measured.json"
        write_json(self.brief_path, self.brief)
        self.wav = root / "cue.wav"
        self.write_wav(self.wav, click=BEAT / 24)
        self.pass_dir = root / "passes" / "01"
        self.treatments = [{"id": i, "name": TREATMENTS[i][0], "intent": f"Treatment {i} intent.",
                            "mechanism": f"Mechanism {i}.", "watch_for": f"Watch {i}.",
                            "components": TREATMENTS[i][1], "origin": {"kind": "proposal", "by": "agent"}}
                           for i in ids]
        self.plan = {"schema": spec.PASS_SCHEMA, "pass": 1, "question": "Which landing is strongest?",
                     "divergence": "waived", "treatments": self.treatments}
        write_json(self.pass_dir / "plan.json", self.plan)
        self.plans = [spec.compile_treatment(t, self.brief, 1, n + 1) for n, t in enumerate(self.treatments)]
        write_json(self.pass_dir / "plans.json", self.plans)
        self.takes = [p["take"] for p in self.plans]
        self.author = {"schema": rb.AUTHOR_SCHEMA, "status": "succeeded", "launcher_completion": "verified",
                       "map_sha256": sha("map"),
                       "takes": [{"take": p["take"], "sequence": p["sequence"], "plan_sha256": spec.digest(p),
                                  "package_sha256": sha(p["sequence"])} for p in self.plans]}
        write_json(self.pass_dir / "author.json", self.author)
        for index, plan in enumerate(self.plans):
            self.render(index, plan)
            if real_media:
                build_clip(self.manifest(plan["take"]), self.take_dir(plan["take"]) / "clip", audio_file=self.wav,
                           audio_origin_frame=0, ffmpeg=ffmpeg, ffprobe=ffprobe)
            else:
                self.fabricate_clip(plan["take"], index)

    @staticmethod
    def write_wav(path, click, seconds=1.0, tone=0):
        count = int(SAMPLE_RATE * seconds)
        samples = [int(3000 * math.sin(i / 7.0)) if tone else 0 for i in range(count)]
        at = int(click * SAMPLE_RATE)
        for i in range(at, min(count, at + 400)):
            samples[i] = int(20000 * math.exp(-(i - at) / 80.0))
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(SAMPLE_RATE)
            stream.writeframes(struct.pack(f"<{count}h", *samples))

    def take_dir(self, take):
        return self.pass_dir / "takes" / take

    def manifest(self, take):
        return self.take_dir(take) / "render" / "review.json"

    def render(self, index, plan):
        frames_dir = self.take_dir(plan["take"]) / "render" / "frames"
        frames_dir.mkdir(parents=True)
        members, blobs = [], []
        base = [(30, 28, 26), (20, 26, 34), (34, 22, 22)][index % 3]
        for f in range(FRAMES):
            name = f"review_{f:04d}_{f:04d}.png"
            bar = (f * 2 + index * 9) % (WIDTH - 2) if f < BEAT else (WIDTH // 2)
            (frames_dir / name).write_bytes(png(WIDTH, HEIGHT, base, bar))
            members.append({"path": f"frames/{name}", "width": WIDTH, "height": HEIGHT})
            blobs.append(file_identity(frames_dir / name))
        packages = {"map": {"object_path": plan["map"], "content_relative_file": "T/Stage.umap", "sha256": sha("map")},
                    "sequence": {"object_path": plan["sequence"], "content_relative_file": "T/Take.uasset",
                                 "sha256": sha(plan["sequence"])},
                    "preset": {"object_path": self.brief["stage"]["preset"], "content_relative_file": "T/Review.uasset",
                               "sha256": sha("preset")}}
        write_json(self.manifest(plan["take"]), {
            "schema_version": 1, "status": "succeeded", "engine_version": "5.7.4", "editor_pid": 100 + index,
            "project_file": "C:/Lab/Lab.uproject", "map": plan["map"], "sequence": plan["sequence"],
            "preset": self.brief["stage"]["preset"], "start_frame": 0, "end_frame_exclusive": FRAMES,
            "frames": members, "launcher_completion": "verified", "frame_blobs": blobs,
            "source_identity": {"scope": "descriptor_and_accessible_primary_packages", "project_sha256": sha("project"),
                                "packages": packages},
            "display_rate": RATE})

    def fabricate_clip(self, take, index, wav=None):
        clip_dir = self.take_dir(take) / "clip"
        clip_dir.mkdir(exist_ok=True)
        movie = clip_dir / "review.mp4"
        movie.write_bytes(f"placeholder movie {take} {index}".encode())
        manifest = self.manifest(take)
        data = json.loads(manifest.read_text(encoding="utf-8"))
        wav = wav or self.wav
        audio = {"origin_frame": 0, "sample_rate": SAMPLE_RATE, "channels": 1, "source_sample_count": SAMPLE_RATE,
                 "trim_start_samples": 0, "leading_silence_samples": 0, "used_source_samples": SAMPLE_RATE,
                 "trailing_silence_samples": 0, "output_samples": SAMPLE_RATE, "rounding": "nearest sample, ties to even",
                 "path": os.path.relpath(wav, clip_dir).replace("\\", "/"), **file_identity(wav)}
        write_json(clip_dir / "review-clip.json", {
            "schema": rb.CLIP_SCHEMA, "render_manifest": {"path": "../render/review.json", **file_identity(manifest)},
            "editable_source": {k: data[k] for k in ("project_file", "map", "sequence", "preset", "source_identity")},
            "render_engine_version": data["engine_version"], "render_editor_pid": data["editor_pid"],
            "start_frame": 0, "end_frame_exclusive": FRAMES, "display_rate": {**RATE, "source": "render_manifest"},
            "frames_relative_to": "render_manifest_directory",
            "frames": [{"source_frame": i, "path": m["path"], **b}
                       for i, (m, b) in enumerate(zip(data["frames"], data["frame_blobs"]))],
            "render_frame_binding": "sha256", "reference_audio": audio,
            "output": {"path": "review.mp4", **file_identity(movie)}, "tools": {},
            "verification": {"codec": "h264", "pixel_format": "yuv420p", "width": WIDTH, "height": HEIGHT,
                             "decoded_frames": FRAMES, "all_picture_timestamps_verified": True, "full_decode": True,
                             "audio_codec": "aac"}})

    def metrics(self, take, *, descriptor=None, readable=BEAT, hit=BEAT, statuses=("pass", "pass", "unmeasured")):
        manifest = self.manifest(take)
        motion = [None] + [0.01 * (1 + (i % 3)) for i in range(1, FRAMES)]
        motion[hit] = 0.2
        lock = [min(1.0, i / BEAT) for i in range(FRAMES)]
        record = {
            "schema": rb.METRICS_SCHEMA, "take": take,
            "render_manifest": {"path": "render/review.json", **file_identity(manifest)},
            "start_frame": 0, "end_frame_exclusive": FRAMES, "display_rate": RATE,
            "beats": spec.beat_table(self.brief), "title_text": "GATE",
            "analysis": {"width": WIDTH, "height": HEIGHT, "method": {"curves": "test"}, "tools": {}, "python": "3"},
            "curves": {"motion": motion, "lock": lock, "readable": [0.0] * readable + [1.0] * (FRAMES - readable),
                       "luma": [0.1 + i / 100 for i in range(FRAMES)]},
            "ocr": {"available": True, "engine": "test", "sampled_every": 1, "text": [None] * FRAMES},
            "events": {"readable": readable, "lock": BEAT, "hit": hit},
            "relative": {"downbeat": {"readable": readable - BEAT, "lock": 0, "hit": hit - BEAT}},
            "restraint": {"downbeat": 0.6},
            "protected": [{"id": item["id"], "kind": item["kind"], "status": status, "expected": BEAT, "observed": readable}
                          for item, status in zip(self.brief["protected"], statuses)],
            "descriptor": descriptor if descriptor is not None else [0.1, 0.5, 0.9, 0.3],
            "scope": "Test metrics; not a creative verdict.",
        }
        write_json(self.take_dir(take) / "metrics.json", record)
        return record


def media_or_skip(test):
    try:
        ffmpeg, ffprobe = rb.resolve_tools(os.environ.get("UE_REVIEW_FFMPEG"))
        encoders = subprocess.check_output([ffmpeg, "-hide_banner", "-encoders"], stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as error:
        test.skipTest(f"FFmpeg unavailable: {error}")
    if b"libx264" not in encoders:
        test.skipTest("A full FFmpeg build with libx264 and AAC is required")
    return ffmpeg, ffprobe


def page_payload(html_text):
    match = re.search(r'<script type="application/json" id="board-data">(.*?)</script>', html_text, re.S)
    return json.loads(match.group(1))


class BoardInputTests(unittest.TestCase):
    """Verification of the pass inputs; no media tools needed."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.fx = PassFixture(self.root)

    def load(self, **kwargs):
        return rb.load_pass(self.fx.pass_dir, self.fx.brief_path, **kwargs)

    def test_loads_a_linked_pass_in_plan_order_without_metrics(self):
        loaded = self.load()
        self.assertEqual([v["take"] for v in loaded["takes"]], ["01-A", "01-B", "01-C"])
        self.assertTrue(all(v["metrics"] is None for v in loaded["takes"]))
        self.assertEqual((loaded["start"], loaded["end"], loaded["beats"]["downbeat"]), (0, FRAMES, BEAT))
        self.assertEqual(loaded["shared"]["reference_audio"]["sha256"], file_identity(self.fx.wav)["sha256"])
        self.assertFalse(loaded["brief_binding"])
        subset = self.load(takes=["01-C", "01-A"])
        self.assertEqual([v["take"] for v in subset["takes"]], ["01-A", "01-C"])
        self.assertEqual(subset["omitted"], ["01-B"])
        with self.assertRaisesRegex(ValueError, "Unknown take"):
            self.load(takes=["01-Z"])

    def test_brief_binding_is_enforced_when_the_plan_records_it(self):
        self.fx.plan["brief_sha256"] = spec.digest(self.fx.brief)
        write_json(self.fx.pass_dir / "plan.json", self.fx.plan)
        self.assertTrue(self.load()["brief_binding"])
        self.fx.plan["brief_sha256"] = "0" * 64
        write_json(self.fx.pass_dir / "plan.json", self.fx.plan)
        with self.assertRaisesRegex(ValueError, "different brief"):
            self.load()

    def test_refuses_a_treatment_edited_after_compiling(self):
        self.fx.plan["treatments"][1]["intent"] = "Changed after compile."
        write_json(self.fx.pass_dir / "plan.json", self.fx.plan)
        with self.assertRaisesRegex(ValueError, "01-B: the compiled plan is stale"):
            self.load()

    def test_refuses_author_receipts_that_miss_or_mismatch_a_take(self):
        self.fx.author["takes"].pop(1)
        write_json(self.fx.pass_dir / "author.json", self.fx.author)
        with self.assertRaisesRegex(ValueError, "author.json does not include 01-B"):
            self.load()
        self.assertEqual(len(self.load(takes=["01-A", "01-C"])["takes"]), 2)
        self.fx.author["takes"][0]["plan_sha256"] = "1" * 64
        write_json(self.fx.pass_dir / "author.json", self.fx.author)
        with self.assertRaisesRegex(ValueError, "01-A: the authoring receipt differs"):
            self.load(takes=["01-A"])
        self.fx.author["status"] = "failed"
        write_json(self.fx.pass_dir / "author.json", self.fx.author)
        with self.assertRaisesRegex(ValueError, "launcher-verified"):
            self.load()

    def test_refuses_a_render_of_a_different_package(self):
        manifest = self.fx.manifest("01-B")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["source_identity"]["packages"]["sequence"]["sha256"] = "2" * 64
        write_json(manifest, data)
        with self.assertRaisesRegex(ValueError, "01-B: the rendered sequence package differs"):
            self.load()

    def test_refuses_replaced_review_media_and_receipt_drift(self):
        (self.fx.take_dir("01-A") / "clip" / "review.mp4").write_bytes(b"tampered movie")
        with self.assertRaisesRegex(ValueError, "01-A review clip size or SHA-256 mismatch"):
            self.load()
        self.fx.fabricate_clip("01-A", 0)
        manifest = self.fx.manifest("01-C")
        manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "01-C render manifest named by the clip receipt"):
            self.load()

    def test_refuses_takes_that_do_not_share_the_cue(self):
        other = self.root / "other.wav"
        self.fx.write_wav(other, click=0.25, tone=1)
        self.fx.fabricate_clip("01-B", 1, wav=other)
        with self.assertRaisesRegex(ValueError, "01-B is not comparable with 01-A: reference_audio differ"):
            self.load()
        self.assertEqual(len(self.load(takes=["01-B"])["takes"]), 1)

    def test_bound_cue_rejects_matching_clips_of_a_different_wav(self):
        audio_digest = file_identity(self.fx.wav)["sha256"]
        self.fx.brief["audio"]["sha256"] = audio_digest
        write_json(self.fx.brief_path, self.fx.brief)
        self.assertEqual(self.load()["audio"]["sha256"], audio_digest)
        other = self.root / "other.wav"
        self.fx.write_wav(other, click=0.25, tone=1)
        for i, take in enumerate(self.fx.takes):
            self.fx.fabricate_clip(take, i, wav=other)
        with self.assertRaisesRegex(ValueError, "reference audio SHA-256 differs from the measured brief"):
            self.load()

    def test_accepts_contract_metrics_and_refuses_stale_or_foreign_ones(self):
        self.fx.metrics("01-A")
        loaded = self.load()
        self.assertEqual(loaded["takes"][0]["metrics"]["events"]["hit"], BEAT)
        self.assertIsNone(loaded["takes"][1]["metrics"])
        record = self.fx.metrics("01-A")
        record["render_manifest"]["sha256"] = "3" * 64
        write_json(self.fx.take_dir("01-A") / "metrics.json", record)
        with self.assertRaisesRegex(ValueError, "stale metrics"):
            self.load()
        for change, message in (
            (lambda r: r["curves"].update(lock=r["curves"]["lock"][:-1]), "one value per rendered frame"),
            (lambda r: r["curves"]["luma"].__setitem__(3, None), "luma values must be finite"),
            (lambda r: r["events"].update(readable=FRAMES), "events must be frames inside the range"),
            (lambda r: r["relative"]["downbeat"].update(hit=FRAMES), "relative events must resolve inside"),
            (lambda r: r["events"].update(hits={"downbeat": BEAT - 1}), "absolute hits disagree"),
            (lambda r: r["protected"].pop(), "differ from the brief's protected"),
            (lambda r: r.update(beats={"start": 0, "end": FRAMES - 1, "downbeat": 10}), "different beats"),
            (lambda r: r.update(descriptor=[]), "descriptor must be a nonempty list"),
            (lambda r: r.pop("scope"), "lacks scope"),
            (lambda r: r.update(take="01-B"), "names take"),
        ):
            record = self.fx.metrics("01-A")
            change(record)
            write_json(self.fx.take_dir("01-A") / "metrics.json", record)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.load()
        (self.fx.take_dir("01-A") / "metrics.json").write_text('{"schema": NaN}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            self.load()

    def test_metrics_may_add_first_read_and_per_beat_hits_and_name_the_manifest_absolutely(self):
        record = self.fx.metrics("01-B")
        record["events"].update(first_readable=9, hits={"downbeat": BEAT})
        record["relative"]["downbeat"]["first_readable"] = 9 - BEAT
        record["render_manifest"]["path"] = str(self.fx.manifest("01-B"))
        write_json(self.fx.take_dir("01-B") / "metrics.json", record)
        loaded = self.load()
        self.assertEqual(loaded["takes"][1]["metrics"]["events"]["first_readable"], 9)
        frames = dict(rb.observation_frames(loaded["beats"], ["downbeat"], 0, FRAMES, record["events"]))
        self.assertEqual(frames[9], "first_readable")
        record["events"]["first_readable"] = FRAMES + 5
        write_json(self.fx.take_dir("01-B") / "metrics.json", record)
        with self.assertRaisesRegex(ValueError, "events must be frames inside the range"):
            self.load()

    def test_unreadable_metrics_readable_curve_may_be_absent(self):
        record = self.fx.metrics("01-A")
        record["curves"]["readable"] = None
        record["ocr"]["available"] = False
        record["protected"][0]["status"] = "unmeasured"
        write_json(self.fx.take_dir("01-A") / "metrics.json", record)
        self.assertIsNone(self.load()["takes"][0]["metrics"]["curves"]["readable"])


class BoardLogicTests(unittest.TestCase):
    def test_contact_sheet_title_elides_long_labels_to_their_column(self):
        pil = rb.load_pillow()
        if pil is None:
            self.skipTest("Pillow is not installed")
        image, image_draw, image_font = pil
        draw = image_draw.Draw(image.new("RGB", (8, 8)))
        font = image_font.load_default()
        for name in ("A long treatment name with spaces that should elide", "OneExtremelyWideTreatmentName"):
            with self.subTest(name=name):
                line, = rb.Stills.wrap(draw, name, font, 80, 1)
                self.assertTrue(line.endswith("…"))
                self.assertLessEqual(draw.textlength(line, font=font), 80)

    def test_alternate_primary_beat_uses_its_own_measured_hit(self):
        metrics = {"events": {"hit": 12, "hits": {"downbeat": 12, "release": 20}, "lock": 9},
                   "relative": {"downbeat": {"hit": 0}, "release": {"hit": -1}, "finale": {"hit": None}}}
        beats = {"downbeat": 12, "release": 21, "finale": 23}
        self.assertEqual(rb.review_events(metrics, "release", beats)["hit"], 20)
        self.assertIsNone(rb.review_events(metrics, "finale", beats)["hit"])
        self.assertEqual(rb.review_events(metrics, "release", beats)["lock"], 9)
        self.assertEqual(metrics["events"]["hit"], 12)

    def test_grid_layouts(self):
        self.assertEqual([rb.grid_layout(n) for n in (1, 2, 3, 4, 5, 6, 7, 8, 9)],
                         [(1, 1), (2, 1), (2, 2), (2, 2), (3, 2), (3, 2), (4, 2), (4, 2), (3, 3)])

    def test_contact_columns_clip_to_the_range_and_label_duplicates_once(self):
        beats = {"start": 0, "end": 191, "downbeat": 96}
        self.assertEqual(rb.contact_columns(beats, "downbeat", 0, 192),
                         [("start", 0), ("downbeat-24", 72), ("downbeat-6", 90), ("downbeat-2", 94), ("downbeat", 96),
                          ("downbeat+2", 98), ("downbeat+6", 102), ("downbeat+24", 120), ("end", 191)])
        early = {"start": 0, "end": 29, "hit": 4}
        self.assertEqual(rb.contact_columns(early, "hit", 0, 30),
                         [("start", 0), ("hit-2", 2), ("hit", 4), ("hit+2", 6), ("hit+6", 10), ("hit+24", 28), ("end", 29)])

    def test_observation_frames_concentrate_on_beats_then_events(self):
        beats = {"start": 0, "end": 191, "downbeat": 96}
        frames = rb.observation_frames(beats, ["downbeat"], 0, 192, {"readable": 47, "lock": 105, "hit": 96})
        self.assertEqual([f for f, _ in frames], [0, 47, 72, 84, 90, 94, 96, 98, 102, 105, 108, 191])
        self.assertEqual(dict(frames)[47], "readable")
        two = rb.observation_frames({"start": 0, "end": 99, "a": 30, "b": 70}, ["a", "b"], 0, 100)
        self.assertEqual([f for f, _ in two], [0, 24, 28, 30, 32, 64, 68, 70, 72, 99])

    def test_dispersion_flags_near_duplicates_and_reports_partial_measurement(self):
        def view(take, descriptor, method="m"):
            metrics = None if descriptor is None else {"descriptor": descriptor, "analysis": {"method": method}}
            return {"take": take, "metrics": metrics}

        result = rb.dispersion([view("01-A", [0, 0, 0, 0]), view("01-B", [0.02, 0, 0, 0]),
                                view("01-C", [1, 1, 1, 1]), view("01-D", None)], 0.05)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["unmeasured"], ["01-D"])
        self.assertEqual(result["near_duplicates"], [{"pair": ["01-A", "01-B"], "distance": 0.01}])
        self.assertEqual(result["nearest"]["01-C"], {"take": "01-B", "distance": round(math.sqrt(0.98 ** 2 / 4 + 0.75), 6)})
        self.assertEqual(rb.dispersion([view("01-A", None)], 0.05)["status"], "not_measured")
        self.assertEqual(rb.dispersion([view("01-A", [0]), view("01-B", [0, 1])], 0.05)["status"], "incomparable")
        self.assertEqual(rb.dispersion([view("01-A", [0], "x"), view("01-B", [1], "y")], 0.05)["status"], "incomparable")
        # A region found in each take (list-valued) is a measurement, not the procedure.
        boxed = rb.dispersion([view("01-A", [0], {"lock": "ncc", "lock_box": [1, 2, 3, 4]}),
                               view("01-B", [1], {"lock": "ncc", "lock_box": [5, 6, 7, 8]})], 0.05)
        self.assertEqual((boxed["status"], boxed["basis"]["ignored_per_take_method_fields"]), ("measured", ["lock_box"]))
        self.assertEqual(rb.dispersion([view("01-A", [0], {"lock": "ncc"}), view("01-B", [1], {"lock": "ssd"})],
                                       0.05)["status"], "incomparable")

    def test_viewing_modes_and_verdicts_match_explore(self):
        try:
            import explore
        except ImportError as error:
            self.skipTest(f"explore.py unavailable: {error}")
        self.assertEqual(rb.VIEWING_MODES, explore.VIEWING_MODES)
        self.assertEqual(rb.VERDICTS, explore.VERDICTS)
        self.assertEqual(rb.NOTES_SCHEMA, explore.NOTES_SCHEMA)

    def test_notes_validation(self):
        components = {"01-A": 1, "01-C": 2}
        notes = {"schema": rb.NOTES_SCHEMA, "pass": 1, "recorded_by": {"type": "human", "name": "Director"},
                 "recorded_at": "2026-12-08T12:00:00Z",
                 "viewing": {"modes": ["normal-speed-playback", "listening"], "display": "Studio monitor"},
                 "takes": {"01-A": {"verdict": "drop", "strengths": [], "problems": ["Reads too early"],
                                    "keep_components": []},
                           "01-C": {"verdict": "keep", "keep_components": [1], "notes": "The release."}},
                 "next": {"request": "Combine C's release with a lens punch.",
                          "combine": [{"take": "01-C", "component": 1, "why": "Strongest landing"}]}}
        self.assertIs(rb.validate_notes(notes, components, 1), notes)
        bad = [
            (lambda n: n.update(pass_=1), "unknown fields"),
            (lambda n: n["takes"]["01-A"].update(verdict="maybe"), "verdict"),
            (lambda n: n["takes"]["01-C"].update(keep_components=[2]), "keep_components"),
            (lambda n: n["takes"]["01-C"].update(keep_components=[1, 1]), "keep_components"),
            (lambda n: n["takes"].update({"01-Z": {"verdict": "keep"}}), "unknown take"),
            (lambda n: n["viewing"].update(modes=["skimmed"]), "viewing modes"),
            (lambda n: n["recorded_by"].update(type="robot"), "human or agent"),
            (lambda n: n["recorded_by"].update(name="  "), "recorded_by.name"),
            (lambda n: n["next"]["combine"][0].update(why=""), "why"),
            (lambda n: n["next"]["combine"][0].update(component=5), "component"),
            (lambda n: n["next"].update(request=""), "next.request"),
            (lambda n: n["takes"]["01-A"].update(strengths=[""]), "strengths"),
        ]
        for change, message in bad:
            broken = json.loads(json.dumps(notes))
            change(broken)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                rb.validate_notes(broken, components, 1)
        with self.assertRaisesRegex(ValueError, "different pass"):
            rb.validate_notes(notes, components, 2)

    def test_page_embeds_data_without_breaking_out_of_its_script(self):
        page = rb.render_page({"shot": "Gate", "pass": 1, "intent": "</script><script>alert(1)</script> \u2028",
                               "takes": []})
        self.assertNotIn("<script>alert(1)", page)
        self.assertEqual(page_payload(page)["intent"], "</script><script>alert(1)</script> \u2028")
        self.assertIn("default-src 'none'", page)
        self.assertNotRegex(page, r"(?i)\b(?:src|href)=[\"']https?://")


class BoardPageScriptTests(unittest.TestCase):
    """Run the page's pure export logic in Node (when installed) and validate what it exports."""

    def setUp(self):
        self.node = shutil.which("node")
        if self.node is None:
            self.skipTest("Node.js is not installed")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.fx = PassFixture(self.root)
        self.fx.metrics("01-A")
        loaded = rb.load_pass(self.fx.pass_dir, self.fx.brief_path, output_dir=self.root / "board")
        data = rb.page_data(loaded, "downbeat", None, None, rb.dispersion(loaded["takes"], 0.05),
                            rb.structural_divergence(loaded["takes"]), {"observations": {}}, self.root / "board", "k")
        self.page = rb.render_page(data)
        self.data = page_payload(self.page)
        self.components = {t["take"]: len(t["components"]) for t in self.data["takes"]}

    def script(self, element_id):
        return re.search(rf'<script id="{element_id}">(.*?)</script>', self.page, re.S).group(1)

    def node_eval(self, source):
        # Programs go over stdin: Windows limits a command line to 32K characters.
        result = subprocess.run([self.node, "-"], input=source, capture_output=True, text=True, encoding="utf-8",
                                timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def build_notes(self, state):
        program = (self.script("board-logic") + "\nconst D = " + json.dumps(self.data) + ";\n"
                   + "process.stdout.write(JSON.stringify(BoardLogic.buildNotes(D, " + json.dumps(state)
                   + ", '2026-12-08T12:00:00.000Z')));")
        return self.node_eval(program)

    def test_ui_script_parses(self):
        out = self.node_eval("new Function(" + json.dumps(self.script("board-ui")) + "); process.stdout.write('true')")
        self.assertIs(out, True)

    def test_exported_direction_validates_against_the_notes_schema(self):
        state = {"reviewer": "  Director  ", "display": "Studio display",
                 "modes": {"normal-speed-playback": True, "listening": True, "skimmed": True, "metrics": False},
                 "takes": {"01-A": {"verdict": "drop", "strengths": "", "problems": "Reads early\n \nFlat", "keep": [],
                                    "notes": ""},
                           "01-C": {"verdict": "keep", "strengths": "Release", "problems": "", "keep": [1, 9, 1, "0"],
                                    "notes": " the lens "}},
                 "next": {"request": "Hybrid of C's swell with B.", "combine": {"01-C:1": {"include": True, "why": "Lands"}}}}
        out = self.build_notes(state)
        self.assertEqual(out["errors"], [])
        notes = out["notes"]
        self.assertEqual(notes["recorded_by"], {"type": "human", "name": "Director"})
        self.assertEqual(notes["viewing"], {"modes": ["normal-speed-playback", "listening"], "display": "Studio display"})
        self.assertEqual(notes["takes"]["01-A"]["problems"], ["Reads early", "Flat"])
        self.assertEqual(notes["takes"]["01-B"], {"verdict": "undecided", "strengths": [], "problems": [],
                                                  "keep_components": []})
        self.assertEqual(notes["takes"]["01-C"]["keep_components"], [1])
        self.assertEqual(notes["takes"]["01-C"]["notes"], "the lens")
        self.assertEqual(notes["next"]["combine"], [{"take": "01-C", "component": 1, "why": "Lands"}])
        rb.validate_notes(notes, self.components, 1)
        try:
            import explore
        except ImportError:
            return
        explore.validate_notes(notes, self.fx.plans)

    def test_export_refuses_missing_reviewer_and_unexplained_carry_forward(self):
        out = self.build_notes({"takes": {"01-C": {"verdict": "keep", "keep": [0]}},
                                "next": {"request": "", "combine": {"01-C:0": {"include": True}}}})
        self.assertEqual(out["errors"], ["Enter the reviewer name (at most 120 characters).",
                                         "Describe what the next pass should try.",
                                         "Say why 01-C component 0 should carry forward, or untick it."])
        out = self.build_notes({"reviewer": "D", "takes": {"01-C": {"keep": [0]}},
                                "next": {"combine": {"01-C:0": {"include": False}}}})
        self.assertEqual(out["errors"], [])
        self.assertNotIn("next", out["notes"])

    def test_kept_component_can_be_exported_without_a_hybrid_request(self):
        out = self.build_notes({"reviewer": "D", "takes": {"01-C": {"keep": [0]}}})
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["notes"]["takes"]["01-C"]["keep_components"], [0])
        self.assertNotIn("next", out["notes"])

    def test_old_auto_selected_viewing_modes_require_the_reviewer_to_confirm(self):
        program = self.script("board-logic") + """
process.stdout.write(JSON.stringify(BoardLogic.confirmedModes({
  modes: {'normal-speed-playback': true, listening: true, metrics: false},
  touched: {'normal-speed-playback': true, metrics: true}
}, ['normal-speed-playback', 'listening', 'metrics', 'frame-step'])));
"""
        self.assertEqual(self.node_eval(program), {"normal-speed-playback": True, "listening": False,
                                                   "metrics": False, "frame-step": False})

    def test_followers_correct_against_the_frame_clock_at_multiple_rates(self):
        program = self.script("board-logic") + """
process.stdout.write(JSON.stringify([BoardLogic.followerRate(0.002, 24, 1),
  BoardLogic.followerRate(0.035, 24, 1), BoardLogic.followerRate(-0.035, 24, 0.5),
  BoardLogic.followerRate(0.075, 24, 1), BoardLogic.followerRate(0.035, 60, 1)]));
"""
        near, ahead, behind, seek_24, seek_60 = self.node_eval(program)
        self.assertEqual(near, 1)
        self.assertLess(ahead, 1)
        self.assertGreater(behind, 0.5)
        self.assertIsNone(seek_24)
        self.assertIsNone(seek_60)

    def test_grid_maximizes_unobstructed_picture_area_at_different_viewports(self):
        program = self.script("board-logic") + """
process.stdout.write(JSON.stringify([BoardLogic.fitGrid(3, 775, 172, 16/9, 8, 26),
  BoardLogic.fitGrid(4, 775, 420, 16/9, 8, 26), BoardLogic.fitGrid(1, 775, 172, 16/9, 8, 26)]));
"""
        self.assertEqual(self.node_eval(program), [{"columns": 3, "width": 253}, {"columns": 2, "width": 320},
                                                   {"columns": 1, "width": 259}])

    def test_page_helpers(self):
        program = self.script("board-logic") + """
process.stdout.write(JSON.stringify([BoardLogic.timecode(96, 24), BoardLogic.timecode(-25, 24),
  BoardLogic.timecode(86400, 24), BoardLogic.nearestBeat(90, {downbeat: 96, drop: 150}, ['downbeat', 'drop']),
  BoardLogic.signed(0), BoardLogic.signed(-6), BoardLogic.pad(7, 3)]));"""
        self.assertEqual(self.node_eval(program), ["00:00:04:00", "\u221200:00:01:01", "01:00:00:00",
                                                   {"name": "downbeat", "frame": 96, "offset": -6},
                                                   "\u00b10", "\u22126", "007"])


class BoardBuildTests(unittest.TestCase):
    """Full builds with real FFmpeg-encoded clips."""

    def setUp(self):
        self.ffmpeg, self.ffprobe = media_or_skip(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.fx = PassFixture(self.root, real_media=True, ffmpeg=self.ffmpeg, ffprobe=self.ffprobe)
        self.output = self.root / "passes" / "01" / "board"

    def build(self, **kwargs):
        return rb.build_board(self.fx.pass_dir, self.fx.brief_path, self.output, ffmpeg=self.ffmpeg,
                              ffprobe=self.ffprobe, **kwargs)

    def test_builds_every_output_without_metrics(self):
        manifest = json.loads(self.build().read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], rb.SCHEMA)
        self.assertEqual(manifest["creative_review"], "unrecorded")
        self.assertEqual([t["take"] for t in manifest["takes"]], ["01-A", "01-B", "01-C"])
        self.assertTrue(all(t["measured"] is False and t["metrics"] is None for t in manifest["takes"]))
        grid = manifest["outputs"]["grid"]
        self.assertEqual((grid["layout"]["columns"], grid["layout"]["rows"]), (2, 2))
        self.assertEqual(grid["verification"]["decoded_frames"], FRAMES)
        self.assertEqual(grid["verification"]["audio_codec"], "aac")
        self.assertLessEqual(grid["verification"]["seek"]["observed_max_gop_frames"], 12)
        self.assertEqual(grid["width"], 2 * WIDTH)
        self.assertEqual(file_identity(self.output / "grid.mp4"), {k: grid[k] for k in ("size_bytes", "sha256")})
        self.assertEqual(manifest["dispersion"]["status"], "not_measured")
        self.assertEqual(manifest["dispersion"]["near_duplicates"], [])
        self.assertEqual(manifest["inputs"]["brief"]["sha256"], file_identity(self.fx.brief_path)["sha256"])
        page = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertEqual(manifest["outputs"]["index"]["sha256"], file_identity(self.output / "index.html")["sha256"])
        data = page_payload(page)
        self.assertEqual(data["creative_review"], "unrecorded")
        self.assertIs(data["has_reference_audio"], True)
        for take in data["takes"]:
            self.assertIsNone(take["metrics"])
            from urllib.parse import unquote
            self.assertEqual((self.output / unquote(take["media"])).resolve(),
                             (self.fx.take_dir(take["take"]) / "clip" / "review.mp4").resolve())
        waveform = data["waveform"]
        self.assertEqual(len(waveform["peak"]), FRAMES * waveform["bins_per_frame"])
        loudest = max(range(len(waveform["peak"])), key=waveform["peak"].__getitem__) // waveform["bins_per_frame"]
        self.assertIn(loudest, (BEAT - 1, BEAT, BEAT + 1))
        stills = manifest["outputs"]["stills"]
        if rb.load_pillow() is None:
            self.assertEqual(stills["status"], "skipped")
            self.assertIsNone(manifest["outputs"]["contact_sheet"])
        else:
            self.assertEqual(stills["status"], "drawn")
            sheet = manifest["outputs"]["contact_sheet"]
            self.assertEqual([c["frame"] for c in sheet["columns"]], [0, 6, 10, 12, 14, 18, 23])
            self.assertEqual(sorted(manifest["outputs"]["observations"]), ["01-A", "01-B", "01-C"])
            for name in ["contact-sheet.png"] + [f"observation-{t}.png" for t in ("01-A", "01-B", "01-C")]:
                self.assertEqual((self.output / name).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        leftovers = [p.name for p in self.output.parent.iterdir() if p.name.endswith(".building")]
        self.assertEqual(leftovers, [])
        with self.assertRaises(FileExistsError):
            self.build()

    def test_metrics_drive_dispersion_checks_and_page_evidence(self):
        self.fx.metrics("01-A", descriptor=[0.1, 0.2, 0.3, 0.4])
        self.fx.metrics("01-B", descriptor=[0.1, 0.2, 0.3, 0.41], statuses=("fail", "pass", "unmeasured"), readable=3)
        self.fx.metrics("01-C", descriptor=[0.9, 0.9, 0.1, 0.0], hit=BEAT + 3)
        manifest = json.loads(self.build().read_text(encoding="utf-8"))
        disp = manifest["dispersion"]
        self.assertEqual(disp["status"], "measured")
        self.assertEqual([row["pair"] for row in disp["near_duplicates"]], [["01-A", "01-B"]])
        self.assertEqual(manifest["takes"][1]["protected"], {"restraint": "fail", "hit": "pass", "wordmark": "unmeasured"})
        self.assertEqual(manifest["takes"][0]["metrics"]["sha256"],
                         file_identity(self.fx.take_dir("01-A") / "metrics.json")["sha256"])
        data = page_payload((self.output / "index.html").read_text(encoding="utf-8"))
        self.assertAlmostEqual(data["motion_peak"], 0.2)
        self.assertEqual(data["takes"][2]["metrics"]["events"]["hit"], BEAT + 3)
        if rb.load_pillow() is not None:
            observation = manifest["outputs"]["observations"]["01-B"]
            self.assertTrue(observation["measured"])
            self.assertIn({"frame": 3, "label": "readable"}, observation["frames"])

    def test_selected_takes_and_primary_beat_are_explicit(self):
        with self.assertRaisesRegex(ValueError, "--beat must name"):
            self.build(beat="drop")
        self.assertFalse(self.output.exists())
        manifest = json.loads(self.build(takes=["01-B"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["omitted_takes"], ["01-A", "01-C"])
        self.assertEqual(manifest["outputs"]["grid"]["layout"]["columns"], 1)

    def test_without_pillow_the_stills_are_skipped_with_a_reason(self):
        with patch.object(rb, "load_pillow", return_value=None):
            manifest = json.loads(self.build().read_text(encoding="utf-8"))
        self.assertEqual(manifest["outputs"]["stills"]["status"], "skipped")
        self.assertIn("Pillow", manifest["outputs"]["stills"]["reason"])
        self.assertEqual(manifest["outputs"]["observations"], {})
        self.assertFalse((self.output / "contact-sheet.png").exists())
        self.assertIsNone(page_payload((self.output / "index.html").read_text(encoding="utf-8"))["links"]["contact_sheet"])

    def test_stills_refuse_a_png_changed_after_encoding(self):
        if rb.load_pillow() is None:
            self.skipTest("Pillow is not installed")
        frame = self.fx.take_dir("01-C") / "render" / "frames" / "review_0012_0012.png"
        frame.write_bytes(png(WIDTH, HEIGHT, (0, 0, 0), 3))
        with self.assertRaisesRegex(ValueError, "01-C: frames/review_0012_0012.png changed after it was encoded"):
            self.build()
        self.assertFalse(self.output.exists())
        self.assertEqual([p.name for p in self.output.parent.iterdir() if p.name.endswith(".building")], [])


if __name__ == "__main__":
    unittest.main()
