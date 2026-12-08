# Inspect, revise, and review a saved Unreal shot

Use this workflow to direct timing on controls an artist has already built. A single note can move one key. A cue sheet can coordinate lighting, reveal, position, or scale across several controls and save each treatment as a new editable Level Sequence. The review files carry the source identity, exact changes, picture coverage, and reference audio to the next editor.

## Prepare one shot

Use a saved Level Sequence and a map with a resolved camera cut. Enable Python Editor Script Plugin, Editor Scripting Utilities, Sequencer Scripting, and Movie Render Queue in the project. Give the commandlet exclusive write access to a trusted project copy. Keep other editors and scripts from writing to the copy during a revision. Close the original project before opening the copy if their plug-ins or content share writable resources. Commandlet startup can run the selected project's enabled plug-in startup scripts.

Keep the approved take, map, preset, source audio, and any external authored files recoverable. Pick a stable low-resolution preset and review the beginning, where warmup can change the result. See the [dedicated renderer and its limits](ue57-review-workflow.md).

The single-edit form targets one existing key on a bound float or double property track with one active, unlocked section and one numeric channel. The cue form also accepts explicitly named `Location.X/Y/Z` and `Scale.X/Y/Z` double channels on a single active, unlocked absolute transform section. A useful target is an independently keyed light intensity or an instance control for a type reveal. Name the intended effect and identify which buildup, accent, and settle cues you want to move.

## Inspect the baseline and target

The dedicated commandlet reads the saved sequence without opening its editor UI. Give it a new receipt path. These commands use PowerShell and an existing `D:/Review` folder.

```powershell
$editor = 'D:/UE5/UE_5.7/Engine/Binaries/Win64/UnrealEditor-Cmd.exe'
python Scripts/Unreal/run_shot_revision.py --editor $editor --request D:/Review/inspect.json --receipt D:/Review/inspection.json
```

Use this request shape for `inspect.json`.

```json
{
  "operation": "inspect",
  "project_file": "D:/Review/ProjectCopy/Spot.uproject",
  "sequence": "/Game/Cinematics/Spot_A.Spot_A"
}
```

Locate the control by its binding GUID and property path. The receipt gives the display rate and sequence tick resolution as rational numbers, the half-open playback and section ranges, camera-cut bindings, inspected audio section offsets, and available channel data. The inventory covers fields of the saved sequence. It cannot resolve the world binding or evaluate the motion by itself.

## Save a distinct revised take

Use the offline composer for a note in display frames. It checks the source package and inspection receipt, resolves one property and key, converts the exact frame displacement to native ticks, and writes the request. This example moves an intensity key from frame 30 to frame 18.

```powershell
python Scripts/Unreal/plan_shot_revision.py --inspection D:/Review/inspection.json --binding-id 2876BF034DBE6621E4C3E5AC7EB893DB --property-path Intensity --at-frame 30 --move-frames -12 --output-sequence /Game/Cinematics/Spot_B.Spot_B --write-request D:/Review/revise.json
python Scripts/Unreal/run_shot_revision.py --editor $editor --request D:/Review/revise.json --receipt D:/Review/revision.json
```

For subframe work, you can author the request directly using native ticks. At 24 display frames per second and 24,000 ticks per second, twelve display frames span 12,000 ticks. For other rates use the exact rational ratio. The composer refuses any display-frame position that falls between ticks. The following digest and selectors are examples. Use the identity and indices from your inspection.

```json
{
  "operation": "revise",
  "project_file": "D:/Review/ProjectCopy/Spot.uproject",
  "sequence": "/Game/Cinematics/Spot_A.Spot_A",
  "output_sequence": "/Game/Cinematics/Spot_B.Spot_B",
  "expected_snapshot_sha256": "2402c823e31bd0e40cf26796aad5ed6f7efbf3a2a4f7f9994e8321737e659ace3",
  "control": {
    "binding_id": "2876BF034DBE6621E4C3E5AC7EB893DB",
    "track_index": 0,
    "section_index": 0,
    "channel_index": 0,
    "key_index": 1,
    "expected_tick": 30000,
    "expected_value": 24.0
  },
  "new_tick": 18000
}
```

