"""Check the host tools for offline Unreal shot review and editorial handoff."""

import argparse
import json
import re
import stat
import subprocess
import sys
from pathlib import Path


COMPANION_TOOLS = {
    "analysis-python": "executable",
    "opentimelineio": "file",
    "librosa": "file",
    "soundfile": "file",
    "inference-python": "executable",
    "rapidocr": "file",
}
MAX_MANIFEST_BYTES = 1024 * 1024
PROBE_TIMEOUT = 10
OTIO_PROBE = """
import importlib.util
import json

if importlib.util.find_spec("opentimelineio") is None:
    print(json.dumps({"status": "missing", "detail": "OpenTimelineIO is absent from this interpreter"}))
else:
    import opentimelineio as otio
    print(json.dumps({"status": "verified", "version": otio.__version__, "path": otio.__file__}))
"""


def run_probe(executable, *args):
    result = subprocess.run(
        [executable, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT,
    )
    if result.returncode:
        diagnostic = (result.stderr.strip() or result.stdout.strip()).splitlines()
        detail = diagnostic[-1][:500] if diagnostic else "no diagnostic"
        raise RuntimeError(f"{Path(executable).name} exited {result.returncode}: {detail}")
    return result.stdout


def check_media(ffmpeg, ffprobe):
    from review_clip import media_tools

    report = {}
    try:
        encoder, probe = media_tools(ffmpeg, ffprobe)
    except FileNotFoundError as exc:
        return {"status": "missing", "detail": str(exc)}
    try:
        for name, path in (("ffmpeg", encoder), ("ffprobe", probe)):
            report[name] = {"path": str(path)}
        for name, path in (("ffmpeg", encoder), ("ffprobe", probe)):
            banner = run_probe(path, "-version").splitlines()
            if not banner or not banner[0].startswith(f"{name} version "):
                raise ValueError(f"Unexpected version output from {path}")
            report[name]["version"] = banner[0]
        listing = run_probe(encoder, "-hide_banner", "-encoders")
        encoders = set(re.findall(r"^[ \t]+[VA][A-Z.]{5}[ \t]+(\S+)", listing, re.MULTILINE))
        required = {"libx264", "aac"}
        report["encoders"] = sorted(required & encoders)
        if missing := sorted(required - encoders):
            raise ValueError(f"FFmpeg is missing review encoders: {', '.join(missing)}")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return {**report, "status": "error", "detail": str(exc)}
    return {**report, "status": "verified"}


def companion_paths(manifest):
    if not stat.S_ISREG(manifest.stat().st_mode):
        raise ValueError("Toolchain manifest must be a regular file")
    with manifest.open("rb") as source:
        content = source.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("Toolchain manifest exceeds 1 MiB")
    data = json.loads(content.decode("utf-8-sig"))
    if (not isinstance(data, dict) or type(data.get("toolchain_version")) is not int
            or data["toolchain_version"] != 1):
        raise ValueError("Expected an eMotionGraph toolchain_version 1 manifest")
    root_text, entries = data.get("root"), data.get("tools")
    if (not isinstance(root_text, str) or not root_text.isprintable()
            or not Path(root_text).is_absolute() or not isinstance(entries, list)):
        raise ValueError("Toolchain manifest requires an absolute root and a tools list")
    root = Path(root_text)
    declared = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise ValueError("Toolchain entries require a string id")
        name = entry["id"]
        if name not in COMPANION_TOOLS:
            continue
        path_text, version = entry.get("path"), entry.get("version")
        if (name in declared or entry.get("kind") != COMPANION_TOOLS[name]
                or not isinstance(path_text, str) or not path_text or not path_text.isprintable()
                or (version is not None and (not isinstance(version, str) or not version.isprintable()))):
            raise ValueError(f"Invalid or repeated toolchain entry: {name}")
        path = Path(path_text)
        if not path.is_absolute():
            if path.anchor or ".." in path.parts:
                raise ValueError(f"Expected an absolute path or a path under the toolchain root: {name}")
            path = root / path
        declared[name] = path, version
    observations = {}
    for name in COMPANION_TOOLS:
        if name not in declared:
            observations[name] = {"status": "skipped", "detail": "No entry in the selected manifest"}
            continue
        path, version = declared[name]
        item = {"path": str(path), "declared_version": version}
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                raise ValueError("Expected a regular file")
        except FileNotFoundError:
            item.update(status="missing", detail="Declared file is absent")
        except (OSError, ValueError) as exc:
            item.update(status="error", detail=str(exc))
        else:
            item["status"] = "located"
        observations[name] = item
    return observations


def check_companions(manifest):
    if manifest is None:
        return {"status": "skipped", "detail": "Select a companion manifest with --toolchain-manifest"}
    report = {"path": str(manifest.absolute())}
    try:
        return {**report, "status": "read", "tools": companion_paths(manifest)}
    except (OSError, ValueError, RecursionError) as exc:
        return {**report, "status": "error", "detail": str(exc)}


def check_otio(required):
    if not required:
        return {"status": "skipped", "detail": "Use --require-otio to verify the optional SDK import"}
    try:
        report = json.loads(run_probe(sys.executable, "-I", "-B", "-c", OTIO_PROBE))
        if not isinstance(report, dict) or report.get("status") not in ("verified", "missing"):
            raise ValueError("Unexpected OpenTimelineIO probe output")
        return report
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "detail": str(exc)}


def print_text(report):
    def show(name, entry):
        fields = [entry["status"], *(entry[key] for key in ("version", "declared_version", "path", "detail")
                                     if entry.get(key))]
        print(f"{name:<19} {' | '.join(fields)}")

    print(f"Host Python         {report['python']['version']} | {report['python']['path']}")
    media = report["media"]
    show("Review media", media)
    for name in ("ffmpeg", "ffprobe"):
        if name in media:
            show(name, {"status": "resolved", **media[name]})
    if media.get("encoders"):
        print(f"Review encoders     {', '.join(media['encoders'])}")
    show("OpenTimelineIO SDK", report["otio"])
    companions = report["companions"]
    show("Companion manifest", companions)
    for name, entry in companions.get("tools", {}).items():
        show(name, entry)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", help="FFmpeg executable (default: ffprobe's sibling, then PATH)")
    parser.add_argument("--ffprobe", default="ffprobe", help="FFprobe executable (default: PATH)")
    parser.add_argument("--toolchain-manifest", type=Path, help="Optional eMotionGraph toolchain.json to locate tools")
    parser.add_argument("--require-otio", action="store_true", help="Require the SDK in the current interpreter")
    parser.add_argument("--json", action="store_true", help="Emit the report as JSON on stdout")
    args = parser.parse_args(argv)
    report = {
        "schema_version": 1,
        "python": {"version": sys.version.split()[0], "path": sys.executable},
        "media": check_media(args.ffmpeg, args.ffprobe),
        "otio": check_otio(args.require_otio),
        "companions": check_companions(args.toolchain_manifest),
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_text(report)
    return int(report["media"]["status"] != "verified"
               or (args.require_otio and report["otio"]["status"] != "verified")
               or report["companions"]["status"] == "error")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
