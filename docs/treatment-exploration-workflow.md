# Explore treatments of a shot

The [motion revision workflow](motion-revision-workflow.md) makes one consequential note trustworthy: move a known cue in a saved take, keep everything else, and compare the result. This workflow answers the earlier question: *what should the shot become?* It turns a brief into several genuinely different treatments, renders all of them in motion with the reference audio, measures what each one does around the beats, puts them side by side for the director, and builds the next pass from what was seen. Each treatment is an ordinary Level Sequence take that an artist can open and edit in Sequencer. Hybrids take named components from named parent takes, and every parent stays loadable.

```
brief + music + protected qualities
        │  explore.py init   (beats from the WAV, stage built or measured: the rest pose)
        ▼
pass N: 3–5 treatments that differ in mechanism          ◄──────────────┐
        │  explore.py plan   (divergence enforced, native take numbers)  │
        ▼                                                                │
Unreal: one new take per treatment on the shared stage                   │
        │  explore.py run    (author → reload → render → clip → measure → board)
        ▼                                                                │
look:  observation sheets, contact sheet, grid with sound, metrics       │
        │  explore.py observe / note (agent observations)                │
        ▼                                                                │
direct: the director's notes from the review board                       │
        │  explore.py note --i-am-the-director                           │
        ▼                                                                │
recombine: hybrids and variations with explicit lineage ─────────────────┘
        │  explore.py compose, then plan the next pass
        ▼
native reel (switch takes in Sequencer) · eMotionGraph filing · OpenTimelineIO
```

## What is different from editing one key

| | Revision workflow | Treatment exploration |
|---|---|---|
| Starting point | An approved take | A brief, beats and a stage |
| Unit of change | Existing keys moved in a duplicate | Whole treatments authored from a vocabulary of shot controls |
| Comparison | Baseline vs. one candidate | N takes side by side, synced, with sound |
| What the agent sees | Measured differences | Rendered frames around each beat, curves, protected checks |
| Next step | Accept or redo the note | Hybrids and variations with parent lineage |
| Native result | One new take | One take per treatment, registered as native takes of one slate, plus a reel |

## The stage and its rest pose

All treatments of a shot animate one shared **stage map**. The map holds the *rest pose*: the approved end frame, where the title, camera, lights and flag finish. Treatments never edit the map. Each take binds the stage actors as possessables and keys a journey into (or around) that rest pose, so every take is comparable and the end card is protected by construction.

`explore.py init --build-stage` creates a stage from the brief's roles (useful for title and ident previs). `--inspect-stage` measures an existing artist-built map whose actors carry the role labels. Either way the stage receipt records each role's rest transform, lens, focus and light values, and the measured glyph layout. Compilation uses those measured values.

Use unique labels for roles and their glyph actors. The controlled actors must be unparented because Sequencer transform channels are relative to the attachment while the stage receipt measures world transforms. Uncontrolled scenery can remain attached. Before `run` starts Unreal it checks that the measured map, preset and configured SoundWave packages still match, and that the compiled pass targets the measured stage, clock and take paths. Start a new exploration to measure an edited stage. This guard covers those direct package files. Keep other dependent assets stable in the isolated project copy as well.

Roles:

| Kind | Actor | Native controls a component can key |
|---|---|---|
| `camera` | CineCameraActor | transform; focal length (×rest); manual focus distance; aperture |
| `text3d_glyphs` | one Text3D actor per letter, labelled `<Label>_G00…`, laid out from the word's own kerning | per-letter transform (`g03.Location.Y` …) |
| `spot_light`, `rect_light`, `directional_light` | light actor | transform; intensity (×rest) |
| `mesh` | static mesh actor (e.g. a flag) | transform |

The builder makes the title out of individual glyph actors because Text3D has no Sequencer-keyable per-character controls in 5.7 (its character transform and layout-effect values sit on nested objects Sequencer cannot address, and glyph meshes are pooled at runtime). It measures each prefix of the word in the editor and places every glyph where it sits in the whole word, so the assembled title keeps the font's kerning. It also switches Text3D to its *Custom* material style with lit materials: UE 5.7 Text3D otherwise renders **unlit**, which no light or shadow can affect. The camera and an unbound post-process volume use manual exposure so light treatments are not undone by eye adaptation.

