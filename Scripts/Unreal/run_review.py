"""Run a UE editor review render with a deadline and verify its manifest."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from render_review import REQUEST_ENV, ReviewRequest, frame_blobs, verify_frames


def run(editor: Path, request_file: Path, timeout: int, *, local_ddc: bool, no_cef: bool = False):
    editor = editor.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ue-review-request-") as staging:
        snapshot = Path(staging) / "request.json"
        snapshot.write_bytes(request_file.read_bytes())
        return run_snapshot(editor, snapshot, timeout, local_ddc=local_ddc, no_cef=no_cef)


def run_snapshot(editor: Path, request_file: Path, timeout: int, *, local_ddc: bool, no_cef: bool = False):
    request = ReviewRequest.read(request_file)
    if request.run_dir.exists():
        raise FileExistsError(f"Choose a fresh run_dir: {request.run_dir}")
    log = request.run_dir.parent / f"review-{uuid4().hex}.unreal.log"
    script = Path(__file__).with_name("render_review.py").resolve(strict=True)

    args = [
        str(editor),
        str(request.project_file),
        "-unattended",
        "-nop4",
        "-nosplash",
        "-nosound",
        "-NoLiveCoding",
        "-RenderOffscreen",
        "-DisablePlugins=UELLMToolkit,UEAgent",
    ]
    if local_ddc:
        args.append("-ddc=NoShared")
    if no_cef:
        args.append("-nocef")
    if os.name == "nt":
        # Unreal's startup Python parser expects quotes around the value, after '='.
        command = f'{subprocess.list2cmdline(args)} -abslog="{log}" -ExecutePythonScript="{script.as_posix()}"'
    else:
        command = [*args, f"-abslog={log}", f"-ExecutePythonScript={script.as_posix()}"]
    print(f"Unreal log: {log}", file=sys.stderr, flush=True)
    process = subprocess.Popen(
        command,
        executable=str(editor),
        env={**os.environ, REQUEST_ENV: str(request_file)},
        stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        exit_code = process.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        # This launcher owns only the process it started.
        process.kill()
        process.wait()
        raise

    manifest = request.run_dir / "review.json"
    if not manifest.is_file():
        raise RuntimeError(f"Unreal exited {exit_code} without a review manifest. See {log}")
    result = json.loads(manifest.read_text(encoding="utf-8"))
    if (
        not isinstance(result, dict)
        or result.get("schema_version") != 1
        or result.get("editor_pid") != process.pid
        or not isinstance(result.get("project_file"), str)
        or not request.project_file.samefile(result["project_file"])
        or any(
            result.get(key) != getattr(request, key)
            for key in ("map", "sequence", "preset", "start_frame", "end_frame_exclusive")
        )
    ):
        raise RuntimeError(f"Review manifest does not match this editor process and request: {manifest}")
    if exit_code != 0 and result.get("status") == "succeeded":
        raise RuntimeError(f"Unreal exited {exit_code} after writing a success manifest. See {manifest} and {log}")
    if exit_code != 0 or result.get("status") != "succeeded":
        detail = result.get("error", "Missing successful render status")
        raise RuntimeError(f"Review failed (Unreal exit {exit_code}): {detail}. See {manifest}")

    frames = result.get("frames")
    if not isinstance(frames, list) or any(
        not isinstance(frame, dict) or not isinstance(frame.get("path"), str) for frame in frames
    ):
        raise RuntimeError(f"Review manifest has an invalid frame inventory: {manifest}")
    frames_dir = (request.run_dir / "frames").resolve(strict=True)
    paths = [request.run_dir / frame["path"] for frame in frames]
    if verify_frames(paths, frames_dir, request.start_frame, request.end_frame_exclusive) != frames:
        raise RuntimeError(f"Review frames do not match the manifest: {manifest}")
    if result.get("launcher_completion") != "pending":
        raise RuntimeError(f"Expected a new pending renderer receipt: {manifest}")
    if result.get("frame_blobs") != frame_blobs(request.run_dir, frames):
        raise RuntimeError(f"Review frame bytes do not match the renderer receipt: {manifest}")
    result["launcher_completion"] = "verified"
    stream = tempfile.NamedTemporaryFile(
        mode="w", dir=manifest.parent, encoding="utf-8", delete=False,
    )
    completed = Path(stream.name)
    try:
        with stream:
            json.dump(result, stream, indent=2)
            stream.write("\n")
        completed.replace(manifest)
    finally:
        completed.unlink(missing_ok=True)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--editor", type=Path, required=True, help="UnrealEditor-Cmd executable")
    parser.add_argument("--request", type=Path, required=True, help="Path to a render request JSON")
    parser.add_argument("--timeout", type=int, default=600, help="Editor deadline in seconds")
    parser.add_argument("--local-ddc", action="store_true", help="Use Unreal's NoShared DDC mode")
    parser.add_argument("--no-cef", action="store_true", help="Disable the embedded browser for this review only")
    options = parser.parse_args()
    if options.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        print(run(options.editor, options.request, options.timeout, local_ddc=options.local_ddc, no_cef=options.no_cef))
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
