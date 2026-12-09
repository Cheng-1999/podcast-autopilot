# Changelog

## Unreleased — 2026-09-14

Autopilot policy engine, one-screen editor workspace, the splice engine that
makes approved cuts sound right, the AI editorial pass, Part C (async
cancellable render jobs, mute mode, per-span tighten recovery, an honest
benchmark and cut-list export), Part D (a splice-quality guard in the
autopilot, loudness presets with the EBU true-peak rule, cross-session undo,
a loudness meter, decode clustering and a render row in the status bar),
Part E (a cut that absorbs the cuts it covers, and one recording published as
several episodes) and Part F (a re-run may never discard a human plan
decision). pytest 1117 (1 skipped), vitest 486, Playwright 10.

- `1899d91` fix(pipeline): never discard human plan decisions; per-stage cache
  fingerprints; plan and evidence migration. Contract in `docs/PART-F-SPEC.md`,
  written after a real data loss on EP5: editing `ai_suggest.timeout_s` changed
  the whole-file profile hash, so every stage re-ran, the re-cleaned WAV carried
  a new fingerprint (stereo preservation from `782a80c`, not nondeterminism),
  and `plan-pauses` rebuilt `plan.json` from scratch, dropping 38 AI candidates,
  3 manual cuts and a split with no archive. Four changes. **(1) `plan-pauses`
  merges instead of replacing**: the previous plan is archived to
  `editor-history/<sha>.json` first, then `plan.merge_replan` carves the fresh
  pause cuts into the retained plan, so manual/AI cuts, enabled *and* disabled
  filler/repeat proposals, protections, per-item `mode`/`gain_db`/`fade_*`/
  `splice`, splits and the human render settings survive; a pause cut that
  collides with a human cut, fade, enabled protect or enabled mute is dropped
  and counted (`pauses dropped for human items: n` in `RUN_REPORT.md`), the
  delivery targets `loudness_target_i/tp` come from the fresh profile while
  crossfade and sample rate stay the human's, and a merge that fails
  `audit_plan` fails the stage with `plan.json` untouched. `plan-fillers` /
  `plan-repeats` now refresh an existing item's span with `model_copy`, so a
  muted filler stays muted instead of reverting to a cut. **(2) Per-stage config
  fingerprints**: `run.config_fingerprint(stage, config)` replaces the whole-file
  profile sha, pinned by a 26-entry bidirectional matrix test (each setting
  against the exact set of stages it must invalidate, so both a missed and a
  spurious invalidation are red); a timeout or AI setting no longer invalidates
  `clean` or `transcribe`. `python -m podcast_autopilot cache rekey
  <episode.yaml>` carries legacy whole-file-sha entries onto the new
  fingerprints without re-running, but **only** when the old record's sha still
  equals the current profile file's sha — otherwise the stage reports
  `settings-changed` and stays a miss, so rekey can never mark a changed setting
  cached. **(3) A changed source fingerprint migrates instead of discarding**:
  `plan.migrate_plan` carries every item and split onto the new source when the
  durations match within 1 ms (each item stamped `provenance:
  migrated_from:<old sha>`, a channel/sample-rate change reported as
  `format_changed`), run does it automatically before `plan-pauses`, and
  `python -m podcast_autopilot plan migrate <episode.yaml> [--part] [--from
  <revision>] [--revision]` and `POST .../editor/migrate` do it by hand
  (revision-guarded, 409 on a mismatch, no-op when the sha is unchanged);
  `autopilot.migrate_ai_evidence` and `plan migrate-evidence` move the
  `ai-suggestions/` and `editorial/` archives and their `runs/` onto the new
  fingerprint so suggestions, reviewer votes and editorial marks follow the plan
  (old files kept, an existing file never overwritten). **(4) `clean` is
  deterministic**: two independent renders produce identical bytes on both the
  `noisereduce` and `afftdn` paths, which is what makes (3) a safety net rather
  than a daily step. Adversarial review (`ops/reports/2026-09-14-review-part-f.md`)
  caught three high-severity defects before commit, all fixed
  (`ops/reports/2026-09-14-fix-part-f.md`): a retained carved `keep` (from a
  human split) was treated as a conflict rather than carved, so the merged plan
  failed its own audit and every replan of such a part jammed; `cache rekey`
  had no proof the settings were unchanged and would happily mark a
  genuinely-stale stage cached; and the filler/repeat merge rebuilt items from
  scratch, silently reverting a human's mute back to a cut. EP5 was then
  recovered for real: `cache rekey` moved all 10 entries (clean 449 s and
  transcribe 771 s never re-spent), `plan migrate --from c1f41e22` brought 64
  items back (38 `ai-*`, 3 `manual-*`, 10 pause, 10 repeat, 3 filler), evidence
  migration restored 40 AI suggestions and 137 editorial marks, the split was
  re-added, and the run re-ran only `audit` 0.77 s / `apply` 139.48 s /
  `assemble` 314.11 s (~7.6 min, not the 20 min of a full re-run) to produce
  EP09 1964.1 s (32:44) and EP10 1992.6 s (33:13). Limits: the editor's
  **Versions** tab still has no "migrate this revision" entry, so a saved
  version from an older source sha can only be recovered from the CLI or the
  endpoint; the equal-length check is duration plus a `format_changed` flag, not
  a real timeline-alignment test, so a re-render that shifted the audio while
  keeping its length would migrate silently; `plan migrate-evidence` moves only
  the newest archive family whose recorded `source_hash` matches, so a part with
  several AI runs against the same old sha leaves the older `latest` files
  behind (the `runs/` directory is copied whole); EP5's `plan-pauses`→`apply`
  still need one more ~7.6 min run before that part is fully cached again, which
  was not done; `protection.carry_protections` and `run_part(profile_sha=...)`
  are now dead parameters kept for their callers and tests; and `--dry-run`
  still overwrites `RUN_REPORT.dry-run.md`, a preview file rather than a
  deliverable. pytest 1117 (1053 before), 1 skipped.