## Write the brief

```json
{
  "schema": "ue-llm-toolkit.treatment-brief.v1",
  "shot": "Threshold",
  "intent": "An end title that feels held back through the intro, then lands with force on the first downbeat.",
  "title_text": "THRESHOLD",
  "display_rate": {"numerator": 24, "denominator": 1},
  "tick_resolution": {"numerator": 24000, "denominator": 1},
  "frame_range": {"start_frame": 0, "end_frame_exclusive": 192},
  "beats": {"downbeat": 96},
  "protected": [
    {"id": "restraint", "kind": "not_legible_before", "beat": "downbeat", "tolerance_frames": 6},
    {"id": "delivery", "kind": "legible_by", "beat": "downbeat", "tolerance_frames": 12},
    {"id": "end_card", "kind": "legible_hold", "min_frames": 48},
    {"id": "hit", "kind": "peak_motion_near", "beat": "downbeat", "tolerance_frames": 4},
    {"id": "wordmark", "kind": "note", "text": "Spelling, typeface and proportions are fixed."}
  ],
  "audio": {"path": "reference.wav", "origin_frame": 0},
  "stage": {"map": "/Game/Treatments/Stage/ThresholdStage.ThresholdStage",
            "preset": "/Game/Treatments/Stage/Review720.Review720",
            "sound": "/Game/Treatments/Stage/ReferenceCue.ReferenceCue",
            "content_path": "/Game/Treatments/Threshold",
            "roles": {"camera": {"kind": "camera", "location": [-1150, 0, 104], "rotation": [0, 0, 0]},
                      "title": {"kind": "text3d_glyphs", "location": [0, 0, 80], "rotation": [0, 0, 0]}}}
}
```

Beats are named display frames. The brief is authoritative: `init` analyses the WAV, snaps each named beat to the nearest strong onset and reports disagreements, but it does not overwrite the brief. Listen and correct the brief if the detector is right. Protected qualities of kind `not_legible_before`, `legible_by`, `legible_hold` and `peak_motion_near` are checked against every rendered take; `note` items are carried to the review for human eyes. Times anywhere in a treatment can be a frame number or a beat reference such as `downbeat`, `downbeat-6`, `end`.

`init` checks any supplied `audio.sha256` and records the reference WAV hash in the measured brief. It binds the cue used for review encodes. When you import or configure a SoundWave on an artist-built stage, verify its correspondence to the reference WAV separately.

## The vocabulary of treatments

A treatment is a short list of **components**. Each component is a shot control with a few artist-facing parameters that writes ordinary Sequencer keys (cubic, linear or constant, with flat user tangents where an ease is meant). Run `explore.py components` for the live list with parameter ranges.

| Component | What it does | Qualities |
|---|---|---|
| `camera.push` | The camera travels toward its approved framing and arrives on a beat; distance, rise, drift and travel shape set the pressure | buildup: approach · landing: camera arrival |
| `camera.punch` | The lens punches in on a beat and relaxes | landing: lens punch |
| `camera.rack` | The title is held soft in shallow depth and focus pulls onto it on a beat | buildup: withheld focus · landing: focus pull |
| `camera.orbit` | The camera arcs around the title, keeping it centred, and arrives square on a beat | buildup: arc around the subject · landing: square arrival |
| `type.converge` | Letterforms start widely spaced (optionally scattered in depth), drift, then snap into alignment in a chosen order with overshoot | buildup: dispersed letterforms · landing: letterform snap |
| `type.rise` | Letters rise into place from below their baseline, one after another | landing: letterform rise |
| `type.stand` | Letters lie flat, face up, and stand into place one after another, the last on the beat | buildup: letterforms laid down · landing: letterforms stand up |
| `light.flag_sweep` | A flag holds the title in the key light's shadow; the edge creeps, then clears on a beat | buildup: concealment · landing: shadow release |
| `light.key_swell` | A light (`key`, `rim` or `fill`) rests low, swells, then hits full on a beat; on a rim it stops edge light giving the shape away | buildup: low key · landing: light hit |

