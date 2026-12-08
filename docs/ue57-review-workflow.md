# Review renders on Unreal Engine 5.7

Use the project-bound toolkit bridge for live editor inspection. Use Unreal's Movie Render Queue (MRQ) for repeatable review frames from saved project assets. The render runs in a dedicated editor process with its own queue. The launcher disables the toolkit and UEAgent plugins in that process to avoid competing listeners.

## Choose a map and prepare its shot

1. Connect the toolkit bridge to the exact project and confirm `project_verified: true`. Use `asset_search` and `asset_audit` to inventory map dependencies and discover missing packages. Use `get_level_actors` and `capture_viewport` to compare map composition from the same camera transform. The `level_query` list operation filters out Landscape and foliage infrastructure.
2. For terrain and foliage, use Landscape Mode's heightmap import, the native foliage instances API, or a project PCG graph. Check PCG completion and read back generated content before saving the map. [UE 5.7 heightmap imports](https://dev.epicgames.com/documentation/en-us/unreal-engine/importing-and-exporting-landscape-heightmaps-in-unreal-engine?application_version=5.7) · [Native foliage API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/InstancedFoliageActor?application_version=5.7) · [PCG component API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/PCGComponent?application_version=5.7)
3. Save a Level Sequence whose camera cut covers the review range and resolves on the chosen map. The toolkit can open and scrub it. Use Sequencer or the Sequencer Scripting plugin to author bindings and tracks. Keep framing, lens, exposure, lighting, output resolution, and frame range consistent when comparing candidates. [UE 5.7 Sequencer API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/MovieSceneSequenceExtensions?application_version=5.7)

## Render through a dedicated queue