- `0dcee05` feat(split): a new removal absorbs the enabled cuts it covers, and
  one recording can be published as several episodes. `plan.absorb_for_cut` is
  the one rule behind both `POST .../plan/cuts` and the editor: an enabled `cut`
  wholly inside the new range is removed and its id appended to the new item's
  `reason` as `absorbs: <ids>`, a partly overlapping one is trimmed to the piece
  outside the range, a remnant shorter than 10 ms is absorbed instead of left as
  a sliver, and a `filler`/`repeat` proposal whose audio the range covers is
  dropped and named in `dropped_proposals` (the audit requires every proposal to
  sit inside a keep span whether or not it is enabled). Enabled `protect` is
  still refused as `protected`, a `fade` still as `overlap`, and a
  `mode: "mute"` never absorbs anything, so it is still refused over any `cut`,
  enabled or not; the refused path leaves every item untouched so `audit_plan`
  stays the single gate. AI candidates never absorb: `routes._audit_candidates`
  and `autopilot._merge_ai_suggestions` share the non-absorbing carve, so the
  queue never offers a suggestion the autopilot would silently drop.
  `EditPlan.splits` adds `{id, at, title, episode}` boundaries in **source**
  time, omitted from the document when empty so a pre-Part-E plan round-trips
  byte-identically; `audit.split_errors` gates strictly increasing order, the
  30 s minimum gap (`audit.MIN_SPLIT_GAP_S`), `(0, duration)`, unique ids, a
  boundary inside an enabled cut/mute or protected region, and a unique episode
  number (no split may claim another split's number or the manifest's own, since
  both episodes would be written to the same `ep<NN>.mp3`). The part receipt
  gains a `segments` map (`source_start/source_end/output_start/output_end`, one
  row per kept span, additive and omitted when a caller renders without it), and
  `apply.output_time_for_source` maps a source time into the render, snapping a
  split inside a removed span forward to the next kept sample.
  `run.render_episode_splits` cuts each episode's range out of the
  already-rendered part WAVs (sample-accurate `atrim`, 5 ms edge fades) and
  assembles each one separately into `out/<id>/ep<NN>/ep<NN>.mp3` with its own
  receipt, `chapters.json` and ID3 tags; chapters are re-based per episode and a
  chapter at exactly the split point starts the new one. `apply` still writes
  exactly one `<part>.edited.wav` per part, byte-identical with and without
  splits; the `assemble` cache key mixes in the splits only when one exists, and
  the `apply` key projects them out, so no existing render is invalidated on
  upgrade. `RUN_REPORT.md` gains an `### Episodes (N)` table, the deliverables
  response gains `episodes: [{episode, title, mp3, receipt, chapters_json,
  duration}]` with `final_mp3` still pointing at the first episode, and
  `python -m podcast_autopilot splits <episode.yaml> [--part] --at <timecode>
  --title --episode` / `--list` adds and lists boundaries through the same audit
  and `save_plan_with_history`. Limits: **every episode gets the manifest's
  intro/outro/BGM**, which is right for a serialized recording and wrong for one
  continuous programme, and there is no per-episode override; chapter filing
  assumes manifest chapter times are on the finished export's timeline
  (`intro + parts + 0.5 s room tone between parts + outro`) and shifts the
  selection window by the intro duration plus `assemble.ROOM_TONE_GAP_S` per
  preceding part boundary, so a manifest that timed its chapters some other way
  files them in the wrong episode; a cut split inside an older cut leaves two
  remnants whose ids are the original plus the first free `<id>-b`, `-b2`, ...,
  which is a naming convention, not a stable identity; and a part with splits
  but no segment map is refused (`re-run the part's apply stage (--force)`)
  rather than guessed at. A stale `ep<NN>` directory left behind by a renumbering
  is not pruned. pytest 1053 (1032 before), 1 skipped.
