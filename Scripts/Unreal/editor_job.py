"""Launch a toolkit script in a dedicated, isolated Unreal Editor process and verify its receipt.

Two process shapes are supported:
  full editor  UnrealEditor-Cmd <project> -ExecutePythonScript=<script> -RenderOffscreen (real RHI)
               for work that loads a map or builds actors (stage build, take authoring)
  commandlet   UnrealEditor-Cmd <project> -run=pythonscript -nullrhi -Script=<script>
               for pure asset work

The request is snapshotted to a private temporary file and passed by environment variable.
The script writes a JSON receipt with status, editor_pid and launcher_completion "pending".
The launcher accepts it only if the process exited cleanly, the PID matches the process it
started and the receipt reports success; it then marks launcher_completion "verified".
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

DISABLED_PLUGINS = "UELLMToolkit,UEAgent"


def build_command(editor, project, script, log, *, full_editor, no_cef):
    script = Path(script).resolve()  # Unreal runs from Engine/Binaries; relative paths would resolve there
    args = [str(editor), str(project)]
    if not full_editor:
        args.append("-run=pythonscript")
    args += ["-unattended", "-nop4", "-nosplash", "-nosound", "-NoLiveCoding", "-ddc=NoShared",
             f"-DisablePlugins={DISABLED_PLUGINS}"]
    args.append("-RenderOffscreen" if full_editor else "-nullrhi")
    if no_cef:
        args.append("-nocef")
    flag = "-ExecutePythonScript" if full_editor else "-Script"
    if os.name == "nt":
        # Unreal parses a quoted value after '='; backslashes in it are escape-decoded, so use '/'.
        return f'{subprocess.list2cmdline(args)} -abslog="{log}" {flag}="{Path(script).as_posix()}"'
    return [*args, f"-abslog={log}", f"{flag}={Path(script).as_posix()}"]


def run_job(editor, project, script, env_name, request, receipt, *, timeout=900, full_editor=True,
            no_cef=True, log_dir=None):
    """Run one job; return the verified receipt dict. Raises on any mismatch."""
    editor = Path(editor).resolve(strict=True)
    project = Path(project).resolve(strict=True)
    script = Path(script).resolve(strict=True)
    # Unreal changes its working directory, so every path it receives must be absolute.
    receipt = Path(receipt).resolve()
    if receipt.exists():
        raise FileExistsError(f"Choose a fresh receipt path: {receipt}")
    if not receipt.parent.is_dir():
        raise FileNotFoundError(f"Receipt directory does not exist: {receipt.parent}")
    log = Path(log_dir or receipt.parent).resolve() / f"{script.stem}-{uuid4().hex[:12]}.unreal.log"
    with tempfile.TemporaryDirectory(prefix="ue-toolkit-job-") as staging:
        snapshot = Path(staging) / "request.json"
        snapshot.write_text(json.dumps({**request, "receipt": str(receipt)}, indent=2), encoding="utf-8")
        command = build_command(editor, project, script, log, full_editor=full_editor, no_cef=no_cef)
        print(f"Unreal log: {log}", file=sys.stderr, flush=True)
        process = subprocess.Popen(
            command, executable=str(editor), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT, env={**os.environ, env_name: str(snapshot), "PYTHONDONTWRITEBYTECODE": "1"},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            exit_code = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            process.kill()
            process.wait()
            raise
    if not receipt.is_file():
        raise RuntimeError(f"Unreal exited {exit_code} without a receipt. See {log}")
    result = json.loads(receipt.read_text(encoding="utf-8"))
    if result.get("editor_pid") != process.pid:
        raise RuntimeError(f"The receipt does not belong to this process: {receipt}")
    if result.get("status") != "succeeded":
        raise RuntimeError(f"Unreal job failed (exit {exit_code}): {result.get('error')}. See {receipt} and {log}")
    if exit_code != 0:
        raise RuntimeError(f"Unreal exited {exit_code} after reporting success. See {receipt} and {log}")
    if result.get("launcher_completion") != "pending":
        raise RuntimeError(f"Expected a pending receipt from a fresh job: {receipt}")
    result["launcher_completion"] = "verified"
    result["unreal_log"] = str(log)
    stream = tempfile.NamedTemporaryFile("w", dir=receipt.parent, delete=False, encoding="utf-8")
    try:
        with stream:
            json.dump(result, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(stream.name, receipt)
    finally:
        Path(stream.name).unlink(missing_ok=True)
    return result
