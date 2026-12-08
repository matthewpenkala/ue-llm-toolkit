import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import review_preflight as preflight


class ReviewPreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = self.root / "toolchain.json"

    def write_manifest(self, *entries):
        self.manifest.write_text(json.dumps({
            "toolchain_version": 1, "root": str(self.root), "tools": entries,
        }), encoding="utf-8")

    def test_companion_manifest_is_location_only(self):
        declared_python = self.root / "selected-python.exe"
        declared_python.touch()
        wrong_kind = self.root / "is-a-directory"
        wrong_kind.mkdir()
        self.write_manifest(
            {"id": "analysis-python", "kind": "executable", "path": declared_python.name, "version": "3.12"},
            {"id": "opentimelineio", "kind": "file", "path": str(self.root / "missing")},
            {"id": "librosa", "kind": "file", "path": wrong_kind.name},
        )
        with patch.object(preflight.subprocess, "run", side_effect=AssertionError("must not launch")):
            report = preflight.check_companions(self.manifest)
        self.assertEqual("read", report["status"])
        tools = report["tools"]
        self.assertEqual({"status": "located", "path": str(declared_python), "declared_version": "3.12"},
                         tools["analysis-python"])
        self.assertEqual("missing", tools["opentimelineio"]["status"])
        self.assertEqual("error", tools["librosa"]["status"])
        self.assertEqual("skipped", tools["rapidocr"]["status"])

    def test_invalid_manifest_is_reported(self):
        self.write_manifest({"id": "rapidocr", "kind": "file", "path": "../elsewhere"})
        self.assertEqual("error", preflight.check_companions(self.manifest)["status"])
        self.manifest.write_text("{", encoding="utf-8")
        self.assertEqual("error", preflight.check_companions(self.manifest)["status"])
        self.assertEqual("skipped", preflight.check_companions(None)["status"])

    def test_media_uses_ffprobe_sibling_and_exact_encoder_names(self):
        encoder = self.root / "ffmpeg.exe"
        encoder.touch()
        probe = self.root / "ffprobe.exe"
        probe.touch()
        responses = ["ffmpeg version test\n", "ffprobe version test\n",
                     " V....D libx264rgb description\n A....D aac_mf description\n"]
        with patch("review_clip.shutil.which", side_effect=lambda name: name), \
                patch.object(preflight, "run_probe", side_effect=responses) as run:
            report = preflight.check_media(None, str(probe))
        self.assertEqual(encoder, run.call_args_list[0].args[0])
        self.assertEqual(probe, run.call_args_list[1].args[0])
        self.assertEqual("error", report["status"])
        self.assertEqual([], report["encoders"])
        self.assertIn("aac, libx264", report["detail"])

        responses[-1] += " V....D libx264 description\n A....D aac description\n"
        with patch("review_clip.shutil.which", side_effect=lambda name: name), \
                patch.object(preflight, "run_probe", side_effect=responses):
            report = preflight.check_media(None, str(probe))
        self.assertEqual("verified", report["status"])
        self.assertEqual(str(encoder), report["ffmpeg"]["path"])
        self.assertEqual(["aac", "libx264"], report["encoders"])

    def test_probe_has_timeout_and_no_stdin(self):
        expired = subprocess.TimeoutExpired(["ffmpeg"], preflight.PROBE_TIMEOUT)
        with patch.object(preflight.subprocess, "run", side_effect=expired) as run:
            report = preflight.check_otio(True)
        self.assertEqual("error", report["status"])
        self.assertIn("timed out", report["detail"])
        self.assertEqual([sys.executable, "-I", "-B", "-c"], run.call_args.args[0][:4])
        self.assertEqual(subprocess.DEVNULL, run.call_args.kwargs["stdin"])
        self.assertEqual(preflight.PROBE_TIMEOUT, run.call_args.kwargs["timeout"])

    def test_sdk_import_failure_is_distinct_from_missing_package(self):
        with patch.object(preflight, "run_probe", return_value='{"status": "missing"}'):
            self.assertEqual("missing", preflight.check_otio(True)["status"])
        problem = RuntimeError("ImportError: DLL load failed")
        with patch.object(preflight, "run_probe", side_effect=problem):
            self.assertEqual({"status": "error", "detail": str(problem)}, preflight.check_otio(True))
        with patch.object(preflight, "run_probe", return_value="[]"):
            self.assertEqual("error", preflight.check_otio(True)["status"])

    def test_cli_exit_code_distinguishes_optional_and_required_checks(self):
        outcomes = [
            ([], "verified", "skipped", "skipped", 0),
            (["--require-otio"], "verified", "missing", "read", 1),
            (["--require-otio"], "verified", "verified", "read", 0),
            ([], "missing", "skipped", "read", 1),
            ([], "verified", "skipped", "error", 1),
        ]
        for args, media, otio, companions, expected in outcomes:
            with self.subTest(args=args, media=media, otio=otio, companions=companions):
                output = io.StringIO()
                with patch.object(preflight, "check_media", return_value={"status": media}), \
                        patch.object(preflight, "check_otio", return_value={"status": otio}), \
                        patch.object(preflight, "check_companions", return_value={"status": companions}), \
                        redirect_stdout(output):
                    self.assertEqual(expected, preflight.main(["--json", *args]))
                self.assertEqual(otio, json.loads(output.getvalue())["otio"]["status"])


if __name__ == "__main__":
    unittest.main()