Enable **Python Editor Script Plugin**, **Editor Scripting Utilities**, and **Movie Render Queue** in the project. Restart the editor after changing plugin settings. Save the map, sequence, and a trusted **Movie Pipeline Primary Config** preset with a single-camera Deferred Rendering beauty pass. The script copies the preset into a transient job, preserving its quality settings and setting PNG output, the requested range, and a fresh destination. Movie Render Graph presets and multiple beauty outputs per frame are outside this workflow. [UE 5.7 editor scripting](https://dev.epicgames.com/documentation/en-us/unreal-engine/scripting-the-unreal-editor-using-python?application_version=5.7) · [MRQ queue API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/MoviePipelineQueueSubsystem?application_version=5.7)

Save a request using absolute filesystem paths and canonical Unreal object paths. `start_frame` is inclusive and `end_frame_exclusive` is exclusive, in the sequence's display rate. This request renders frames 24 through 26. The parent of `run_dir` must already exist. Choose a new run directory on every invocation.

```json
{
  "project_file": "C:/Projects/Example/Example.uproject",
  "map": "/Game/Maps/ReviewMap.ReviewMap",
  "sequence": "/Game/Cinematics/Review.Review",
  "preset": "/Game/Cinematics/Preview.Preview",
  "start_frame": 24,
  "end_frame_exclusive": 27,
  "run_dir": "C:/Projects/Example/Saved/Reviews/CandidateA-01"
}
```

From the toolkit repository (or a project with its `Scripts` folder), run the launcher with Python 3.11 or newer. Supply Unreal Editor's matching executable. The rendered frames require a real rendering device even when running offscreen.

```powershell
python Scripts/Unreal/run_review.py --editor "D:/UE5/UE_5.7/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" --request "C:/Projects/Example/review-request.json" --timeout 600
```

The launcher prints the Unreal log path up front and the `review.json` path on success. Unreal reports its project, engine, editor PID, and completed job outputs. The launcher checks that the manifest belongs to that process and request, then verifies the source frame numbers, output order, paths, and basic PNG structure again. Filenames encode both the source frame and its zero-based position in the review. An omitted or repeated source frame fails verification, including when retiming changes the expected frame coverage. The transient copy clears preset frame-number offsets and disables the command-line encoder. On failure or timeout, inspect the printed log and any manifest or partial frames in the run directory. A timeout stops the dedicated process launched by this command.

The success receipt includes primary source package hashes when the requested project assets resolve to accessible files under the project Content folder. It also records the size and SHA-256 of each ordered PNG. The launcher verifies those bytes and marks the receipt complete only after the editor exits successfully. Enable Sequencer Scripting to record the exact display rate for the [whole-motion review workflow](motion-revision-workflow.md). The optional `--no-cef` flag disables the embedded browser in the dedicated process. Use it for a review whose scene and preset do not depend on browser content.

The Windows UE 5.7.4 verification rendered frames `[1, 3)` from a saved three-frame sample sequence. It produced exactly two 320 × 180 PNGs, both decoded correctly, and preserved the project descriptor, map, sequence, preset, and material files byte for byte. A regression run with a preset offset of +100 and an enabled command-line encoder still produced source frames 1 and 2 and bypassed the encoder. A missing-map request returned a failed manifest with zero frames and a nonzero launcher exit.

## Choose which MCP server to use

- **Toolkit on 5.7.4.** Keep the project-bound bridge for asset inspection, Blueprint diagnostics, and toolkit-specific scene and PIE tools. The standalone rendering command uses the editor's own queue API and does not require the Node bridge. [Toolkit release evidence](https://github.com/matthewpenkala/ue-llm-toolkit/releases/tag/v1.4.0)
- **Epic's native toolsets.** Use the official server on a supported build when the task specifically requires the native registry or Epic tool signatures. The stock 5.7.4 editor lacks the MCP backend and required modules. Epic's Claude skills and proxy still require a functioning native server for live calls. [Epic 5.8 setup](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8#setup) · [Epic Claude integration](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin#optional-proxy-for-editor-recovery)
- **The community Epic backport.** The pinned repository documents adaptations for core 5.7 support and lists unported or partially ported toolsets. Its Epic-derived source and the absence of exact-build runtime evidence make it a poor dependency for this published fork. [Backport status and source provenance](https://github.com/thecodebrozilla/UE_MCP/blob/9d3a7b51da6da4c2fc75a1d6564a65622023ab45/README.md#not-yet-ported-disabled-on-57) · [Epic's source terms](https://www.unrealengine.com/eula/unreal)
- **UEAgent, EngineWire, and ue-mcp.** These integrations offer complementary editor tools. UEAgent v2.13.0 was tested in a disposable Blueprint project on Windows UE 5.7.4, changelist `51494982`. The trial verified loopback authentication, read-only catalog and inventory calls, and a synthetic actor's spawn, move, independent read-back, and deletion. Use a separate MCP server name and verify its live project identity before issuing calls. UEAgent's movie action starts the jobs in the shared editor queue. EngineWire and ue-mcp temporarily change shared job state. The dedicated native review queue avoids those shared-queue changes. [UEAgent release](https://github.com/CarlxsMG/UEAgent/releases/tag/v2.13.0) · [UEAgent render source](https://github.com/CarlxsMG/UEAgent/blob/v2.13.0/Source/UEAgent/Private/Commands/Media/UEAgentMovieRenderCommands.cpp) · [EngineWire render source](https://github.com/ChiR24/Unreal_mcp/blob/v0.6.0/plugins/EngineWire/Source/EngineWire/Private/Domains/Sequence/MovieRender/McpSeqMRQExecution.cpp#L94-L161) · [ue-mcp render source](https://github.com/db-lyon/ue-mcp/blob/v1.4.15/plugin/ue_mcp_bridge/Source/UE_MCP_Bridge/Private/Handlers/Sequencer/MovieRenderQueueHandlers.cpp#L561-L645)

## If standalone BuildPlugin stops at Cineware rules

On the tested UE 5.7.4 installation, stock RunUAT `BuildPlugin` generated a temporary host project and failed before compiling the toolkit. UnrealBuildTool reported that the default `InterchangeImportCineware` plugin referenced a missing module named `CinewareEngine`. The temporary host did not inherit the settings of the project where the toolkit normally runs.

The verified route was to install the toolkit under the actual project's `Plugins/UELLMToolkit` directory and build a dedicated project Editor target with the matching engine. For a C++ project that already defines that target, the Windows invocation looks like this.

```powershell
& "D:/UE5/UE_5.7/Engine/Build/BatchFiles/Build.bat" ExampleEditor Win64 Development '-Project=C:/Projects/Example/Example.uproject' -NoHotReload
```

In the disposable verification project, `InterchangeImportCineware` and `CinewareForUnreal` were disabled in its `.uproject`. This keeps the build workaround project-local. Projects that rely on Cineware need a working installation of that importer.