The commandlet checks the current saved package and inspected state, reserves the new destination, applies the edit to a duplicate, and reloads the result. Use standalone `/Game/` Level Sequence packages without sidecar files. Unreal recomputes derived linear slopes for affected segments. The revision checks these against the native calculation and includes the differences in its receipt. Unknown tracks, ambiguous timing, final key collisions or crossings, weighted linear keys, and automatic cubic tangents require native authoring.

Use the receipt after the launcher reports clean completion and records `launcher_completion: verified`. The native process can publish a pending receipt before it exits. On failure inspect the receipt and Unreal log together. A timeout ends the process started by the runner and can leave an incomplete destination or a reservation file. The reservation coordinates toolkit writers that target the same path. Inspect the output package and verify the process has exited before deciding how to recover. Start a new attempt at a fresh output or with a newly inspected baseline as appropriate. The original sequence is the recovery source.

### Coordinate several controls around a beat

Name reusable cues in sequence-local display frames. Each `edit` selects an existing key by the exact binding, property, optional channel, and `at_frame` from the inspection. The target frame is the named cue plus the signed `offset_frames`, which defaults to zero. Keep the cue sheet with the review so a later editor can recover the direction behind the native key times.

```json
{
  "cues": {"lift": 18, "release": 34},
  "edits": [
    {"binding_id": "2876BF034DBE6621E4C3E5AC7EB893DB", "property_path": "Intensity", "at_frame": 30, "cue": "lift"},
    {"binding_id": "4C7A15CA4D49DF932F4590DA9A94F36D", "property_path": "Transform", "channel": "Location.Z", "at_frame": 30, "cue": "lift", "offset_frames": 6},
    {"binding_id": "4C7A15CA4D49DF932F4590DA9A94F36D", "property_path": "Transform", "channel": "Location.Z", "at_frame": 44, "cue": "release"}
  ]
}
```

```powershell
python Scripts/Unreal/plan_shot_revision.py --inspection D:/Review/inspection.json --cue-sheet D:/Review/cues.json --output-sequence /Game/Cinematics/Spot_B.Spot_B --write-request D:/Review/revise.json
python Scripts/Unreal/run_shot_revision.py --editor $editor --request D:/Review/revise.json --receipt D:/Review/revision.json
```

A cue sheet supports up to 256 moves in one request. The planner checks each channel's final order as a group. One moved key can occupy a time another selected key vacates. Only the named keys and derived linear slopes may differ in the reloaded inventory. Cue times can be negative within the native range. Specify a separate take path for each interpretation and derive each one from the same inspection. World attachments, constraints, and other evaluation context can affect the rendered motion. Verify the result in the intended map. For rotation, layered transform blending, or a change to the curve values or interpolation, edit the take directly in Sequencer.

### Verify a take edited in Sequencer

Use this route when the artist or another tool owns the edit and the note is still an exact retime on supported channels. Keep the original inspection from before the edit. In a project copy, duplicate the baseline to a separate Level Sequence, preserve its bindings, and save the retime on the duplicate. Close the editing session before the dedicated reader opens the project. The same cue sheet or single-key arguments can generate the verification request before or after editing.

```powershell
python Scripts/Unreal/plan_shot_revision.py --inspection D:/Review/inspection.json --cue-sheet D:/Review/cues.json --verify-existing --output-sequence /Game/Cinematics/Spot_B.Spot_B --write-request D:/Review/check.json
python Scripts/Unreal/run_shot_revision.py --editor $editor --request D:/Review/check.json --receipt D:/Review/native-check.json
```

The `verify_existing` operation checks both saved packages and reads the candidate without editing it. A successful receipt reports `existing_saved_package_inspected`, records the exact request and both package hashes, and works with the review and OTIO commands below. If a key, value, or protected field differs from the plan, the command reports the first mismatched field. Resolve the difference in Sequencer and retry with a fresh receipt. If the change is intentional, use the appropriate review for that broader edit. This check covers the same supported, sequence-local inventory as `revise`, including the inspected camera-cut bindings and audio timing. It leaves the world evaluation, transitive assets, and creative review to the render and viewing steps.

## Review both takes

Check the offline review tools from the repository root before encoding.

```powershell
python -B Scripts/Unreal/review_preflight.py
```