- `1cd54f7` feat(editor): the workspace draws episodes and absorbs cuts.
  `draft.absorbCut` applies the same absorption rule client-side, so the status
  line reports how many smaller cuts a removal took with it and one Undo brings
  the removal and every cut it swallowed back together; the refusals for
  protected audio, a fade and a mute are unchanged. `History` now carries
  `{items, splits}` in one stack, so `change`/`undo`/`redo`, the dirty rule, the
  tab draft, the project backup and the navigation guard cover splits with the
  logic they already had. A new **Episodes** inspector tab between Edits and AI
  lists one row per episode (number, title, source range, edited length),
  **Add split at playhead**, inline number/title committed on blur or Enter,
  **Remove split** and click-to-seek; a number another episode already carries,
  the manifest's own included, is refused where it is typed. A split the plan
  left unnumbered reads as one past the episode before it, so the browser never
  shows a blank number, and a split on a cut's first sample is refused in the
  browser exactly as the server refuses it. The editorial structure rows gained
  **Split here**, splits draw as a white dashed rule with the episode number on
  the minimap and detail timeline and as a titled rule in the transcript, and the
  Deliverables page lists one row per episode. Limits: the persisted undo stack
  stays item-only (the server's `DraftHistory` model validates
  `list[list[PlanItem]]`), so undo across a reload walks the items with the
  draft's current splits attached rather than a per-step split list; the Episodes
  tab computes each episode's edited length from the draft rather than from the
  receipt's segment map; and the ids of carved pieces still differ between the
  browser (`<id>-<newid>-a`) and the server (`<id>-a`), which nothing reads but
  which means id uniqueness is enforced only by `audit_plan`'s duplicate-item-id
  check on save. vitest 486 (444 before), Playwright 10 (8 before), `tsc -b`
  clean, `eslint` 0 errors, `impeccable detect` clean.
- `(docs commit)` docs: `docs/PART-E-SPEC.md`, the contract both lanes were built
  against, plus the absorption table and the **Episode Splitting** section in
  `docs/API.md` (plan splits, draft splits, the receipt segment map, rendering
  and the CLI), the absorption and **Episodes** sections in
  `docs/AUDIO-EDITOR.md`, this README's editor and split sections, and the
  Part E rows in `docs/PRO-EDITOR-ROADMAP.md`. Deliberate deviations from the
  spec are written down where they landed: a `filler`/`repeat` proposal inside a
  new removal is **dropped**, not disabled (the audit cannot accept a proposal
  outside every keep span), and AI suggestions never absorb.
  **Not verified on a real show yet**: the lead's end-to-end check on EP5 (a
  two-episode split assembled for real) is still running, and no listening pass
  has been done on a split export, so no quality claim is made here. Evidence so
  far is the test suite only.