Two components may not key the same channel; `plan` and `compose` refuse the conflict and name both. `camera.push` travels along the camera's own view, right and up axes from its rest rotation. Each compiled plan records `vocabulary_version`; it changes whenever a component writes different keys for the same parameters, so takes compiled before and after a change stay distinguishable. New components are plain Python functions in `treatment_spec.py` registered with `@component(...)`; give them a summary in shot language, a few bounded parameters and their qualities.

## Plan a pass

```json
{
  "schema": "ue-llm-toolkit.treatment-pass.v1",
  "pass": 1,
  "question": "Which mechanism makes the restraint feel deliberate and lets the downbeat land hardest?",
  "divergence": "enforced",
  "treatments": [
    {"id": "B", "name": "Converge",
     "intent": "The letters hang far apart, drift inward, and snap together centre-out so the word only exists on the downbeat.",
     "mechanism": "Spacing carries the buildup; the snap carries the landing.",
     "watch_for": "Does the drift read as restraint or indecision?",
     "components": [{"use": "type.converge", "params": {"land": "downbeat", "spread": 3.4, "order": "center_out"}}],
     "origin": {"kind": "proposal", "by": "agent"}}
  ]
}
```

`explore.py plan` validates the pass, refuses treatments that use exactly the same components unless one is labelled a variation (parallel alternatives only pay off when they differ in idea), checks every hybrid's parents and components against earlier passes, allocates native take numbers and compiles one native track plan per treatment. Hybrids and variations record what they changed from each parent in `plan-report.json`.

## Run a pass

```powershell
python Scripts/Unreal/explore.py run --workspace D:/Explore/Threshold --pass 1
```

For every treatment `run`:

1. authors a new Level Sequence `<Shot>_<NNN>` on the stage in one isolated editor process: possessable bindings for the role actors, component child bindings for lens, focus and light values, keys resolved against the measured rest pose, the camera cut, the reference audio section, the beats as Sequencer marked frames, a lineage note in the sequence's metadata, and a native take registration (`TakeMetaData` slate + take number) when the Takes plugin is enabled. It saves, reloads from disk and re-reads every planned key. The stage map's bytes must be unchanged afterwards.
2. renders the take through the isolated Movie Render Queue path of the [review-render workflow](ue57-review-workflow.md) with the same map, preset and range as every other take;
3. encodes an H.264 review clip with the reference WAV on the exact frame clock. New review clips and comparison grids verify short closed GOPs for backward seeking. Existing v1 clips remain readable;
4. measures the take's own native PNGs (byte-checked against the render receipt): per-frame **motion** (frame difference of log luma with the frame median removed, so exposure drift does not register), **lock** (correlation with the take's final frame inside the title's OCR box), **readable** (Windows OCR similarity to the title text, through Windows PowerShell 5.1, about 25 ms a frame) and mean **luma**. Events: `first_readable` (the first of two consecutive OCR matches — the read is given away), `readable` (held to the end from two consecutive reads, ignoring single-frame OCR dropouts afterwards), `lock`, per beat the `hit` (strongest change within 0.75 s), and the `peak` (strongest change of the whole take, which `peak_motion_near` checks). Every event is also reported relative to each beat, with a restraint index, a 96-value output-space descriptor, and the brief's protected checks as pass / fail / unmeasured (`unmeasured` whenever OCR is unavailable, never `pass`);
5. builds the review board in `passes/NN/board/` (a new `board-2`, `board-3` … when take evidence is newer than the last board): `grid.mp4` (all takes tiled with labels, a frame/timecode strip and beat ticks, with the reference audio), `contact-sheet.png` (takes × beat-relative frames), one `observation-<take>.png` per take (frames concentrated around the beats, the four curves with event markers, and the protected checks — made for an agent to read), `index.html` and `board.json` (input and output identities, pairwise output-space distances with near-duplicate warnings, `creative_review: "unrecorded"`).

