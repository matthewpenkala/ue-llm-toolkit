---
name: explore
description: Explore genuinely different treatments of one Unreal shot with the UE LLM Toolkit. Author each treatment as a separate native Level Sequence take on a shared stage, render all of them in motion with the reference audio, look at the rendered evidence, then propose or compose the next pass (hybrids keep their parents). Use for titles, idents, product shots and other designed shots when the direction is still open.
argument-hint: "[shot brief, project copy and workspace]"
disable-model-invocation: true
---

# Explore treatments of a shot

The task is in `$ARGUMENTS`. The full workflow, schemas and limits are in
`docs/treatment-exploration-workflow.md`; read it before the first pass.

## The loop

1. **Brief.** Write or check the brief: intent in one sentence, the beats it is timed to
   (`downbeat` from the music, confirmed by listening), protected qualities, and the stage
   roles (camera, title, key light, flag ...). Run `explore.py init` once on a trusted
   project copy. It analyses the WAV, builds or measures the stage map and records the rest
   pose every take is compiled against.
2. **Diverge.** Plan a pass of 3–5 treatments that differ in *mechanism* (camera language,
   letterform structure, light and shadow, optics, timing), not in parameters. Run
   `explore.py components` for the vocabulary. State each treatment's intent, mechanism and
   what to watch for before rendering. `explore.py plan` refuses near-duplicates.
   Include at least one option the brief did not ask for.
3. **Render and measure.** `explore.py run --pass N` authors every take in Unreal (new
   packages; nothing is edited in place), renders them with the same map, preset, range and
   audio, encodes review clips, measures timing and legibility against the beats and builds
   the review board (`passes/NN/board/index.html`, `grid.mp4`, contact sheet).
4. **Look before deciding.** Run `explore.py observe --pass N` and open every
   `observation-<take>.png` and the contact sheet with the Read tool. Compare what you see
   with the metrics; investigate disagreements instead of trusting either. Write what each
   take does well and what it gives away, as agent observations
   (`recorded_by.type: "agent"`), and file them with `explore.py note`.
5. **Direct.** Creative direction comes from the person. Ask them to review the board at
   normal speed with sound and export their notes; they file them with
   `explore.py note --i-am-the-director`. Never write or file human notes yourself.
6. **Recombine.** Build the next pass from the evidence: hybrids that take a named
   component from each parent (`explore.py compose --take-component 01-C:0
   --take-component 01-B:0 ...`), variations that change one parameter with a stated
   reason, or new proposals. Name which quality you expect to carry over from each parent
   and check it in the next render.
7. **Hand over.** `explore.py reel --pass N` lays the takes on a native shot track so the
   director can switch takes in Sequencer. `explore.py export-emotiongraph --pass N` writes
   the eMotionGraph filing plan, blind-review manifest and synthesis-map skeleton.

## Rules that keep the evidence honest

- Every take is a new package; parents stay loadable. Never edit the stage map during an
  exploration: start a new exploration if the stage must change.
- Metrics measure timing, legibility proxies and motion. They do not judge the work. A
  protected check that fails is a fact to show the director, not a verdict.
- Distinguish what you saw (frames you opened), what was measured, and what you infer.
  Say when you have only looked at stills: rhythm and sync need playback with sound.
- A synthetic or exercise stage is engineering evidence only, never a creative reference.
- Report the workspace, takes and passes made, what was rendered and measured, what you
  observed, and what still needs the director's eyes and ears.
