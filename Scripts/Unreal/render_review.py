"""Render a bounded PNG review with an isolated UE Movie Render Queue.

Launch this script via UnrealEditor-Cmd's -ExecutePythonScript switch with
UE_TOOLKIT_RENDER_REQUEST set to the path of a trusted JSON request.
"""

import hashlib
import json
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path

REQUEST_ENV = "UE_TOOLKIT_RENDER_REQUEST"
ASSET_PATH = re.compile(r"^/(?:[\w-]+/)+[\w-]+\.[\w-]+$")
FRAME_NAME = re.compile(r"review_(?:FinalImage\.)?(-?[0-9]+)_([0-9]+)\.png")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"


@dataclass(frozen=True)
class ReviewRequest:
    project_file: Path
    map: str
    sequence: str
    preset: str
    start_frame: int
    end_frame_exclusive: int
    run_dir: Path

    @classmethod
    def read(cls, path: Path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        fields = cls.__dataclass_fields__.keys()
        if not isinstance(data, dict) or data.keys() != fields:
            raise ValueError("Expected exactly these request fields: " + ", ".join(fields))
        for name in ("map", "sequence", "preset"):
            if not isinstance(data[name], str) or not ASSET_PATH.fullmatch(data[name]):
                raise ValueError(f"{name} must be a long Unreal object path, such as /Game/Name.Name")
        for name in ("start_frame", "end_frame_exclusive"):
            value = data[name]
            if type(value) is not int or not -(2**31) <= value < 2**31:
                raise ValueError(f"{name} must be a signed 32-bit integer")
        if data["start_frame"] >= data["end_frame_exclusive"]:
            raise ValueError("end_frame_exclusive must be greater than start_frame")

        for name in ("project_file", "run_dir"):
            if not isinstance(data[name], str) or not Path(data[name]).is_absolute():
                raise ValueError(f"{name} must be an absolute path")
            data[name] = Path(data[name])
        project_file = data["project_file"]
        if project_file.suffix.lower() != ".uproject" or not project_file.is_file():
            raise ValueError("project_file must identify an existing .uproject")
        if not data["run_dir"].parent.is_dir():
            raise ValueError("run_dir's parent directory must already exist")
        if any(brace in str(data["run_dir"].resolve()) for brace in "{}"):
            raise ValueError("run_dir must not contain braces that MRQ interprets as filename tokens")
        return cls(**data)


def verify_frames(paths, frames_dir: Path, start_frame: int, end_frame_exclusive: int):
    """Verify this run's beauty PNGs cover the requested source frames exactly."""
    entries = {}
    for filename in paths:
        path = Path(filename).resolve(strict=True)
        if path.parent != frames_dir or path.suffix.lower() != ".png":
            raise ValueError(f"MRQ reported a file outside the requested PNG output: {filename}")
        match = FRAME_NAME.fullmatch(path.name)
        if not match:
            raise ValueError(f"Unexpected beauty frame filename: {filename}")
        frame_number, ordinal = (int(part) for part in match.groups())
        if not start_frame <= frame_number < end_frame_exclusive or ordinal != frame_number - start_frame:
            raise ValueError(f"MRQ output does not match the requested source frame range: {filename}")
        if frame_number in entries:
            raise ValueError(f"MRQ reported source frame {frame_number} twice: {filename}")
        with path.open("rb") as frame:
            header = frame.read(24)
            if len(header) != 24 or header[:16] != PNG_SIGNATURE + b"\x00\x00\x00\x0dIHDR":
                raise ValueError(f"Invalid PNG header: {filename}")
            width, height = struct.unpack(">II", header[16:24])
            frame.seek(-len(PNG_END), os.SEEK_END)
            if not width or not height or frame.read() != PNG_END:
                raise ValueError(f"Incomplete PNG: {filename}")
        entries[frame_number] = {"path": f"frames/{path.name}", "width": width, "height": height}
    expected_count = end_frame_exclusive - start_frame
    if len(entries) != expected_count:
        raise ValueError(f"Expected {expected_count} beauty frames, verified {len(entries)}")
    return [entries[frame] for frame in sorted(entries)]


def review_source_identity(request: ReviewRequest, content_dir: Path):
    """Fingerprint the descriptor and three primary packages this job names."""
    project_file = request.project_file.resolve(strict=True)
    content_dir = content_dir.resolve()
    packages = {}
    for name, suffix in (("map", ".umap"), ("sequence", ".uasset"), ("preset", ".uasset")):
        object_path = getattr(request, name)
        package_path = None
        if object_path.startswith("/Game/"):
            relative = object_path[len("/Game/"):].rsplit(".", 1)[0] + suffix
            candidate = (content_dir / relative).resolve()
            if candidate.is_relative_to(content_dir) and candidate.is_file():
                package_path = candidate
        packages[name] = {
            "object_path": object_path,
            "content_relative_file": (
                package_path.relative_to(content_dir).as_posix() if package_path else None
            ),
            "sha256": file_sha256(package_path) if package_path else None,
        }
    return {
        "scope": "descriptor_and_accessible_primary_packages",
        "project_sha256": file_sha256(project_file),
        "packages": packages,
    }


def file_sha256(path: Path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def file_identity(path: Path):
    """Identify the file bytes using one open handle."""
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        sha256 = hashlib.file_digest(source, "sha256").hexdigest()
        after = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f"File changed while reading its identity: {path}")
    return {"sha256": sha256, "size_bytes": after.st_size}


def frame_blobs(run_dir: Path, inventory):
    return [file_identity(run_dir / entry["path"]) for entry in inventory]


def sequence_display_rate(unreal, sequence):
    extensions = getattr(unreal, "MovieSceneSequenceExtensions", None)
    if extensions is None:
        return None
    rate = extensions.get_display_rate(sequence)
    if rate.numerator <= 0 or rate.denominator <= 0:
        raise ValueError("The saved sequence has an invalid display rate")
    return {"numerator": rate.numerator, "denominator": rate.denominator}


class ReviewRender:
    def __init__(self, unreal, request, project_file):
        self.unreal = unreal
        self.request = request
        self.project_file = project_file
        self.frames_dir = request.run_dir.resolve() / "frames"
        self.queue = None
        self.executor = None
        self.frame_paths = None
        self.job_failure = None
        self.finished = False
        self.display_rate = None
        self.content_dir = project_file.parent / "Content"
        self.source_identity = None

    def load_saved(self, path, expected_type):
        asset = self.unreal.load_asset(path)
        if not isinstance(asset, expected_type) or asset.get_path_name() != path:
            raise ValueError(f"{path} must be the canonical path to a saved {expected_type.__name__}")
        return asset

    def start(self):
        ue, request = self.unreal, self.request
        subsystem = ue.get_editor_subsystem(ue.MoviePipelineQueueSubsystem)
        if subsystem.get_active_executor() is not None or subsystem.is_rendering():
            raise RuntimeError("Movie Render Queue already has an active executor")

        self.source_identity = review_source_identity(request, self.content_dir)
        self.load_saved(request.map, ue.World)
        sequence = self.load_saved(request.sequence, ue.LevelSequence)
        self.display_rate = sequence_display_rate(ue, sequence)
        preset = self.load_saved(request.preset, ue.MoviePipelinePrimaryConfig)

        self.queue = ue.MoviePipelineQueue()
        job = self.queue.allocate_new_job(ue.MoviePipelineExecutorJob)
        job.job_name = "UE LLM Toolkit Review"
        job.map = ue.SoftObjectPath(request.map)
        job.sequence = ue.SoftObjectPath(request.sequence)
        # A linked preset would be reloaded at render startup, replacing these overrides.
        job.set_configuration(preset)
        config = job.get_configuration()

        png = config.find_or_add_setting_by_class(ue.MoviePipelineImageSequenceOutput_PNG, True)
        for setting in config.get_all_settings():
            if setting != png and isinstance(
                setting, (ue.MoviePipelineOutputBase, ue.MoviePipelineCommandLineEncoder)
            ):
                setting.set_is_enabled(False)
        png.set_is_enabled(True)

        output = config.find_or_add_setting_by_class(ue.MoviePipelineOutputSetting)
        output.output_directory = ue.DirectoryPath(str(self.frames_dir))
        # Including both tokens keeps MRQ from silently substituting job-relative
        # numbers for source numbers when the sequence uses time dilation.
        output.file_name_format = "review_{frame_number}_{frame_number_rel}"
        output.frame_number_offset = 0
        output.override_existing_output = False
        output.use_custom_frame_rate = False
        output.use_custom_playback_range = True
        output.custom_start_frame = request.start_frame
        output.custom_end_frame = request.end_frame_exclusive
        output.output_frame_step = 1
        output.handle_frame_count = 0

        self.executor = ue.MoviePipelinePIEExecutor()
        self.executor.set_is_rendering_offscreen(True)
        self.executor.on_individual_job_work_finished_delegate.add_callable(self.on_job_finished)
        self.executor.on_executor_finished_delegate.add_callable(self.on_executor_finished)
        ue.EditorPythonScripting.set_keep_python_script_alive(True)
        subsystem.render_queue_instance_with_executor_instance(self.queue, self.executor)

    def on_job_finished(self, result):
        try:
            if not result.success:
                raise RuntimeError("MRQ reported an unsuccessful render job")
            self.frame_paths = [
                filename
                for shot in result.shot_data
                for render_pass, output in shot.render_pass_data.items()
                if str(render_pass.name) == "FinalImage"
                for filename in output.file_paths
            ]
        except Exception as error:
            self.job_failure = str(error)
            self.unreal.log_error(f"UE Toolkit review job: {error}")

    def on_executor_finished(self, _executor, success):
        try:
            if self.job_failure:
                raise RuntimeError(self.job_failure)
            if not success or self.frame_paths is None:
                raise RuntimeError("MRQ did not deliver a successful job result")
            frames = verify_frames(
                self.frame_paths, self.frames_dir,
                self.request.start_frame, self.request.end_frame_exclusive,
            )
            blobs = frame_blobs(self.request.run_dir, frames)
            if review_source_identity(self.request, self.content_dir) != self.source_identity:
                raise RuntimeError("A tracked review source changed during rendering")
        except Exception as error:
            self.finish(error=str(error))
        else:
            self.finish(frames=frames, blobs=blobs)

    def finish(self, *, frames=None, blobs=None, error=None):
        if self.finished:
            return
        self.finished = True
        request = self.request
        summary = {
            "schema_version": 1,
            "status": "failed" if error is not None else "succeeded",
            "engine_version": self.unreal.SystemLibrary.get_engine_version(),
            "editor_pid": os.getpid(),
            "project_file": str(self.project_file),
            "map": request.map,
            "sequence": request.sequence,
            "preset": request.preset,
            "start_frame": request.start_frame,
            "end_frame_exclusive": request.end_frame_exclusive,
            "frames": frames or [],
        }
        if error is not None:
            summary["error"] = error
            self.unreal.log_error(f"UE Toolkit review: {error}")
        else:
            summary["launcher_completion"] = "pending"
            summary["frame_blobs"] = blobs
            summary["source_identity"] = self.source_identity
            if self.display_rate is not None:
                summary["display_rate"] = self.display_rate
        try:
            manifest = request.run_dir / "review.json"
            pending = manifest.with_suffix(".tmp")
            pending.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            pending.replace(manifest)
            self.unreal.log(f"UE Toolkit review manifest: {manifest}")
        finally:
            self.unreal.EditorPythonScripting.set_keep_python_script_alive(False)


_active_render = None


def main():
    import unreal

    global _active_render
    if "executepythonscript=" not in unreal.SystemLibrary.get_command_line().lower():
        raise RuntimeError("Launch a dedicated editor process with -ExecutePythonScript")
    request_path = os.environ.get(REQUEST_ENV)
    if not request_path or not Path(request_path).is_absolute():
        raise ValueError(f"{REQUEST_ENV} must point to an absolute request JSON path")
    request = ReviewRequest.read(Path(request_path))
    live_project = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.get_project_file_path()))
    if not request.project_file.samefile(live_project):
        raise ValueError(f"Wrong editor project: expected {request.project_file}, got {live_project}")
    request.run_dir.mkdir(exist_ok=False)
    _active_render = ReviewRender(unreal, request, live_project.resolve(strict=True))
    try:
        _active_render.start()
    except Exception as error:
        _active_render.finish(error=str(error))
        raise


if __name__ == "__main__":
    main()
