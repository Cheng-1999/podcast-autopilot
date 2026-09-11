# Changelog

## Unreleased — 2026-09-12

Autopilot policy engine, one-screen editor workspace, the splice engine that
makes approved cuts sound right, the AI editorial pass, and Part C: async
cancellable render jobs, mute mode, per-span tighten recovery, an honest
benchmark and cut-list export. pytest 883, vitest 387, Playwright 8/8.

- `bbc5489` feat(render-jobs): preview and export are cancellable background
  jobs (`kind: "render"`). `POST .../editor/preview` with `Prefer:
  respond-async` and the new `POST .../editor/export` answer `202` with a job
  id; progress comes from `run_ffmpeg_with_progress`, a cancel kills the ffmpeg
  process tree and deletes only that job's own partial, and the newest 3
  previews per part are kept. An export renders `<part>.edited.wav`, its
  receipt and the join scores through the same `run.render_part_export` the
  pipeline `apply` stage uses and marks that stage cached; `assemble` is not
  run, and a render job no longer reserves the editor, so the part stays
  editable while it renders.
  Adds `PlanItem.mode: "cut" | "mute"` (room tone, timing preserved, never
  charged against the removal budget but capped by its own audit ceiling,
  `autopilot.filler_mode`), tighten recovery measured per span with
  `splice.span_silence_runs` so a dropped mark names the longest pause it
  actually measured, `GET .../parts/{part}/cutlist?format=json|edl`, and
  `corpus export` plus tier-aware `benchmark` reporting. Limits: the EDL `M2`
  line is a comment convention, not a validated CMX3600 motion directive; a
  preview also runs `measure_joins`, one short decode per join; and a render
  job re-reads the plan, so a plan changed mid-render fails the job instead of
  silently exporting the wrong revision. pytest 883 (827 before).
- `f2a8888` feat(editor): the Preview tab follows the render job over SSE with
  a poll fallback, showing a progress bar, the percent and **Cancel render**; a
  finished preview loads from its own media URL instead of a blob, and a server
  that ignores the async header still returns the WAV through the same button.
  New header **Export part**, enabled only on a saved, clean draft, reports in
  the same place and refreshes QC, the joins list and the episode record when it
  finishes. A `Cut / Mute` toggle in the inspector, a `MUTE` badge in the Edits
  list, grey struck-through words in the transcript and a per-row mode select in
  the Queue (carried by **Accept all auto** as one undoable step) expose mute
  mode; **Download cut list (JSON)** and **(EDL)** are plain links beside the WAV
  download. Limits: the cut list and the export read the saved plan, so with a
  dirty draft they are one save behind and nothing in the UI says so; the render
  stage constants exist but the dashboard StatusBar is still not wired to a
  render job. vitest 387 (360 before), Playwright 8/8.
- `5401e70` docs: `docs/PART-C-SPEC.md`, the contract both lanes were built
  against; `docs/API.md` gains the *Render jobs* subsection, `POST
  .../editor/export`, `GET .../cutlist` and the `PlanItem.mode` rules;
  `docs/AUDIO-QC.md` gains a *Mutes* section (room tone is only looked for in
  the first 120 s and the fallback is indistinguishable in the join row);
  `docs/AUDIO-EDITOR.md` gains the preview/export job, removal-mode and cut-list
  sections; and the Part C implementation, review and fix reports land under
  `ops/reports/2026-09-12-*`. README and `docs/PRO-EDITOR-ROADMAP.md` updated to
  match, including the roadmap rows for rendering and the evaluation corpus.

- `b0422bf` (agy, T-0028 continuation): splice A/B audition, clip gain and
  fades with selectable crossfade curves, export QC, evaluation benchmark
  harness. Audited straight afterwards; findings fixed in `e5f6377`.
- `e5f6377` fix(render): gain/fades were dropped from any plan with an enabled
  cut, so derived keeps now inherit them (real ffmpeg: -6 dB lowers RMS by
  6.0 +/- 0.5 dB); fade-in applies only to the first carved fragment, fade-out
  to the last; `audit` bounds fades, gain on a `cut` item is documented as not
  rendered, receipts write atomically; the benchmark stopped scoring gold cuts
  against themselves, so the bundled corpus exits 1 until candidates exist.
- `763219b` feat(autopilot): `autopilot.py` tiers pause, filler, repeat and
  reviewed AI proposals into auto / review / rejected under protected regions,
  `audit_plan`, the removal budget and a mode gate; profile `autopilot:`
  defaults to `review`, which enables nothing; it never disables a human
  decision and never saves a failing plan. Adds CLI `autopilot <episode.yaml>
  [--part] [--ai]`, a run stage between `plan-repeats` and `audit`, `POST/GET
  .../editor/autopilot`, a per-part `autopilot.json`. Mode `full` needs
  unanimous Claude/Codex/Antigravity approval, still unqualified (ADR-001).