Open `index.html` locally beside its media. The browser takes follow a shared clock. The frame slider, arrow keys, J/K/L, beat jumps and in/out loop give you ways to inspect a cut, and the audio selector lets you choose one take’s audio when the pass has a cue. `grid.mp4` is the tiled playback with all takes on a single video timeline. The board has per-take cards, curves, descriptor comparisons and a direction form. Confirm the viewing modes you actually used and explicitly choose any components to carry forward before exporting direction.

Each step writes new files and is skipped when its verified output already exists, so an interrupted run resumes. A failed authoring job leaves a failed receipt; remove the half-made takes from the project copy before planning again.

Warm timings on the verification workstation (UE 5.7.4, RTX 5090): building the stage 18 s; authoring four takes 16–21 s; rendering a 192-frame 1280×720 take 20–28 s; measuring a take about 9 s; building a board about 6 s. The whole first pass — init, plan, author, four renders, four clips and the reel — took 2 min 23 s.

`explore.py reel --pass 1` authors `<Shot>_Reel_P01`, a sequence whose Cinematic Shot track lays every take end to end. Open it in Sequencer to play the pass as a reel; right-click any shot and use **Takes** to swap in another take of the slate.

## Look, then direct

`explore.py observe --pass 1` prints what each take was meant to do, what to watch for, the measured events relative to the beats, the protected checks and the images worth opening. An agent should open the observation sheets and the contact sheet, compare them with the metrics, and file what it saw as **agent observations**:

```json
{
  "schema": "ue-llm-toolkit.treatment-notes.v1",
  "pass": 1,
  "recorded_by": {"type": "agent", "name": "Claude Code"},
  "viewing": {"modes": ["sampled-frames", "contact-sheet", "metrics"]},
  "takes": {"01-B": {"verdict": "develop", "strengths": ["The word only exists on the downbeat"],
                     "problems": ["Centre letters align early and read as RESHOL"], "keep_components": [0]}},
  "next": {"request": "Combine C's concealment with B's snap", "combine": [{"take": "01-C", "component": 0, "why": "buildup"}]}
}
```

The director reviews `passes/NN/board/index.html` (synchronised clips with sound, beat markers, curves, protected checks) or `grid.mp4`, records verdicts, strengths, problems and the components to keep, and exports the same JSON with `recorded_by.type: "human"`. Only the director files it, with `explore.py note --i-am-the-director`. Agent observations never become direction.

## Let the measurements propose corrections

Run `suggest` in the complete exploration workspace with its source render frames, clips and metrics. It uses the same take and receipt validation as the review board. An archive that keeps only frame hashes is suitable for reading its stored reports and media. Keep the complete renders if you want to use `suggest` or validate a draft there.

```powershell
python Scripts/Unreal/explore.py suggest --workspace D:/Explore/Threshold --pass 1
python Scripts/Unreal/explore.py suggest --workspace D:/Explore/Threshold --pass 1 `
  --select V1 --select H3 --draft D:/Explore/Threshold/next-pass.json
python Scripts/Unreal/explore.py plan --workspace D:/Explore/Threshold `
  --pass-file D:/Explore/Threshold/next-pass.json
```

Use the IDs printed for your pass. A retime moves one landing component based on the measured whole-take peak while retaining all other components. An early OCR read can prompt a single-parameter test or an additive hybrid. The donor must satisfy the same concealment check and have a held read, and it must meet any delivery and hold checks. Every proposal compiles against the measured brief, which filters channel conflicts, out-of-range changes and identical compiled motion. An older report without the whole-take peak can still support a legibility proposal.

Drafts contain standard treatment-pass JSON. The origin records the check and the exact parent metrics and render manifest digests. `plan` verifies those references again before writing a new pass. It creates editable hypotheses for testing, with native authoring and rendering handled by `run`. Compare both parent and child in motion. The `observe` carry-over table lines up their measurements for each borrowed component, and the frames can reveal clues the measurements miss, such as recognizable fragments before a full-word OCR match. OCR coverage gaps leave legibility checks unmeasured, and a flat motion signal contributes no peak.

## Recombine

