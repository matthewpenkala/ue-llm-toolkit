"""Tests for editor_job: command construction and receipt verification, with Unreal simulated.

subprocess.Popen is replaced by a fake editor that reads the request snapshot named by the
environment variable (as treatment_stage/treatment_author do) and writes a receipt, so every
launcher check (PID, status, exit code, missing receipt, pending marker) runs without Unreal.
Tests marked expectedFailure document defects found in review.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import editor_job  # noqa: E402

ENV = "UE_TOOLKIT_TEST_REQUEST"


def windows_argv(command):
    """Tokenise a command line exactly as Windows (CommandLineToArgvW) does."""
    import ctypes
    from ctypes import wintypes

    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    count = ctypes.c_int()
    argv = parse(command, ctypes.byref(count))
    try:
        return [argv[i] for i in range(count.value)]
    finally:
        free(ctypes.cast(argv, ctypes.c_void_p))


class FakeEditor:
    """Stands in for subprocess.Popen: one 'Unreal' process that writes a receipt when waited on."""

    def __init__(self, *, pid=4242, exit_code=0, receipt=None, write=True, raise_on_wait=None, engine_cwd=None):
        self.pid = pid
        self.exit_code = exit_code
        self.receipt = receipt if receipt is not None else {"status": "succeeded", "launcher_completion": "pending"}
        self.write = write
        self.raise_on_wait = raise_on_wait
        self.engine_cwd = engine_cwd
        self.calls = []
        self.killed = False
        self.request = None
        self.snapshot_path = None

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return self

    def wait(self, timeout=None):
        self.timeout = timeout
        if self.killed:
            return -9
        if self.raise_on_wait is not None:
            raise self.raise_on_wait
        _, kwargs = self.calls[-1]
        self.snapshot_path = Path(kwargs["env"][ENV])
        self.request = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
        if self.write:
            target = Path(self.request["receipt"])
            if not target.is_absolute() and self.engine_cwd is not None:
                # Unreal moves its working directory to Engine/Binaries at startup.
                target = Path(self.engine_cwd) / target
            if not target.parent.is_dir():
                return 1  # the job script cannot write its receipt and the editor exits with an error
            payload = {"schema": "ue-llm-toolkit.test-job.v1", "editor_pid": self.pid, **self.receipt}
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, target)
        return self.exit_code

    def kill(self):
        self.killed = True


class EditorJobCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="editor-job-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)
        self.editor = self.root / "Unreal Engine" / "Binaries" / "UnrealEditor-Cmd.exe"
        self.project = self.root / "My Project" / "Lab.uproject"
        self.script = self.root / "Toolkit Scripts" / "treatment_job.py"
        for path in (self.editor, self.project, self.script):
            path.parent.mkdir(parents=True)
            path.write_text("fixture", encoding="utf-8")
        self.receipts = self.root / "pass 01"
        self.receipts.mkdir()
        self.receipt = self.receipts / "job.json"
        self.request = {"operation": "inspect_stage", "project_file": str(self.project), "brief": {"shot": "T"}}

    def run_job(self, fake, **kwargs):
        options = {"timeout": 30, **kwargs}
        receipt = options.pop("receipt", self.receipt)
        script = options.pop("script", self.script)
        self.stderr = io.StringIO()
        with mock.patch.object(editor_job.subprocess, "Popen", fake), contextlib.redirect_stderr(self.stderr):
            return editor_job.run_job(self.editor, self.project, script, ENV, self.request, receipt, **options)


class RunJobTests(EditorJobCase):
    def test_successful_job_is_verified_and_rewritten(self):
        fake = FakeEditor(receipt={"status": "succeeded", "launcher_completion": "pending", "takes": [1, 2]})
        result = self.run_job(fake)
        self.assertEqual(result["launcher_completion"], "verified")
        self.assertEqual(result["editor_pid"], 4242)
        self.assertEqual(result["takes"], [1, 2])
        log = Path(result["unreal_log"])
        self.assertEqual(log.parent, self.receipts)
        self.assertRegex(log.name, r"^treatment_job-[0-9a-f]{12}\.unreal\.log$")
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8")), result)
        self.assertEqual(sorted(p.name for p in self.receipts.iterdir()), ["job.json"], "no temporary files left")
        self.assertEqual(fake.request, {**self.request, "receipt": str(self.receipt)})
        self.assertFalse(fake.snapshot_path.exists(), "the request snapshot is private and removed")
        self.assertFalse(fake.snapshot_path.parent.exists())
        self.assertEqual(fake.timeout, 30)
        self.assertEqual(self.stderr.getvalue().strip(), f"Unreal log: {log}")

    def test_process_is_isolated_and_named_by_environment(self):
        fake = FakeEditor()
        self.run_job(fake)
        command, kwargs = fake.calls[0]
        self.assertEqual(kwargs["executable"], str(self.editor.resolve()))
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(kwargs["env"]["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertTrue(Path(kwargs["env"][ENV]).is_absolute())
        for name, value in os.environ.items():
            if name != ENV:
                self.assertEqual(kwargs["env"].get(name), value)
        if os.name == "nt":
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
            self.assertIsInstance(command, str)
        self.assertNotIn("receipt", self.request, "the caller's request is not modified")

    def test_log_directory_can_be_separate(self):
        logs = self.root / "logs"
        logs.mkdir()
        result = self.run_job(FakeEditor(), log_dir=logs)
        self.assertEqual(Path(result["unreal_log"]).parent, logs)

    def test_receipt_from_another_process_is_refused(self):
        fake = FakeEditor(pid=4242)
        fake.receipt = {"status": "succeeded", "launcher_completion": "pending", "editor_pid": 9999}
        with self.assertRaisesRegex(RuntimeError, "does not belong to this process"):
            self.run_job(fake)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["launcher_completion"], "pending")

    def test_missing_pid_is_refused(self):
        fake = FakeEditor()
        fake.receipt = {"status": "succeeded", "launcher_completion": "pending", "editor_pid": None}
        with self.assertRaisesRegex(RuntimeError, "does not belong to this process"):
            self.run_job(fake)

    def test_failed_job_reports_its_error(self):
        fake = FakeEditor(exit_code=0, receipt={"status": "failed", "error": "ValueError: no stage map"})
        with self.assertRaisesRegex(RuntimeError, r"Unreal job failed \(exit 0\): ValueError: no stage map"):
            self.run_job(fake)
        fake = FakeEditor(exit_code=3, receipt={"status": "failed", "error": "boom"})
        with self.assertRaisesRegex(RuntimeError, r"exit 3\): boom"):
            self.run_job(fake, receipt=self.receipts / "second.json")

    def test_non_zero_exit_after_success_is_refused(self):
        fake = FakeEditor(exit_code=1)
        with self.assertRaisesRegex(RuntimeError, "exited 1 after reporting success"):
            self.run_job(fake)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["launcher_completion"], "pending")

    def test_missing_receipt_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, r"Unreal exited 7 without a receipt\. See .*\.unreal\.log"):
            self.run_job(FakeEditor(exit_code=7, write=False))

    def test_receipt_must_be_pending(self):
        for marker in ("verified", None, "done"):
            receipt = {"status": "succeeded"}
            if marker is not None:
                receipt["launcher_completion"] = marker
            path = self.receipts / f"pending-{marker}.json"
            with self.subTest(marker=marker), self.assertRaisesRegex(RuntimeError, "Expected a pending receipt"):
                self.run_job(FakeEditor(receipt=receipt), receipt=path)

    def test_existing_receipt_is_never_overwritten_or_launched(self):
        self.receipt.write_text('{"keep": true}', encoding="utf-8")
        fake = FakeEditor()
        with self.assertRaisesRegex(FileExistsError, "fresh receipt path"):
            self.run_job(fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.receipt.read_text(encoding="utf-8"), '{"keep": true}')

    def test_missing_inputs_are_refused_before_launch(self):
        fake = FakeEditor()
        with self.assertRaisesRegex(FileNotFoundError, "Receipt directory does not exist"):
            self.run_job(fake, receipt=self.root / "missing" / "job.json")
        with mock.patch.object(editor_job.subprocess, "Popen", fake), self.assertRaises(FileNotFoundError):
            editor_job.run_job(self.root / "missing.exe", self.project, self.script, ENV, self.request, self.receipt)
        with mock.patch.object(editor_job.subprocess, "Popen", fake), self.assertRaises(FileNotFoundError):
            editor_job.run_job(self.editor, self.root / "missing.uproject", self.script, ENV, self.request,
                               self.receipt)
        self.assertEqual(fake.calls, [])

    def test_timeout_kills_the_editor_and_cleans_the_snapshot(self):
        fake = FakeEditor(raise_on_wait=subprocess.TimeoutExpired("UnrealEditor-Cmd", 30))
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_job(fake)
        self.assertTrue(fake.killed)
        snapshot = Path(fake.calls[0][1]["env"][ENV])
        self.assertFalse(snapshot.exists())
        self.assertFalse(self.receipt.exists())

    def test_interrupt_kills_the_editor(self):
        fake = FakeEditor(raise_on_wait=KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.run_job(fake)
        self.assertTrue(fake.killed)

    def test_relative_receipt_paths_reach_unreal_as_absolute_paths(self):
        # Regression for a defect found in review and fixed: editor_job.py:47/55: `receipt = Path(receipt)` is never resolved, so a relative receipt (and a
        # relative log_dir) is passed to Unreal verbatim. UnrealEditor changes its working directory to
        # Engine/Binaries at startup, so the receipt lands there and the launcher reports "exited without a
        # receipt". Suggested fix: receipt = Path(receipt).resolve() (and resolve log_dir) before launching.
        engine_cwd = self.root / "Unreal Engine" / "Binaries"
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        fake = FakeEditor(engine_cwd=engine_cwd)
        result = self.run_job(fake, receipt=Path("pass 01") / "relative.json")
        self.assertTrue(Path(fake.request["receipt"]).is_absolute(), fake.request["receipt"])
        self.assertTrue(Path(result["unreal_log"]).is_absolute(), result["unreal_log"])


class BuildCommandTests(EditorJobCase):
    def command(self, **options):
        log = self.receipts / "treatment_job-0123456789ab.unreal.log"
        return editor_job.build_command(self.editor, self.project, self.script, log,
                                        **{"full_editor": True, "no_cef": True, **options}), log

    def flags(self, argv):
        return argv[2:]

    @unittest.skipUnless(os.name == "nt", "Windows command-line quoting")
    def test_windows_full_editor_command_tokenises_exactly(self):
        command, log = self.command()
        self.assertIsInstance(command, str)
        argv = windows_argv(command)
        self.assertEqual(argv[:2], [str(self.editor), str(self.project)])
        self.assertEqual(self.flags(argv), ["-unattended", "-nop4", "-nosplash", "-nosound", "-NoLiveCoding",
                                            "-ddc=NoShared", f"-DisablePlugins={editor_job.DISABLED_PLUGINS}",
                                            "-RenderOffscreen", "-nocef", f"-abslog={log}",
                                            f"-ExecutePythonScript={self.script.as_posix()}"])
        self.assertIn(f'-ExecutePythonScript="{self.script.as_posix()}"', command)
        self.assertIn(f'-abslog="{log}"', command)
        self.assertNotIn("\\", command.split("-ExecutePythonScript=", 1)[1])

    @unittest.skipUnless(os.name == "nt", "Windows command-line quoting")
    def test_windows_commandlet_command(self):
        command, log = self.command(full_editor=False, no_cef=False)
        argv = windows_argv(command)
        self.assertEqual(argv[2], "-run=pythonscript")
        self.assertIn("-nullrhi", argv)
        self.assertNotIn("-RenderOffscreen", argv)
        self.assertNotIn("-nocef", argv)
        self.assertEqual(argv[-1], f"-Script={self.script.as_posix()}")
        self.assertFalse(any(a.startswith("-ExecutePythonScript") for a in argv))

    def test_posix_command_is_an_argument_list(self):
        with mock.patch.object(editor_job, "os", SimpleNamespace(name="posix")):
            command, log = self.command()
            commandlet, _ = self.command(full_editor=False, no_cef=False)
        self.assertIsInstance(command, list)
        self.assertEqual(command[:2], [str(self.editor), str(self.project)])
        self.assertEqual(command[-2:], [f"-abslog={log}", f"-ExecutePythonScript={self.script.as_posix()}"])
        self.assertIn("-RenderOffscreen", command)
        self.assertIn("-nocef", command)
        self.assertEqual(commandlet[2], "-run=pythonscript")
        self.assertEqual(commandlet[-1], f"-Script={self.script.as_posix()}")
        self.assertIn("-nullrhi", commandlet)
        self.assertNotIn("-nocef", commandlet)

    def test_plugins_that_serve_the_live_editor_are_disabled(self):
        self.assertEqual(set(editor_job.DISABLED_PLUGINS.split(",")), {"UELLMToolkit", "UEAgent"})
        command, _ = self.command()
        flat = command if isinstance(command, str) else " ".join(command)
        self.assertRegex(flat, re.escape(f"-DisablePlugins={editor_job.DISABLED_PLUGINS}"))

    def test_relative_script_paths_are_made_absolute(self):
        # Regression for a defect found in review and fixed: editor_job.py:38-39 (build_command) / :52 (run_job): the script path is passed as given, so a
        # relative script resolves against Unreal's own working directory (Engine/Binaries), not the
        # caller's. Suggested fix: resolve the script (strict=True) in run_job before building the command.
        log = self.receipts / "x.unreal.log"
        command = editor_job.build_command(self.editor, self.project, "Scripts/Unreal/treatment_author.py", log,
                                           full_editor=True, no_cef=True)
        flat = command if isinstance(command, str) else " ".join(command)
        value = re.search(r'-ExecutePythonScript="?([^"]+)"?$', flat).group(1)
        self.assertTrue(Path(value).is_absolute(), value)


if __name__ == "__main__":
    unittest.main()
