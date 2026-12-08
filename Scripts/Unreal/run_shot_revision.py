"""Run a bounded shot inspection or revision in a dedicated Unreal commandlet."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from shot_revision import (REVISION_READBACK, digest, file_digest, package_file,
                           plan_revision, read_request, revision_evidence)


def start_commandlet(editor, project, script, log, environment):
    args = [
        str(editor), str(project), "-run=pythonscript", "-unattended", "-nop4",
        "-nosplash", "-nosound", "-nullrhi", "-NoLiveCoding", "-ddc=NoShared",
        "-DisablePlugins=UELLMToolkit,UEAgent",
    ]
    if os.name == "nt":
        # The commandlet parses its own -Script value after the equals sign.
        command = f'{subprocess.list2cmdline(args)} -abslog="{log}" -Script="{script.as_posix()}"'
    else:
        command = [*args, f"-abslog={log}", f"-Script={script.as_posix()}"]
    return subprocess.Popen(
        command,
        executable=str(editor),
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def run(editor: Path, request_file: Path, receipt: Path, timeout: int):
    if timeout <= 0:
        raise ValueError("The commandlet deadline must be positive")
    if not receipt.is_absolute() or not receipt.parent.is_dir() or receipt.suffix != ".json":
        raise ValueError("The receipt must be an absolute .json path in an existing directory")
    if receipt.exists() or receipt.is_symlink():
        raise FileExistsError(f"Choose a fresh receipt path: {receipt}")
    receipt = receipt.parent.resolve(strict=True) / receipt.name
    editor = editor.resolve(strict=True)
    if editor.name.lower() not in {"unrealeditor-cmd.exe", "unrealeditor-cmd", "unrealeditor"}:
        raise ValueError("Select the matching Unreal Editor commandlet executable")
    with tempfile.TemporaryDirectory(prefix="ue-shot-request-") as directory:
        snapshot = Path(directory) / "request.json"
        snapshot.write_bytes(request_file.read_bytes())
        return run_snapshot(editor, snapshot, receipt, timeout)


def run_snapshot(editor, snapshot, receipt, timeout):
    request = read_request(snapshot)
    project = Path(request["project_file"]).resolve(strict=True)
    expected_digest = digest(request)
    log = receipt.parent / f"shot-{uuid4().hex}.unreal.log"
    script = Path(__file__).with_name("shot_revision.py").resolve(strict=True)
    print(f"Unreal log: {log}", file=sys.stderr, flush=True)
    process = start_commandlet(editor, project, script, log, {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "UE_TOOLKIT_SHOT_REQUEST": str(snapshot),
        "UE_TOOLKIT_SHOT_RECEIPT": str(receipt),
    })
    try:
        exit_code = process.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        process.kill()
        process.wait()
        raise
    if not receipt.is_file():
        raise RuntimeError(f"Unreal exited {exit_code} without a shot receipt. See {log}")
    result = json.loads(receipt.read_text(encoding="utf-8"))
    if (
        not isinstance(result, dict)
        or result.get("editor_pid") != process.pid
        or result.get("request_sha256") != expected_digest
        or result.get("operation") != request["operation"]
        or result.get("sequence") != request["sequence"]
    ):
        raise RuntimeError(f"The shot receipt does not match this run: {receipt}")
    if exit_code != 0 or result.get("status") != "succeeded":
        detail = result.get("error", "Missing successful shot status")
        raise RuntimeError(f"Unreal exited {exit_code}: {detail}. See {receipt} and {log}")
    if result.get("launcher_completion") != "pending":
        raise RuntimeError(f"The shot receipt does not have pending launcher completion: {receipt}")
    actual_project = result.get("project_file")
    if not isinstance(actual_project, str) or not Path(actual_project).is_absolute() or not project.samefile(actual_project):
        raise RuntimeError(f"The shot receipt does not identify the requested project: {receipt}")
    try:
        verify_snapshot(project, request, result)
    except (KeyError, IndexError, TypeError, ValueError, OSError) as error:
        raise RuntimeError(f"The shot receipt is incomplete or its saved package changed: {receipt}. {error}") from error
    result["launcher_completion"] = "verified"
    publish_verified_receipt(receipt, result)
    return receipt


def publish_verified_receipt(receipt, result):
    """Atomically replace the pending receipt after all launcher checks pass."""
    stream = tempfile.NamedTemporaryFile(mode="w", dir=receipt.parent, encoding="utf-8", delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        os.replace(pending, receipt)
    finally:
        pending.unlink(missing_ok=True)


def verify_snapshot(project, request, result):
    content = (project.parent / "Content").resolve(strict=True)
    snapshot = result["snapshot"]
    source_digest = file_digest(package_file(content, request["sequence"]))
    identity = {
        "project_file": result["project_file"], "sequence": result["sequence"],
        "source_file_sha256": source_digest, "snapshot": snapshot,
    }
    if (
        source_digest != result["source_file_sha256"]
        or not isinstance(snapshot, dict)
        or snapshot.get("schema_version") not in (1, 2)
        or not isinstance(result.get("engine_version"), str)
        or not result["engine_version"]
        or digest(identity) != result["snapshot_sha256"]
    ):
        raise ValueError("The source snapshot does not match the saved package")
    if request["operation"] == "inspect":
        return
    if (
        result["readback"] != REVISION_READBACK[request["operation"]]
        or result["output_sequence"] != request["output_sequence"]
        or result["snapshot_sha256"] != request["expected_snapshot_sha256"]
    ):
        raise ValueError("The revision does not match the requested edit or readback")
    output_file = package_file(content, request["output_sequence"])
    if package_file(content, request["sequence"]).samefile(output_file):
        raise ValueError("The candidate and source must be separate saved packages")
    output_digest = file_digest(output_file)
    planned = plan_revision(snapshot, request)
    evidence = revision_evidence(snapshot, planned, request)
    if (
        result["output_file_sha256"] != output_digest
        or result["after_snapshot"] != planned
        or any(result[name] != value for name, value in evidence.items())
        or ("changed" in result and "changes" in result)
    ):
        raise ValueError("The saved candidate or reported changes differ from the planned edit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--editor", type=Path, required=True, help="Matching UnrealEditor-Cmd executable")
    parser.add_argument("--request", type=Path, required=True, help="Shot inspection or revision JSON")
    parser.add_argument("--receipt", type=Path, required=True, help="Absolute path for a new JSON receipt")
    parser.add_argument("--timeout", type=int, default=120, help="Editor deadline in seconds")
    args = parser.parse_args()
    try:
        print(run(args.editor, args.request, args.receipt, args.timeout))
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