- `5e9fe26` feat(quality): an `auto` autopilot decision must now also *sound*
  right. Before the mode gate the engine runs the splice engine **once** over
  the whole candidate plan (every candidate that cleared the tiering rules,
  enabled together in the mode it would be enabled in) and demotes a candidate
  to `review` with the rule `join quality: <reason>` when the predicted join
  cuts inside a phrase (speech on both sides), was clamped to a neighbouring
  cut, leaves no pause at all on a non-filler cut, leaves a filler pause above
  `gap_max_ms` that the word guard or a protected region blocked from being
  trimmed, or could not be analysed at all. The guard only ever demotes, never
  touches a human's own edit, and every decision it looked at carries a `join`
  summary (`refined`, `gap_ms`, `gap_source`, `crossfade_ms`,
  `predicted_flags`). `autopilot.join_guard: true` by default;
  `splice.enabled: false` stamps `join guard off` instead.
  Profiles gain `loudness.preset: podcast|spotify|apple|youtube|ebu|custom`
  (`podcast` -16 LUFS / -1.5 dBTP by default), resolved into the one pair of
  numbers `clean`, `assemble`, `plan.render` and the QC targets all read, with
  explicit `loudness_target_*` values still winning; the EBU R128 s1 true-peak
  rule (above -23 LUFS at most -1 dBTP, at or below -24 LUFS at most -2 dBTP)
  only ever tightens and refuses a looser explicit ceiling by name;
  `loudness.dual_mono_compensation` (**off by default, opt-in**) lowers a mono
  output's integrated target by 3 LU, the Auphonic convention, and receipts
  record `preset` / `target_i_effective` / `dual_mono_compensated`;
  `GET /api/loudness/presets` publishes the table.
  `GET .../parts/{part}/loudness?variant=source|edited` parses one
  `ebur128=peak=true` pass into at most 2000 momentary/short-term/integrated/
  true-peak points, cached per file sha. `splice.analyze_joins` now clusters
  windows within 4 s into one decode (200 synthetic cuts on a 60 minute file in
  under 40 decodes), preview jobs skip `measure_joins` unless `?measure=true`
  (an export always measures and reports `measured`), and `probe_audio` is
  memoized per (path, size, mtime). Draft backups accept a bounded
  `history: {past, future}` (30 past / 10 future) inside the same
  content-addressed snapshot. Limits: the true-peak ceiling QC compares against
  is now the profile's ceiling rather than a hardcoded -1.0 dBTP, so a part on
  the `podcast` preset is judged at -1.5; with dual-mono compensation switched
  on, a newly written `plan.json` records the compensated target (-19) for a
  mono source, where an older file recorded -16; the guard still pays a full
  analysis pass under `autopilot.mode: review` even though every decision is
  demoted anyway (the spec puts the guard before the mode gate); and
  `docs/PART-D-SPEC.md:21` still describes the filler rule as "room tone
  insertion > `gap_max_ms`", a state `analyze_joins` cannot emit, while the
  shipped rule reads the leftover `natural` pause instead, so the spec owes a
  one-line amendment. pytest 968 (883 before), 1 skipped: the loudness-meter
  symlink-refusal test needs a symlink privilege this machine's account does
  not have.
- `a937e01` feat(editor): undo survives the session. The in-memory stack holds
  200 steps instead of 100, and the newest 30 undo plus 10 redo steps travel
  with the draft into both the tab-local recovery draft and the project draft
  backup, so **Restore draft** and **Load into draft** bring the stack back
  after a reload, a restarted server or a different browser; a draft that would
  break the 4 MB cap is stored without its stack rather than not stored at all.
  Every **Edits** row gains **Revert**, which restores that row's saved state
  (enabled, mode, gain, fades, splice overrides) as one undoable change and is
  refused when it would re-enable a cut inside protected audio. The QC tab gains
  a **Loudness** section: short-term and momentary loudness over time on a flat
  canvas chart with the target rule, its +/-2 LU band and red ticks for
  true-peak overshoots, a four-cell mono stat row (integrated, LRA, max true
  peak, delta from target) and click-to-seek; it is measured on demand only,
  never on mount and never alongside a QC check. The status bar shows a running
  render as `Rendering <part> NN%` with **Stop render**, so a render is visible
  and stoppable away from the Preview tab, and the SSE stage lists gain
  `plan-repeats`, `autopilot` and `render`. Limits: a chart measured on the
  export does not seek, because the exported timeline is the source minus every
  applied cut; a project snapshot now carries up to 30 past and 10 future item
  arrays, so the per-part backup budget (1000 snapshots / 256 MB) is spent about
  an order of magnitude faster; and no unit test asserts that `App.tsx` wires
  `subscribeActiveRender` into the status bar, which stays covered only by the
  Playwright queue scenario. vitest 438 (387 before), Playwright 8/8.
- `(docs commit)` docs: `docs/PART-D-SPEC.md`, the contract both lanes were built
  against; `docs/API.md` gains `GET /api/loudness/presets`, the loudness-meter
  endpoint, the splice-guard reason table and the note that a guarded `join` is
  a prediction of the *candidate set* rather than a promise about the export;
  `docs/AUDIO-QC.md` explains which target the numbers are compared against when
  a `voice_chain` pair overrides the delivery pair; `docs/AUDIO-EDITOR.md` gains
  the cross-session undo, Revert, loudness-graph and status-bar render sections;
  `profiles/default.example.yaml` documents the `loudness:` block and
  `autopilot.join_guard`; and the Part D backend implementation report, both
  lane reviews and both fix reports land under `ops/reports/2026-09-12-*` (the
  frontend lane never filed an implementation report). README and
  `docs/PRO-EDITOR-ROADMAP.md` updated to match.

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