- `3050821` feat(editor): one-screen workspace with transport, overview minimap,
  detail waveform, selection row, contextual gain/fade row, transcript and a
  tabbed inspector (Queue / Edits / AI / Versions / QC / Preview). Queue accepts
  or skips autopilot decisions as undoable draft changes; Skip is browser-local
  and nothing reaches the export until Save. QC runs on demand for source or
  export with freshness from the render receipt; transcript editing is
  transcript-only (seek, word-range select), `[` `]` select, Shift+A / Shift+B
  audition, five locales.
- `6847e0a` test(ai): live three-CLI cross-review smoke test recorded in
  `ops/reports/2026-09-11-live-ai-cross-review.md` (`ai-check` passed for
  claude, codex and antigravity; two synthetic cases returned structured votes,
  a meaning reversal rejected 3/3 and a redundant repeat approved 3/3).
  `tests/test_reviewed_export.py` replays those vote patterns through
  `run_autopilot` with a real ffmpeg render, mono and stereo. Synthetic text
  only: no podcast data, no plan writes, and no accuracy claim follows from it.
  JSON booleans are no longer accepted as seconds or as `valid`.
- `df519b2` feat(splice): new `splice.py` refines every approved cut at render
  time: boundary snapping to silence and a zero crossing under a transcript
  word guard, one breath at the join, a natural gap (trim excess or insert room
  tone), a per-join crossfade, and post-render measurement written to the
  receipt with a score and flags. Adds a profile `splice:` block (enabled by
  default), `POST .../editor/joins`, `GET .../parts/{part}/joins`, refined
  splice-preview auditions, a RUN_REPORT `Joins` line and CLI `joins`.
  Plans with no silence structure render byte-identically to before. Real EP5
  plan: 14 joins in 1.2 s. Analysis still costs roughly two ffmpeg spawns per
  join. pytest 723 (674 before).
- `b2cd584` feat(editor): the join plan becomes visible. Inspector gains a
  debounced Join strip for the selected cut with gap, crossfade and Snap
  overrides written to `item.splice` (undoable, never previewed while the edit
  lock is held); QC gains a Joins section listening-first on flagged or
  sub-0.6 scores; Queue rows show the last export's score and an amber flag
  dot. Five locales, vitest 324 (283 before), Playwright 7/7 against mocked
  `/joins` routes: no e2e dependency on real ffmpeg.
- `62b7ffd` docs: `docs/SPLICE-EDITORIAL-SPEC.md`, the implementation contract
  both parts were built against, plus the Part B adversarial review and fix
  reports under `ops/reports/`.
- `afba1fe` feat(editorial): a configured CLI reads the whole transcript and
  returns a summary, a structure list and typed marks (cut, tighten, keep,
  chapter, flag). `ai_editorial.py` validates fail-closed, snaps mark edges to
  transcript word edges within 0.5 s, and converts: cut and tighten into
  audited candidates that go through the three-reviewer pass and the autopilot
  tiers, keep into a disabled protect proposal, chapter and flag into stored
  records that never reach the manifest. Adds immutable content-addressed run
  history, `POST/GET .../editor/editorial` (+ runs), CLI `editorial
  <episode.yaml> [--part] [--style]`, `ai-check <provider> --editorial` and
  `ai_suggest.proposer`. Nothing is ever applied automatically and `plan.json`
  is never written by the pass. Live contract checks used synthetic data only:
  claude 6 s, antigravity 54 s, codex blocked by an exhausted ChatGPT usage
  limit until 2026-09-15, so no real episode has been scored. pytest 805
  (723 before).
- `bc415a6` feat(editor): Editorial block above the Queue tiers with a style
  select and `Analyze episode` behind a consent dialog that names the provider
  and says the transcript is sent, failing closed without confirmation; then
  summary, structure (seek), keep marks with an undoable Protect, flags,
  chapters with a single copy action that writes nothing to the manifest, and
  dropped marks in a `<details>`. Queue rows gain CUT / TIGHTEN badges and
  severity ticks; the transcript renders keep runs and structure boundaries.
  vitest 360 (324 before), Playwright 7/7 with mocked editorial routes.
- `00c14a2` docs(ops): Part A implementation, review and fix reports.


## 0.2.0

Web dashboard: a FastAPI backend (`src/podcast_autopilot/server/`, all
routes under `/api`) plus a Vite + React 19 + TypeScript SPA (`web/`),
served together by `dashboard.ps1` and recommended over the Streamlit app
for day-to-day use.

- `dashboard.ps1`: one-command runner — creates/updates `.venv`, installs
  Python dependencies, checks ffmpeg/ffprobe, builds `web/` with
  `npm ci && npm run build` when `web/dist` is stale, then serves the API
  and the built SPA together with uvicorn (`-Port`, `-NoBrowser`). Binds
  `0.0.0.0` (LAN-reachable, no authentication) so other devices on the same
  network can drive a run.
