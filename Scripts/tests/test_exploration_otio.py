import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from exploration_otio import SCHEMA, build_timeline  # noqa: E402
from review_clip import file_identity  # noqa: E402
from test_review_board import BEAT, FRAMES, PassFixture, write_json  # noqa: E402


class ExplorationOTIOTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.fx = PassFixture(self.root)
        self.output = self.root / "pass-01.otio"

    def build(self, **kwargs):
        build_timeline(self.fx.pass_dir, self.fx.brief_path, self.output, **kwargs)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def movie(self, take):
        return self.fx.take_dir(take) / "clip" / "review.mp4"

    def test_one_picture_track_per_take_with_one_enabled_and_the_shared_cue(self):
        timeline = self.build(active="01-B")
        meta = timeline["metadata"]["ue_llm_toolkit"]
        self.assertEqual(meta["schema"], SCHEMA)
        self.assertEqual((meta["active_take"], meta["takes"]), ("01-B", ["01-A", "01-B", "01-C"]))
        self.assertEqual(meta["creative_review"], "unrecorded")
        self.assertEqual(meta["display_rate"], {"numerator": 24, "denominator": 1})
        self.assertEqual(meta["brief"], file_identity(self.fx.brief_path))
        self.assertEqual(timeline["global_start_time"], {"OTIO_SCHEMA": "RationalTime.1", "value": 0.0, "rate": 24.0})
        tracks = timeline["tracks"]["children"]
        self.assertEqual([(t["name"], t["kind"], t["enabled"]) for t in tracks],
                         [("01-A Approach", "Video", False), ("01-C Punch", "Video", False),
                          ("01-B Swell", "Video", True), ("Reference audio", "Audio", True)])
        for track in tracks:
            clip = track["children"][0]
            self.assertEqual(clip["source_range"]["start_time"]["value"], 0)
            self.assertEqual(clip["source_range"]["duration"]["value"], FRAMES)
            self.assertEqual(clip["media_references"]["DEFAULT_MEDIA"]["available_range"], clip["source_range"])
        picture = {t["name"].split()[0]: t["children"][0] for t in tracks[:3]}
        for take, clip in picture.items():
            self.assertEqual(clip["media_references"]["DEFAULT_MEDIA"]["target_url"], self.movie(take).as_uri())
            record = clip["metadata"]["ue_llm_toolkit"]
            plan = next(p for p in self.fx.plans if p["take"] == take)
            authored = next(a for a in self.fx.author["takes"] if a["take"] == take)
            self.assertEqual(record["sequence"], plan["sequence"])
            self.assertEqual(record["take_number"], plan["take_number"])
            self.assertEqual(record["package_sha256"], authored["package_sha256"])
            self.assertEqual(record["origin"], {"kind": "proposal", "by": "agent"})
            self.assertEqual(record["review_media"], file_identity(self.movie(take)))
            self.assertEqual([c["use"] for c in record["components"]], [c["use"] for c in plan["provenance"]["components"]])
            self.assertIsNone(record["metrics"])
            self.assertEqual(clip["markers"], [])
        audio = tracks[3]["children"][0]
        self.assertEqual(audio["media_references"]["DEFAULT_MEDIA"]["target_url"], self.movie("01-B").as_uri())
        self.assertEqual(audio["metadata"]["ue_llm_toolkit"]["reference_audio"]["sha256"], file_identity(self.fx.wav)["sha256"])
        for markers in (audio["markers"], timeline["tracks"]["markers"]):
            self.assertEqual([(m["name"], m["marked_range"]["start_time"]["value"], m["color"]) for m in markers],
                             [("downbeat", BEAT, "YELLOW")])

    def test_measured_events_mark_each_clip_and_relative_media(self):
        self.fx.metrics("01-C", readable=10, hit=13)
        directory = self.root / "edit"
        directory.mkdir()
        self.output = directory / "pass.otio"
        timeline = self.build(relative_media=True, takes=["01-C", "01-A"])
        tracks = timeline["tracks"]["children"]
        self.assertEqual([t["name"] for t in tracks], ["01-C Punch", "01-A Approach", "Reference audio"])
        self.assertEqual(timeline["metadata"]["ue_llm_toolkit"]["omitted_takes"], ["01-B"])
        clip = tracks[0]["children"][0]
        self.assertEqual([(m["name"], m["marked_range"]["start_time"]["value"]) for m in clip["markers"]],
                         [("readable", 10), ("lock", BEAT), ("hit", 13)])
        self.assertEqual(clip["metadata"]["ue_llm_toolkit"]["metrics"]["protected"],
                         {"restraint": "pass", "hit": "pass", "wordmark": "unmeasured"})
        target = clip["media_references"]["DEFAULT_MEDIA"]["target_url"]
        self.assertTrue(target.startswith("../"))
        self.assertEqual((directory / unquote(target)).resolve(), self.movie("01-C"))

    def test_refusals(self):
        with self.assertRaisesRegex(ValueError, "--active must name a take"):
            self.build(active="01-Z", takes=None)
        with self.assertRaisesRegex(ValueError, "--active must name a take"):
            self.build(active="01-B", takes=["01-A"])
        self.assertFalse(self.output.exists())
        with self.assertRaisesRegex(ValueError, ".otio extension"):
            build_timeline(self.fx.pass_dir, self.fx.brief_path, self.root / "cut.json")
        self.output.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.build()
        self.assertEqual(self.output.read_bytes(), b"existing")
        self.output.unlink()
        self.movie("01-A").write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "01-A review clip size or SHA-256 mismatch"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_silent_pass_has_no_audio_track(self):
        for index, take in enumerate(self.fx.takes):
            receipt = self.fx.take_dir(take) / "clip" / "review-clip.json"
            data = json.loads(receipt.read_text(encoding="utf-8"))
            data["reference_audio"] = None
            data["verification"]["audio_codec"] = None
            write_json(receipt, data)
        timeline = self.build()
        self.assertEqual([t["kind"] for t in timeline["tracks"]["children"]], ["Video", "Video", "Video"])
        self.assertIsNone(timeline["metadata"]["ue_llm_toolkit"]["reference_audio"])
        self.assertEqual([m["name"] for m in timeline["tracks"]["markers"]], ["downbeat"])

    def test_official_open_timeline_io_reads_the_exploration(self):
        try:
            import opentimelineio as otio
        except ImportError:
            self.skipTest("The official OpenTimelineIO SDK is optional")
        self.fx.metrics("01-A")
        self.build(active="01-C")
        timeline = otio.adapters.read_from_string(otio.adapters.write_to_string(
            otio.adapters.read_from_file(str(self.output))))
        self.assertEqual(timeline.duration().value, FRAMES)
        self.assertEqual(timeline.duration().rate, 24)
        pictures = timeline.video_tracks()
        self.assertEqual([(t.name, t.enabled) for t in pictures],
                         [("01-A Approach", False), ("01-B Swell", False), ("01-C Punch", True)])
        flattened = otio.algorithms.flatten_stack(pictures)
        self.assertEqual([c.metadata["ue_llm_toolkit"]["take"] for c in flattened], ["01-C"])
        self.assertEqual([(m.name, m.marked_range.start_time.value) for m in timeline.tracks.markers], [("downbeat", BEAT)])
        approach = pictures[0][0]
        self.assertEqual([m.name for m in approach.markers], ["readable", "lock", "hit"])
        self.assertEqual(approach.markers[0].color, "GREEN")
        self.assertEqual(timeline.audio_tracks()[0][0].media_reference.target_url, pictures[-1][0].media_reference.target_url)


if __name__ == "__main__":
    unittest.main()
