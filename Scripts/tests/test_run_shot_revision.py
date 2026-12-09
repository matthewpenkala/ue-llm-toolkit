import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
from run_shot_revision import run
from shot_revision import digest, file_digest, plan_revision, revision_evidence
from test_shot_revision import fixture


class ShotCommandletTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve(strict=True)
        self.editor = root / "UnrealEditor-Cmd.exe"
        self.editor.touch()
        self.project = root / "Engineering Fixture.uproject"
        self.project.write_text("{}", encoding="utf-8")
        self.sequence_file = root / "Content" / "Cinematics" / "Shot.uasset"
        self.sequence_file.parent.mkdir(parents=True)
        self.sequence_file.write_bytes(b"saved sequence bytes")
        self.request = {
            "operation": "inspect",
            "project_file": str(self.project),
            "sequence": "/Game/Cinematics/Shot.Shot",
        }
        self.request_file = root / "input.json"
        self.request_file.write_text(json.dumps(self.request), encoding="utf-8")
        self.receipt = root / "receipt.json"

    def success_receipt(self):
        identity = {
            "project_file": str(self.project), "sequence": self.request["sequence"],
            "source_file_sha256": file_digest(self.sequence_file), "snapshot": {"schema_version": 1},
        }
        return {
            **identity, "operation": "inspect", "status": "succeeded", "editor_pid": 408,
            "request_sha256": digest(self.request), "snapshot_sha256": digest(identity),
            "engine_version": "5.7.4", "launcher_completion": "pending",
        }

    def test_staged_request_and_exact_success_receipt(self):
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408

            def finish(*, timeout):
                self.assertEqual(timeout, 10)
                environment = start.call_args.args[-1]
                self.assertEqual(Path(environment["UE_TOOLKIT_SHOT_REQUEST"]).read_bytes(), self.request_file.read_bytes())
                identity = {
                    "project_file": str(self.project), "sequence": self.request["sequence"],
                    "source_file_sha256": file_digest(self.sequence_file),
                    "snapshot": {"schema_version": 1},
                }
                self.receipt.write_text(json.dumps({
                    **identity, "operation": "inspect", "status": "succeeded", "editor_pid": 408,
                    "request_sha256": digest(self.request), "snapshot_sha256": digest(identity),
                    "engine_version": "5.7.4", "launcher_completion": "pending",
                }), encoding="utf-8")
                return 0

            start.return_value.wait.side_effect = finish
            self.assertEqual(run(self.editor, self.request_file, self.receipt, 10), self.receipt)
            self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "verified")

    def test_old_receipt_stops_before_launch(self):
        self.receipt.touch()
        with patch("run_shot_revision.start_commandlet") as start:
            with self.assertRaisesRegex(FileExistsError, "fresh receipt"):
                run(self.editor, self.request_file, self.receipt, 10)
            start.assert_not_called()

    def test_wrong_request_digest_is_never_a_success(self):
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408

            def finish(**_):
                self.receipt.write_text(json.dumps({
                    **self.request, "status": "succeeded", "editor_pid": 408, "request_sha256": "different",
                }), encoding="utf-8")
                return 0

            start.return_value.wait.side_effect = finish
            with self.assertRaisesRegex(RuntimeError, "does not match this run"):
                run(self.editor, self.request_file, self.receipt, 10)

    def test_minimal_success_without_the_native_snapshot_is_rejected(self):
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408

            def finish(**_):
                self.receipt.write_text(json.dumps({
                    **self.request, "status": "succeeded", "editor_pid": 408,
                    "request_sha256": digest(self.request), "launcher_completion": "pending",
                }), encoding="utf-8")
                return 0

            start.return_value.wait.side_effect = finish
            with self.assertRaisesRegex(RuntimeError, "receipt is incomplete"):
                run(self.editor, self.request_file, self.receipt, 10)

    def test_success_written_before_shutdown_failure_remains_pending(self):
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408

            def finish(**_):
                self.receipt.write_text(json.dumps(self.success_receipt()), encoding="utf-8")
                return 1

            start.return_value.wait.side_effect = finish
            with self.assertRaisesRegex(RuntimeError, "Unreal exited 1"):
                run(self.editor, self.request_file, self.receipt, 10)
            self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "pending")

    def test_saved_package_change_prevents_completion(self):
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408

            def finish(**_):
                self.receipt.write_text(json.dumps(self.success_receipt()), encoding="utf-8")
                self.sequence_file.write_bytes(b"changed after inspection")
                return 0

            start.return_value.wait.side_effect = finish
            with self.assertRaisesRegex(RuntimeError, "saved package changed"):
                run(self.editor, self.request_file, self.receipt, 10)
            self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "pending")

    def test_existing_candidate_requires_unchanged_bytes_and_exact_operation(self):
        candidate = self.sequence_file.with_name("Candidate.uasset")
        original = b"native candidate"
        candidate.write_bytes(original)
        snapshot, control = fixture()
        snapshot["schema_version"] = 2
        common = self.success_receipt()
        identity = {key: common[key] for key in ("project_file", "sequence", "source_file_sha256")}
        identity["snapshot"] = snapshot
        self.request.update(operation="verify_existing", output_sequence="/Game/Cinematics/Candidate.Candidate",
                            expected_snapshot_sha256=digest(identity), control=control, new_tick=501)
        self.request_file.write_text(json.dumps(self.request), encoding="utf-8")
        after = plan_revision(snapshot, self.request)
        verified = {**common, **identity, "operation": "verify_existing", "request_sha256": digest(self.request),
                    "output_sequence": self.request["output_sequence"], "output_file_sha256": file_digest(candidate),
                    "snapshot_sha256": digest(identity), "after_snapshot": after,
                    "readback": "existing_saved_package_inspected", **revision_evidence(snapshot, after, self.request)}
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408
            for mode in ("mutated candidate", "wrong readback", "matching candidate"):
                with self.subTest(mode=mode):
                    self.receipt.unlink(missing_ok=True)
                    candidate.write_bytes(original)
                    pending = dict(verified)
                    if mode == "wrong readback":
                        pending["readback"] = "saved_package_reloaded"

                    def finish(**_):
                        self.receipt.write_text(json.dumps(pending), encoding="utf-8")
                        if mode == "mutated candidate":
                            candidate.write_bytes(b"saved again after commandlet read")
                        return 0

                    start.return_value.wait.side_effect = finish
                    if mode == "matching candidate":
                        self.assertEqual(run(self.editor, self.request_file, self.receipt, 10), self.receipt)
                        self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "verified")
                    else:
                        with self.assertRaisesRegex(RuntimeError, "saved package"):
                            run(self.editor, self.request_file, self.receipt, 10)
                        self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "pending")

    def test_atomic_publication_failure_preserves_pending_receipt(self):
        with patch("run_shot_revision.start_commandlet") as start:
            start.return_value.pid = 408

            def finish(**_):
                self.receipt.write_text(json.dumps(self.success_receipt()), encoding="utf-8")
                return 0

            start.return_value.wait.side_effect = finish
            with patch("run_shot_revision.os.replace", side_effect=OSError("publication failed")):
                with self.assertRaisesRegex(OSError, "publication failed"):
                    run(self.editor, self.request_file, self.receipt, 10)
            self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "pending")
            self.assertFalse(list(self.receipt.parent.glob("tmp*")))

    def test_timeout_reaps_owned_process(self):
        with patch("run_shot_revision.start_commandlet") as start:
            process = start.return_value
            process.wait.side_effect = [subprocess.TimeoutExpired("editor", 10), 1]
            with self.assertRaises(subprocess.TimeoutExpired):
                run(self.editor, self.request_file, self.receipt, 10)
            process.kill.assert_called_once_with()
            self.assertEqual(process.wait.call_count, 2)

    def test_timeout_after_native_success_keeps_receipt_pending(self):
        with patch("run_shot_revision.start_commandlet") as start:
            process = start.return_value
            process.pid = 408

            def finish(**_):
                self.receipt.write_text(json.dumps(self.success_receipt()), encoding="utf-8")
                raise subprocess.TimeoutExpired("editor", 10)

            process.wait.side_effect = lambda **kwargs: finish(**kwargs) if "timeout" in kwargs else 1
            with self.assertRaises(subprocess.TimeoutExpired):
                run(self.editor, self.request_file, self.receipt, 10)
            process.kill.assert_called_once_with()
            self.assertEqual(json.loads(self.receipt.read_text())["launcher_completion"], "pending")