- Backend: episode discovery (`episodes/*.yaml` real + `examples/*.yaml`
  bundled), upload-by-path or multipart upload (registers a path, never
  copies the source file, unless using the multipart upload form), run
  jobs with SSE progress streaming and cooperative cancel (checked between
  pipeline stages, so already-cached stage outputs survive a cancel),
  waveform peaks, plan get/put (re-audits before saving, `422` on failure),
  transcript, clips (list + render), deliverables listing, and range-
  request media serving.
- Frontend: episodes list, a new-episode wizard (upload, reorder parts,
  intro/outro/BGM incl. duck parameters, chapter markers), a live run
  screen (SSE-driven stage progress), a review screen (waveform, plan item
  toggles with inline `422` audit errors, snippet playback, reapply), and a
  clips table with inline playback and download. Desk-dense visual family
  (IBM Plex Sans/Mono + Noto Sans TC), zh-TW UI copy.
- `web/e2e/`: a Playwright smoke test against the bundled synthetic example
  (`npm run e2e`), driving episodes-list -> start run -> wait for done ->
  review -> toggle a plan item -> save -> verify `plan.json` changed.
- `docs/RUNS.md`: a real dashboard-driven EP3 run (create-by-path, run,
  review with one filler enabled, reapply, deliverables playback), recorded
  alongside the existing CLI run and the fresh-clone bundled-example smoke
  run.
- README: dashboard is now the recommended way to use the tool; the
  Streamlit app (`app.py`) remains as a functional subset, documented in a
  single line.

## 0.1.0

Initial release. CPU-only Windows podcast post-production pipeline built
around a `probe -> plan -> audit -> apply -> receipt` architecture
(reference: Hao0321/video-autopilot-kit, see `NOTICE`).

- `probe`: ffprobe metadata + ffmpeg `loudnorm` measurement pass.
- `clean`: denoise (`noisereduce` primary, `afftdn` fallback) + highpass +
  de-esser + compressor voice chain, then level-independent loudness
  normalisation: measured pre-gain to nominal level, linear gain to the
  integrated target, 4x-oversampled look-ahead true-peak limiter, and a
  measured verification pass (ffmpeg `loudnorm` is only used to measure).
- `plan-pauses`: pause-tightening edit-plan proposal. The silence threshold
  `pauses.noise` defaults to `"0LU"`, relative to the file's integrated
  loudness (an absolute `"-35dB"` is still accepted), so the same profile
  finds pauses on a -35 LUFS raw take and on the -16 LUFS cleaned part that
  `run` feeds it.
- `transcribe`: faster-whisper (CTranslate2, CPU, int8) Traditional Chinese
  transcription (`opencc s2twp` post-pass), `transcript.{json,srt,md}`.
  Model downloads set `HF_HUB_DISABLE_SYMLINKS=1` so a fresh clone on a
  Windows machine without Developer Mode does not die with WinError 1314.
  (`huggingface_hub` is left unpinned: 1.30 needs a newer click than the
  typer 0.12.5 / click 8.1.8 pins allow; the env var works on any version.)
- `plan-fillers`: filler-word detection from the transcript, written as
  disabled (`enabled: false`) proposals into `plan.json`.
- `audit`: fail-closed edit-plan validation (source hash, no overlaps,
  in-range, known kinds only, filler containment rules).
- `apply`: ffmpeg render of the audited plan with crossfaded joins.
- `assemble`: multi-part join, optional intro/outro crossfade, sidechain-
  ducked BGM, chapter markers, tagged MP3 export with a receipt.
- `run`: one command chaining `probe -> clean -> plan-pauses -> transcribe
  -> plan-fillers -> audit -> apply` per part, then `assemble`, with
  per-stage caching keyed on (source sha256, profile sha256, stage
  version; `transcribe` also keyed on the whisper model size), `--force`,
  `--dry-run`, `--skip`, and a generated `RUN_REPORT.md` (per-stage timings,
  seconds removed, loudness before and after cleaning per part and of the
  final MP3, disabled filler proposals, fully pinned re-apply command).
  `--dry-run` writes its preview to `RUN_REPORT.dry-run.md` so it never
  overwrites the report of the last real run.
- `docs/RUNS.md`: timings and results of the real EP3 end-to-end run.
- `run.ps1`: one-command runner (creates `.venv`, installs dependencies,
  checks ffmpeg, runs the pipeline). With the bundled
  `examples/episode.example.yaml` it first generates the two 20 s placeholder
  parts (`make-example`); that manifest's chapters fit inside those 40 s.
- `app.py`: Streamlit control panel (run, view `RUN_REPORT.md`, review/
  toggle plan items, re-apply).
- README (zh-TW + English), profile examples, edit-plan JSON schema
  `podcast-autopilot.edit-plan/v1`.
