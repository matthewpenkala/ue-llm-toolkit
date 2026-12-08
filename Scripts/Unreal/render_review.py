"""Render a bounded PNG review with an isolated UE Movie Render Queue.

Launch this script via UnrealEditor-Cmd's -ExecutePythonScript switch with
UE_TOOLKIT_RENDER_REQUEST set to the path of a trusted JSON request.
"""

import json
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path

REQUEST_ENV = "UE_TOOLKIT_RENDER_REQUEST"
ASSET_PATH = re.compile(r"^/(?:[\w-]+/)+[\w-]+\.[\w-]+$")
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
        return cls(**data)


def verify_frames(paths, frames_dir: Path, expected_count: int):
    """Verify unique, complete-looking beauty PNGs from this run's native result."""
    entries = {}
    for filename in paths:
        path = Path(filename).resolve(strict=True)
        if not path.is_relative_to(frames_dir) or path.suffix.lower() != ".png":
            raise ValueError(f"MRQ reported a file outside the requested PNG output: {filename}")
        relative_path = path.relative_to(frames_dir).as_posix()
        if relative_path in entries:
            raise ValueError(f"MRQ reported the same frame path twice: {filename}")
        with path.open("rb") as frame:
            header = frame.read(24)
            if len(header) != 24 or header[:16] != PNG_SIGNATURE + b"\x00\x00\x00\x0dIHDR":
                raise ValueError(f"Invalid PNG header: {filename}")
            width, height = struct.unpack(">II", header[16:24])
            frame.seek(-len(PNG_END), os.SEEK_END)
            if not width or not height or frame.read() != PNG_END:
                raise ValueError(f"Incomplete PNG: {filename}")
        entries[relative_path] = {"path": f"frames/{relative_path}", "width": width, "height": height}
    if len(entries) != expected_count:
        raise ValueError(f"Expected {expected_count} beauty frames, verified {len(entries)}")
    return [entries[name] for name in sorted(entries)]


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

        self.load_saved(request.map, ue.World)
        self.load_saved(request.sequence, ue.LevelSequence)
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
            if isinstance(setting, ue.MoviePipelineOutputBase) and setting != png:
                setting.set_is_enabled(False)
        png.set_is_enabled(True)

        output = config.find_or_add_setting_by_class(ue.MoviePipelineOutputSetting)
        output.output_directory = ue.DirectoryPath(str(self.frames_dir))
        output.file_name_format = "{shot_name}/{frame_number}"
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
            expected_count = self.request.end_frame_exclusive - self.request.start_frame
            frames = verify_frames(self.frame_paths, self.frames_dir, expected_count)
        except Exception as error:
            self.finish(error=str(error))
        else:
            self.finish(frames=frames)

    def finish(self, *, frames=None, error=None):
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