The command prints the Python interpreter and the FFmpeg and FFprobe executables the review scripts would use. It checks that both executables report a version and that FFmpeg lists the `libx264` and `aac` encoders. If you use `--ffmpeg` or `--ffprobe` overrides, pass the same values to the preflight, encoder, and comparison commands. Use `--json` for automation.

For an existing eMotionGraph companion setup, pass its local manifest explicitly. The report lists the declared analysis and inference interpreters and the package locations for OpenTimelineIO, librosa, soundfile, and RapidOCR. A `located` entry records a file and its declared version. The inventory step reads locations without importing packages or running programs from the manifest.

```powershell
$toolchain = 'D:/Tools/eMotionGraph/YOUR-PROFILE/toolchain.json'
python -B Scripts/Unreal/review_preflight.py --toolchain-manifest $toolchain

# Use the analysis-python path printed above when you need the optional SDK.
$analysisPython = 'D:/Tools/eMotionGraph/YOUR-PROFILE/envs/analysis-r2/Scripts/python.exe'
& $analysisPython -B Scripts/Unreal/review_preflight.py --toolchain-manifest $toolchain --require-otio
```

The OTIO exporter uses standard-library Python. `--require-otio` separately checks whether the selected interpreter can import the official SDK. A missing SDK is normal in a host runtime used only to export. The preflight exits nonzero if the media check fails, the explicitly selected manifest cannot be read as an inventory, or a required SDK import fails. Missing optional companion entries are reported individually. The preflight writes its report to stdout and leaves installation and editor startup to their respective workflows.

Run the [same dedicated MRQ workflow](ue57-review-workflow.md) for both published Level Sequence paths, with the same map, preset, and requested range. Use new run directories. A paired handoff requires saved primary packages under `/Game/`, launcher-verified render receipts, and a native sequence display rate in both receipts. New runs also record the size and SHA-256 of each ordered PNG. The launcher checks those bytes again after Unreal exits. Track external BulkData, World Partition actors, caches, source audio, and fonts separately where they affect the shot.

If the embedded editor browser is unrelated to the scene or render, you can disable it in both render jobs using `--no-cef`. A shutdown error leaves the run failed even if a review manifest and PNGs already exist.

Encode each review offline with FFmpeg and FFprobe. Use a build with `libx264`. Pass both exact executable paths if the host has several installations. Use the same PCM WAV and `--audio-origin-frame` for both clips. The audio origin is the sequence display frame at which WAV sample zero falls. The audio must overlap the picture. The encoder trims the overlap or pads the uncovered part with silence. Omit both audio arguments for a silent clip. For standalone encoding of a legacy manifest, supply an independently verified rate such as `--rate 24/1`. A rate explicitly declared on the command line must match a rate present in the receipt.

```powershell
python Scripts/Unreal/review_clip.py --manifest D:/Review/base-render/review.json --output-dir D:/Review/base-clip --audio D:/Review/reference.wav --audio-origin-frame 0
python Scripts/Unreal/review_clip.py --manifest D:/Review/new-render/review.json --output-dir D:/Review/new-clip --audio D:/Review/reference.wav --audio-origin-frame 0
```

The encoder checks each staged PNG against the render geometry and, when recorded, the native render's frame hashes. It then checks decoded picture timing and count, dimensions, and the audio stream when supplied. A historical manifest without native frame hashes supports geometry checks on the staged files. Its clip receipt records that limitation. The result is an H.264 MP4 for review. Use the PNGs or the agreed finishing pipeline for color-critical approval. The WAV is the declared timing reference. Perceptual sync, native mix, color, and artistic acceptance require listening and viewing in context.

## Hand the result to the next person or agent

```powershell
python Scripts/Unreal/shot_review_handoff.py --revision D:/Review/revision.json --baseline-render D:/Review/base-render --candidate-render D:/Review/new-render --baseline-clip D:/Review/base-clip --candidate-clip D:/Review/new-clip --note "Move the light peak earlier. Keep camera, cut and reference audio." --output D:/Review/handoff.json
```

The handoff verifies the editable take hashes against both render receipts, checks the shared project, map, preset, frame range, display rate, and audio alignment, and records the clip identities. Keep the review and revision folders and their referenced files available. Reconcile any mismatch before relying on the comparison.