```powershell
python Scripts/Unreal/explore.py compose --workspace D:/Explore/Threshold `
  --take-component 01-C:0 --take-component 01-B:0 --set 1.spread=2.2 `
  --id H1 --name "Eclipse into Converge" `
  --intent "Letters gather in the dark; the shadow releases as they snap." `
  --reason "C held the read best; B landed the beat hardest."
```

`compose` copies each named component (with its parameters) from its parent treatment, applies explicit parameter changes, records the parents and the reason, and compiles the result against the brief so a channel conflict is caught immediately. Put the printed treatment into the next pass. Choosing aspects explicitly, instead of asking a model to "merge" two takes, keeps the result predictable and the lineage inspectable.

## Hand over

* `explore.py status` shows passes, takes, progress and lineage.
* `python Scripts/Unreal/emotiongraph_filing.py --workspace W --pass N --ledger PRIVATE_LEDGER --package EMOTIONGRAPH_PACKAGE` files the pass through eMotionGraph's own commands: the brief, measured brief, stage receipt, beats, plan, plan report and authoring receipt as evidence; per take a concept (premise, mechanism, what to watch for, author), the saved take package, its PNG frame tree and review clip with their sources, a treatment declaration that supersedes the clip record (hybrids carry lineage from their parents' declarations), and the metrics as evidence; agent notes as agent-authority reviews and human notes as human feedback backed by the ingested notes file. Treatments are filed with agent authority whoever proposed them (only filed human notes carry human authority), every record carries a stable idempotency key so a retry after a partial failure returns the same records, and notes naming takes outside the pass are refused. It never records an approval, then runs `validate` and keeps every record ID in `passes/NN/emotiongraph/filed.json` so later passes link to their parents.
* `explore.py export-emotiongraph --pass N` writes `passes/NN/emotiongraph/`: a filing plan for eMotionGraph's existing commands (ingest the brief, beats and receipts as evidence; register each take package, PNG tree and clip; declare treatments; file agent observations as agent-authority reviews and human notes as feedback), a blind-review manifest with its key kept separately, and a synthesis-map skeleton for hybrids. eMotionGraph keeps Unreal as an unreviewed execution route until you decide otherwise.
* `python Scripts/Unreal/exploration_otio.py --pass-dir W/passes/NN --brief W/stage/brief.measured.json --output pass.otio --relative-media [--active TAKE]` exports a pass as an OpenTimelineIO timeline: one picture track per take (one enabled), the reference audio, beat markers, measured events as clip markers, and each clip's sequence path, package hash, take number and lineage in metadata.

## Limits

* Metrics are evidence about timing, legibility proxies and motion in the rendered frames. They do not establish creative quality, perceptual sync or colour fidelity. OCR readability is a proxy for "the word reads", not for how it feels.
* Agent observation of stills and sampled frames is not playback. Rhythm, sync and weight need normal-speed viewing with sound by a person.
* The stage builder is a previs kit for title and ident staging. Artist-built stages, Motion Design scenes, Niagara and character work bind through `--inspect-stage` and new components.
* Components key absolute transform sections. Layered blending and constraints in an artist’s stage can change the rendered motion, so inspect the result.
* OCR reads a word only when most of its letters are present and legible. It does not read dim rim-lit outlines a person can still make out, and partial strings ("RESHO") never count as the title. Look before trusting `first_readable`.
* The output-space descriptor is coarse: takes whose curves are dominated by the same event (for example three concealment releases) can be flagged as near-duplicates although they look different. Treat the warning as a prompt to look.
* Existing clips retain their original seek points. Shorter GOPs improve access to distant frames at the cost of larger review files, with the size difference depending on the shot.
* An exercise on an original synthetic stage (like the verification below) is engineering evidence only. Creative acceptance needs a real brief, real assets and the director's judgment.

## Verification on UE 5.7.4

An end-to-end run on Windows UE 5.7.4 (CL 51494982) used a fresh project copy, an original 8-second synthetic cue (quiet intro, a hard downbeat at 4.000 s, 120 BPM after) and an original stage: the word THRESHOLD as nine Text3D glyphs, a cine camera, key and rim spots, a camera-invisible flag, a cyc and volumetric fog. Everything ran through `explore.py`:

* `init` built the stage and confirmed the brief's downbeat: with the final analyser the hinted beat snapped to the cue's onset at frame 95.95 (−2 ms from frame 96) and the unassisted estimate agreed (frame 96, bar confidence 1.31). During development an earlier analyser revision guessed frame 120 unassisted; the brief stayed authoritative and the disagreement was reported, which is the intended behaviour.
* Pass 1 authored four takes with distinct mechanisms — camera approach, letterform convergence, flag concealment, rack focus with a lens punch — as `Threshold_001`–`004`. Every planned key and channel default was re-read from disk after reload; native take registration (`TakesCoreBlueprintLibrary.find_takes`) returned all of them.
* Measured: the approach was readable from frame 0 and the rack from frame 35 (both failed `restraint`); convergence first read at +4; concealment at −1. Agent observations from the frames noted that the rim light kept the letters' outlines visible in the shadow.
* Pass 2 was built from that evidence with three hybrids, a retimed variation and a new spatial proposal. The first read in the approach-in-shadow hybrid moved from −96 to −1. The original beat-window metrics placed the concealment-into-convergence hit at −1, the convergence with lens punch at 0, and the retimed concealment at 0.
* Pass 3 followed `suggest` and the pass-2 notes. The original beat-window metrics reported the approach-in-shadow release at 0 and first read at +1. Retiming the standing letters moved the spatial take’s hit from −5 to 0 with first read at +4. These takes were authored with readback of keys, channel defaults, playback range, rates and the audio section.
* A fresh stage build in a separate project copy confirmed the stage receipt's `stage_spec_sha256` equals the submitted stage and the brief is not mutated.
* The original three passes were filed into a private eMotionGraph ledger with agent review authority and zero validation findings. The first two were exported to OpenTimelineIO and read back with the official SDK 0.18.1.

On a copy of the same project, a later pass used the verified draft workflow to compare two single-parameter controls with two additive hybrids. Adding letter convergence to the approach shifted first OCR read from frame 0 to frame 96 with the original camera and light controls intact. The contact sheet still showed recognizable fragments before frame 96. A second pass compared lowering the rim with lowering it and adding a moving flag. The flag suppressed the fragments in the sampled pre-beat frames, put the strongest change at frame 96, and yielded a sustained OCR read at frame 101. Both passes preserved their parents and were filed with agent review authority. This remains an engineering demonstration on a synthetic brief. Creative acceptance calls for human playback and direction on project material.

## Design references

* SceneAssistant compares structured actions with iterative rendered feedback against a one-shot baseline for static 3D arrangement. Its open-vocabulary scene study reported preference rates of 65.0% with feedback and 26.82% for the one-shot baseline. This informed the treatment loop. Timing, legibility and rhythm require their own evidence. [SceneAssistant paper](https://arxiv.org/html/2603.12238v1#S4) · [Implementation](https://github.com/ROUJINN/SceneAssistant)
* Design Galleries investigates browsing perceptually different results. The board uses coarse descriptors of the rendered motion and images as comparison aids. [Design Galleries paper](https://www.eecs.harvard.edu/~shieber/Biblio/Papers/design-galleries.pdf)
* Parallel prototyping (Dow et al., TOCHI 2010; CHI 2011) — parallel alternatives and sharing several designs beat serial iteration.
* Spellburst explores branching and merging for generative art. In this workflow, `compose` names the component from each parent to keep the change inspectable. [Spellburst paper](https://hci.stanford.edu/publications/2023/subramonyam_spellburst.pdf)
* MoVer tests spatiotemporal predicates and feeds failures back into an animation generator. Its correctness improvement from 58.8% to 93.6% applies to its prompt benchmark with up to 50 iterations. Unreal’s protected checks provide narrower render diagnostics. [MoVer paper](https://arxiv.org/abs/2502.13372)
* Houdini Takes and Wedge TOP; Unreal Sequencer takes, `TakeMetaData` and Cinematic Shot tracks — native ways to hold alternatives without overwriting them.