### Inspect timing and bring the comparison into editorial

```powershell
python Scripts/Unreal/review_compare.py --handoff D:/Review/handoff.json --roi subject,30,20,120,100 --output D:/Review/temporal-differences.json
python Scripts/Unreal/review_otio.py --handoff D:/Review/handoff.json --output D:/Review/compare.otio --relative-media
```

Repeat `--roi NAME,X,Y,WIDTH,HEIGHT` for each isolated region, or omit it for a full-frame profile. The comparison checks both MP4s against their receipts, decodes the stored 8-bit luma, and reports differences from the previous frame and between corresponding frames. Inspect the strongest changes in playback to separate movement from lighting, noise, and proxy encoding. An object-specific measurement such as a silhouette trace is more informative when both lighting and geometry move in the same region.

The `.otio` contains aligned baseline and candidate picture tracks and, when present, one aligned reference-audio track. Clip markers show the changed native keys inside the review range and retain their tick and control identities. The candidate is initially visible. Use `--active baseline` to open on the original. `--relative-media` keeps same-volume clip references relative to the timeline, so preserve that folder layout when moving the package. Native `.otio` round-trips through the official SDK. Track and marker handling depends on the consuming editor and adapter.

Assign one editor writer for the next change. A second agent can review the evidence, compare clips, verify a requested invariant, or work on a separate source file. When an agent connects live, bind its own toolkit connection to the selected project and check the returned project identity. A task receipt from another agent's bridge belongs to the original process and cannot authorize a retry. See [acknowledged task recovery](dependency-paths-and-task-recovery.md).

To file this in a private eMotionGraph project, use its existing `workflow.py --project PROJECT ingest-file HANDOFF_JSON` and retain the returned record ID. Register the actual clips and editable source as artifacts with the receipt as a source. Register the PNG folder with `register-artifact --tree FRAMES --include '*.png'` because those filenames carry both source frame and output ordinal. For a contracted production, bind artifacts and human reviews to the exact output and revision in that project. The handoff starts with creative review unrecorded. Review the passage through the cut, at the intended size and with sound, before recording a creative verdict.

## Design references

- Named beats and overlapping starts draw on timeline labels and deliberate stagger in other motion tools. A cue sheet applies these ideas to existing Unreal keys while the duplicate remains artist-editable. [GSAP timeline positions](https://gsap.com/docs/v3/GSAP/Timeline/to%28%29/) · [Motion Canvas sequence implementation](https://raw.githubusercontent.com/motion-canvas/motion-canvas/main/packages/core/src/flow/sequence.ts) · [Maxon Step Field](https://help.maxon.net/c4d/2026/en-us/Content/html/FLSTEP.html?TocPath=Create%2520Menu%257CField%257CField%2520Layers%257C_____6)
- Unreal Time Warp is useful when a time transformation belongs to an entire authored sequence or subsection. For a mixed shot, a selected-key batch lets the camera cut and other tracks keep their own timing. PinWright's preflight and editor transaction patterns inform the batch boundary. The toolkit separately reloads the duplicated asset from disk for readback. [Epic Time Warp](https://dev.epicgames.com/documentation/unreal-engine/time-warp-track-in-unreal-engine) · [Epic 5.7 key scripting](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/MovieSceneScriptingDoubleKey?application_version=5.7) · [PinWright batch source](https://github.com/PinWright/pinwright-ue/blob/798a44e90a9cbb9e112b0e707b27e24bac3fb14b/Source/PinWright/Private/Handlers/Sequencer/SequenceHandler.cpp#L2760)
- AYON checks for missing interior frames across a render range. Comparing every presented frame extends that approach into review. OpenTimelineIO supplies an interoperable timeline for comparing takes with their native cue provenance. [AYON Unreal frame validation](https://github.com/ynput/ayon-unreal/blob/c6a104df50b26c11ab1c13e2ff03f8c9d7a4fc28/client/ayon_unreal/plugins/publish/validate_sequence_frames.py#L50) · [FFmpeg plane extraction](https://ffmpeg.org/ffmpeg-filters.html#extractplanes) · [OpenTimelineIO schema](https://opentimelineio.readthedocs.io/en/latest/tutorials/otio-serialized-schema-only-fields.html)
