# Professional podcast editor: architecture and delivery gates

Status: active implementation, not complete. Date: 2026-09-14 (was 2026-09-13).
Tree at the time of writing: `feat/dashboard` HEAD 1899d91, pytest 1117 passed /
1 skipped, vitest 486 passed, Playwright
`editor.e2e.ts` 10/10, `tsc -b` clean (Part F for 1117; Part E for 1053 / 486 /
10; Part D for
968 / 438 / 8; Part C for
883 / 387 / 8; afba1fe for pytest 805 and bc415a6 for vitest 360 and 7/7 before
it; earlier baseline in ops/reports/2026-09-10-lead-notes.md). The one skip is
`tests/test_loudness_meter.py::test_symlinked_part_audio_is_refused`, which
needs a symlink privilege this machine's account does not have.

## Objective

Automatic podcast editing with optional full automation, independently reviewed
through Claude, Codex and Antigravity CLIs, with precise human curation in a
single compact editor. Automatic acceptance is a configurable policy, not a
promise that models can guarantee editorial quality. Preserve original media.

## Reference evidence

- [Ardour](https://ardour.org/features.html): non-destructive editing, persistent
  undo and automation. Adopt project-backed history and editable processing.
- [Audacity effects](https://www.audacityteam.org/manual/effects/): distinguish
  destructive processing from adjustable real-time effects. Keep source,
  processing decisions and export separate.
- [BBC audiowaveform](https://github.com/bbc/audiowaveform): reusable waveform data
  generation. Retain truthful per-channel, resolution-aware waveforms; evaluate
  disk-backed peak pyramids for long recordings rather than repeated decoding.
- [Claude headless](https://code.claude.com/docs/en/headless) and
  [Antigravity headless](https://www.antigravity.google/docs/cli/headless/): build
  explicit adapters with validated structured output and timeouts. Verify actual
  installed CLI contracts, including Codex, before enabling them.

## Architecture decision

Keep the existing React editor, FastAPI orchestration and FFmpeg renderer. A
rewrite would discard working selection, recovery and audit behavior. Move
durable decisions to project storage and isolate external inference behind
adapters. Models propose/review decisions, never execute arbitrary instructions
from transcripts or directly overwrite media/plans. User-configured commands
remain trusted configuration, never model-generated shell strings.

Alternatives: browser-only persistence cannot recover across devices; autonomous
coding agents modifying plans bypass validation; a full desktop DAW rewrite
expands deployment risk before resolving current workflow defects.

## Delivery sequence and completion evidence

| Area | Required behavior | Evidence gate | Current status |
|---|---|---|---|
| Audio foundation | Preserve mono/stereo through cleanup; per-channel waveforms; verified loudness/true peak | Actual stereo fixtures with distinct signals and no cross-channel mixing, mono regression, export inspection | Cleanup: 8 tests pass, including all denoiser paths; old cached audio unchanged. `clean` is now shown deterministic (two independent renders, identical bytes, both denoiser paths, one ffmpeg build), and a plan whose source fingerprint did change is migrated rather than rebuilt — exercised end to end on EP5, whose mono-to-stereo re-clean was migrated with all 64 items and its AI evidence (Part F, `1899d91`) |
| Durable project | Server-side proposals, decisions, autosaved draft revisions, restore/version browser, conflict handling | Restart/browser change/crash recovery and concurrent-write tests | Proposal archives, saved-version browser, immutable project draft snapshots implemented; restart/deduplication/source/revision checks tested. Part D put a bounded undo stack (newest 30 past / 10 future item arrays) inside the same content-addressed draft snapshot, so undo survives a reload, a restarted server and a browser change; the stack is dropped rather than the draft when the 4 MB cap would break. Suggestion dismissals remain browser-local, and the stored stack is bounded, not the full history. The pipeline no longer discards human decisions either (Part F, `1899d91`): `plan-pauses` archives the previous `plan.json` to `editor-history/` and then merges the fresh pause cuts into it (`plan.merge_replan`), so manual/AI cuts, enabled and disabled proposals, protections, per-item mode/gain/fade/splice, splits and the human render settings survive a re-run; a colliding pause cut is dropped and counted, and a merge that fails `audit_plan` fails the stage with `plan.json` untouched. A re-cleaned source with a new fingerprint is **migrated** (`plan.migrate_plan`, durations within 1 ms, items stamped `provenance: migrated_from:<sha>`) together with its `ai-suggestions/` and `editorial/` archives (`autopilot.migrate_ai_evidence`), automatically in `run` and by hand through `plan migrate` / `plan migrate-evidence` / `POST .../editor/migrate`, instead of being rebuilt |
| Manual editing | Trim/split/ripple delete, restore saved cuts, gain/fades, per-channel audition, transcript seeking, region protection | Interaction tests + actual rendered sample/duration comparisons | Cut revision/recovery, source-channel audition and no-cut protected regions implemented. Clip gain (-12..+12 dB) and fade in/out with tri/qsin/esin/log/hsin curves now actually render: derived keeps inherit the covering keep's gain/fade, fade-in applies to the first carved fragment and fade-out to the last, and gain on a `cut` item is documented as not rendered (e5f6377; real-ffmpeg check: -6 dB lowers output RMS by 6.0 +/- 0.5 dB, `tests/test_apply_gain_fades.py`). Transcript is word-level: click seeks, drag or shift-click selects a word range into the shared selection, so a transcript selection can be cut with the existing cut action (3050821). Undo/redo holds 200 changes in memory and its newest 30/10 steps ride along with the draft backup (Part D), so it survives a reload; dismissals stay browser-local. Each **Edits** row also has **Revert**, restoring that row's saved enabled/mode/gain/fades/splice state as one undoable change, refused when it would re-enable a cut inside protected audio. A new removal now **absorbs** the cuts it covers (Part E1, `plan.absorb_for_cut` server-side and `draft.absorbCut` in the browser, one rule): an enabled `cut` wholly inside the range is removed and its id appended to the new item's `reason` as `absorbs: <ids>`, a partly overlapping one is trimmed to the piece outside, a remnant under 10 ms is absorbed instead, a covered `filler`/`repeat` proposal is dropped and named (the audit refuses a proposal outside every keep span, enabled or not), and one Undo takes the whole thing back. Enabled `protect` is still refused as `protected`, a `fade` as `overlap`, and a `mute` absorbs nothing, so it is refused over any cut; `audit_plan` stays the gate and also rejects duplicate item ids. AI candidates use the non-absorbing carve, so the queue never offers a suggestion the autopilot would drop (`tests/test_absorb_cuts.py`, endpoint parity in `tests/test_server.py`, `web/test/editor-draft.test.ts`) |
| Episode splitting | One recording edited once and published as several episodes: boundaries in source time, per-episode MP3, chapters, receipt and tags | Split validation, source-to-edited mapping, per-episode durations against a real render, chapters filed in the right episode, cache-key and round-trip tests | **done (Part E2)**. `EditPlan.splits` carries `{id, at, title, episode}` in source time, omitted from the document when empty so a pre-Part-E plan round-trips byte-identically; `audit.split_errors` gates strictly increasing order, the 30 s minimum gap, `(0, duration)`, unique ids, a boundary inside an enabled cut/mute or protect, and a unique episode number (another split's or the manifest's own, since both would write the same `ep<NN>.mp3`). The part receipt records a `segments` map and `apply.output_time_for_source` maps source to edited time, snapping a split inside a removed span forward to the next kept sample. `run.render_episode_splits` cuts each range out of the already-rendered part WAVs (`atrim`, 5 ms edge fades) and assembles each into `out/<id>/ep<NN>/ep<NN>.mp3` with its own receipt, `chapters.json` and ID3 tags; chapters are re-based per episode. Surfaces: **Episodes** inspector tab, **Split here** on editorial structure rows, dashed episode rules on the minimap/timeline/transcript, one deliverables row per episode, `RUN_REPORT.md`'s `### Episodes (N)` table, and CLI `splits ... --at/--title/--episode` and `--list`. Evidence: `tests/test_splits.py` + `tests/test_absorb_cuts.py` 51 cases inside pytest 1053 (byte-identical render with and without splits, two episodes assembled for real within 50 ms of their edited-time ranges, a chapter filed across a real 10 s intro, an older plan loading with `splits: []`, the assemble cache key moving with a split, the apply key not), `web/test/episodes-panel.test.tsx` inside vitest 486, and a Playwright split scenario inside 10/10. Not done: no real show has been split, listened to and published (the lead's EP5 two-episode check was still running when this was written), so nothing here carries a quality claim |
| AI CLI adapters | Claude, Codex, Antigravity health/config/auth diagnostics; bounded structured execution; provenance | Synthetic transcript smoke test for every installed provider, malformed/error/timeout tests | Built-in launchers and ai-check implemented; immutable run evidence and read-only history API added; Claude synthetic round-trip passes; model/vendor identity, Codex/Antigravity runtime and Windows isolation unverified |
| Cross-checking | Independent review, agreement/disagreement display, abstention/failure distinct from approval | Seeded ambiguous edits, failed provider, contradictory reviewer tests | Optional three-label CLI review path, persisted votes and editor display implemented; synthetic unit tests pass; real providers unverified (ADR-001) |
| Autopilot | Analysis -> proposed edit plan -> independent review -> policy/audit -> optional auto-apply -> QC | End-to-end fixtures plus curated real-episode evaluation; uncertain edits go to human queue | Policy engine `src/podcast_autopilot/autopilot.py` tiers pause/filler/repeat/AI candidates into `auto` / `review` / `rejected` under protected regions, `audit_plan`, the profile removal budget and a mode gate; contract in docs/AUTOPILOT-SPEC.md (763219b). Profile `autopilot:` block defaults to mode `review`, which enables nothing. Surfaces: CLI `autopilot <episode.yaml> [--part] [--ai]`, run stage between `plan-repeats` and `audit` (archived AI votes only), `POST/GET .../editor/autopilot`, Queue tab in the editor. 31 engine cases in `tests/test_autopilot.py` plus endpoint/stage/CLI cases inside pytest 580. Not done: mode `full` auto-enables an AI cut only on unanimous Claude/Codex/Antigravity approval, and those three providers are still built-in launchers with no qualification run against real CLIs (ADR-001), so `full` has never been exercised end to end; no measured accuracy exists (see benchmark row). Editorial pass added as a second candidate source (afba1fe, `src/podcast_autopilot/ai_editorial.py`): a configured CLI reads the whole transcript and returns typed marks; `cut` and `tighten` become audited candidates carrying `origin: "editorial"` and the mark's severity through the same three-reviewer pass and the same tiers (severity is reported, never an input to a tiering rule), `keep` becomes a disabled `protect` proposal, `chapter`/`flag`/`structure`/`summary` are stored only. On demand only, no new `run` stage. Live contract checks were synthetic: claude 6 s, antigravity 54 s, codex blocked by an exhausted ChatGPT usage limit until 2026-09-15 (afba1fe). Splice-quality guard added (Part D): with `autopilot.join_guard: true` (default) the engine runs the splice engine **once** over the whole surviving candidate set before the mode gate and demotes a candidate to `review` with `join quality: <reason>` when the predicted join cuts inside a phrase (no silence within the window on either side), was clamped to a neighbouring cut, leaves no pause at all on a non-filler cut, leaves a filler pause above `gap_max_ms` that the word guard or a protected region blocked from being trimmed, or could not be analysed. The guard only demotes, never promotes and never touches an edit a human enabled; every decision it looked at carries a `join` prediction (`refined`, `gap_ms`, `gap_source`, `crossfade_ms`, `predicted_flags`), and `splice.enabled: false` stamps `join guard off` instead. The prediction is of the candidate set, not of one edit in isolation, so the export's join can differ (documented in docs/API.md) |
| Rendering | Selected-splice A/B audition, asynchronous preview/export, progress and cancellation | Cancellation cleans temporary files; export matches preview | Selected-splice A/B audition implemented (b0422bf), with `Shift+A` / `Shift+B` shortcuts in the workspace (3050821). Asynchronous cancellable preview/export is **done (Part C)**: `POST .../editor/preview` with `Prefer: respond-async` and the new `POST .../editor/export` return a `kind: "render"` job carrying 0..1 progress over the existing SSE, a cancel kills the ffmpeg process tree and deletes only that job's own partial, the newest 3 previews per part are kept, and an export renders `<part>.edited.wav`, its receipt and the join scores through the same `run.render_part_export` the pipeline `apply` stage uses (no `assemble`). Render jobs no longer reserve the editor. Verified on the real EP5: the async preview was accepted with `202` and reported progress, a `PUT` to the editor *during* that render still returned `200`, and a cancel left no half-finished file behind; the export job finished in 49 s with QC on the edited file compliant at -16.5 LUFS / -2.1 dBTP, the render receipt reading `current`, and 14 joins scored (one flagged for a click). `splice-preview` request bounds and `mode`/curve validation carry open LOW findings (audit L1/L2/L6/L7). Splice engine landed (df519b2, `src/podcast_autopilot/splice.py`): every approved cut is refined at render time (snap to silence and a zero crossing under a transcript word guard, one breath, gap retargeting with room tone, per-join crossfade), protected regions and the audit removal budget cap every extension, plans with no silence structure render byte-identically, real EP5 plan 14 joins in 1.2 s; `POST .../editor/joins` and the refined `splice-preview` make the audition equal the export, and the inspector Join strip exposes gap/crossfade/Snap overrides (b2cd584). Adversarial review findings F1-F3 (room tone longer than the measured window, preview budget mismatch, colliding refinements) were fixed before commit |
| Audio QC | LUFS/true peak, clipping, channel/duration integrity, joins and silence checks; explicit report | Deliberately defective fixtures trigger correct failures | On-demand report over source or export: integrated loudness, true peak, sample peak, RMS, clipped samples, DC offset and silence spans, plus export freshness read from the render receipt (`qc.py`, `pcm_qc.py`, `export_freshness.py`, docs/AUDIO-QC.md); QC tab in the editor renders it and never auto-fetches (3050821, `web/test/qc-panel.test.tsx` inside vitest 267). Episode receipts serialize non-finite loudness as null and are written atomically (e5f6377). Join quality is now measured on the rendered file and recorded in the receipt: level jump, click, speech at the boundary, gap too short, a 0..1 score per join, a `Joins` line in `RUN_REPORT.md`, CLI `joins`, `GET .../parts/{part}/joins` and a listen-first Joins section in the QC tab (df519b2, b2cd584). Loudness meter added (Part D): `GET .../parts/{part}/loudness?variant=source|edited` parses one `ebur128=peak=true` pass into at most 2000 points (momentary 400 ms, short-term 3 s, running integrated, per-window true peak) plus the final integrated / LRA / true peak, cached per (file sha, variant) and invalidated by sha; the QC tab draws it on demand with the target rule, its +/-2 LU band, red ticks for true-peak overshoots, a four-cell stat row and click-to-seek on a source-measured chart (`src/podcast_autopilot/loudness.py`, `web/src/editor/LoudnessChart.tsx`). Per-platform presets published (Part D): `loudness.preset: podcast|spotify|apple|youtube|ebu|custom` resolves into the one pair `clean`, `assemble`, `plan.render` and the QC targets all read, the EBU R128 s1 true-peak rule only ever tightens, and `GET /api/loudness/presets` serves the table. Dual-mono compensation exists as `loudness.dual_mono_compensation`, **off by default (opt-in)**: enabled, a mono *output* targets 3 LU lower (Auphonic convention) and receipts record `target_i_effective` / `dual_mono_compensated`. It stays off by default because platforms measure the delivered file, so most shows do not need it. Not done: no real episode has been listened to against the meter, and the QC true-peak ceiling is now the profile's (so -1.5 under `podcast`) rather than the old hardcoded -1.0 |
| Professional workspace | One editor; waveform-led compact transport, contextual inspector, accessible shortcuts and mobile layout | Desktop/mobile screenshots + keyboard/error-state tests | One-screen workspace shipped (3050821): header, transport, overview minimap with cut/protect ticks, detail waveform, one selection row, contextual gain/fade row, transcript left and tabbed inspector right (Queue / Edits / AI / Versions / QC / Preview, tab persisted in `sessionStorage`). Keyboard `[` / `]` set the selection at the playhead, `Shift+A` / `Shift+B` audition. All five locales. Evidence: vitest 267, Playwright 6/6, `tsc -b` clean. Remaining: header still two rows and the native `<audio controls>` widget is still in the transport (lead notes visual polish); e2e does not cover audition buttons, inspector gain/fade or the curve select |
| Evaluation corpus | Human-scored real-episode corpus measuring unnecessary cuts and missed edits | `podcast-autopilot benchmark` passes on a corpus with real candidate plans | **Tooling done, corpus pending human decisions (Part C)**. `python -m podcast_autopilot corpus export <episode.yaml> [--part]` writes one case per part from the human's own saved `plan.json` (enabled cut/filler/repeat spans as `gold_cuts`, enabled protects as `gold_protected`) with every `autopilot.json` decision as a candidate carrying `tier` and `confidence`; only source/plan/transcript digests are copied, never audio or transcript text, and a candidate's label is reduced to a whitelisted detector name so a model's prose cannot leak into the corpus. `benchmark` reports precision/recall for `auto` alone and for `auto+review` and lists the auto false positives by id. `eval_benchmark.py` still refuses to score the gold cuts against themselves, so the bundled corpus **exits 1 by design** (e5f6377, H4). No real episode has been exported and human-scored yet, so no accuracy number may be published |
| Release | Reproducible startup, migrations, no missing endpoints, independent review, documentation | Clean checkout build/test, live smoke checks, different-vendor review | Not complete |

## Reference survey (2026-09-10)

Source: `ops/reports/2026-09-10-pro-editor-references.md` (Descript, Hindenburg PRO,
Adobe Podcast, Auphonic, REAPER, Ardour, auto-editor, Riverside, Podcastle, OSS
silence cutters; every URL fetched first-hand on 2026-09-10 unless marked snippet).
Key rows of its gap table, condensed:

| Market feature | This repo | Note |
|---|---|---|
| Proposals stay disabled until a human enables them | has, stricter than Descript/Riverside | `enabled: false` proposals |
| Protected no-cut regions | has, no market equivalent found | unique in the survey |
| Independent multi-model review with approve/reject/abstain | has, unique in the survey | docs/ADR-001-AI-REVIEWS.md |
| Mute / replace-with-gap instead of cutting | has (Part C) | `PlanItem.mode: "mute"` keeps the span's duration and fills it with room tone (`volume=0` when the file has no quiet window), so the timeline never moves; it is capped by its own audit ceiling instead of the removal budget |
| Splice-quality guard before proposing a cut | has (Part D) | every join is still scored and flagged after render (df519b2, b2cd584), and `autopilot.join_guard` now also predicts each candidate's join before the mode gate and demotes an `auto` candidate to the human queue when it would cut inside a phrase, be clamped to its neighbour, leave no pause, or leave a filler pause it cannot trim |
| Gap shortening to a target length instead of removal | has | render-time `gap_target_ms` retargeting (df519b2) and editorial `tighten` marks that remove only the excess beyond `target_ms` (afba1fe); `plan-pauses` itself still removes |
| Cut list / EDL / NLE XML export | partial (Part C) | `GET .../parts/{part}/cutlist?format=json\|edl` gives JSON (requested and refined boundaries) and a 25 fps CMX3600 EDL; no FCPXML / NLE XML |
| Dual-mono loudness compensation (-16 stereo -> -19 mono) | has, opt-in (Part D) | `loudness.dual_mono_compensation`, **off by default**: on, a mono output targets 3 LU lower. Off by default because platforms measure the delivered file |
| Cut colour-coding by origin, human-modified marker | lacks | Auphonic convention |
| Loudness graph (integrated / short / momentary) | has (Part D) | one `ebur128` pass into a cached <=2000-point series, drawn in the QC tab with the target rule, its +/-2 LU band and true-peak overshoot ticks |
| Persistent undo across sessions | partial (Part D) | 200 in-memory changes, and the newest 30 undo / 10 redo steps are stored inside the draft snapshot, so undo survives a reload or a browser change; bounded, not unlimited |
| Async cancellable render/preview | has (Part C) | background render jobs with progress and cancel for both preview and export |

Recommendations from the same report, in its priority order (size, one-line reason):

1. Mute / replace-with-gap for filler and repeat items (S) — **done** (Part C): `PlanItem.mode: "cut" | "mute"` on cut/filler/repeat items; a mute keeps the span's duration and replaces its audio with looped room tone faded 5 ms in and out, removes no time, is charged against its own audit ceiling rather than the removal budget, is still refused over an enabled `protect`, and is offered in the inspector, the Edits list, the transcript and the Queue. `autopilot.filler_mode` picks the mode for auto-enabled filler and repeat proposals.
2. Splice-quality guard before a cut is proposed (M) — **done** (Part D): `autopilot.join_guard` (default `true`) runs the splice engine once over the whole surviving candidate set before the mode gate and demotes an `auto` candidate to `review` with `join quality: <reason>` when the predicted join cuts inside a phrase, was clamped to a neighbouring cut, leaves no pause on a non-filler cut, leaves a filler pause above `gap_max_ms` that the word guard or a protected region blocked from being trimmed, or could not be analysed at all. It only ever demotes and never touches an edit a human enabled; the `join` it records is a prediction of the candidate set, not a promise about the export. The post-render `measure_joins` scoring (df519b2, b2cd584) is unchanged and still what a human listens against.
3. Publish loudness presets and an auto true-peak rule (S) — **done** (Part D): `loudness.preset: podcast|spotify|apple|youtube|ebu|custom` (-16/-1.5, -14/-1, -16/-1, -14/-1, -23/-1, explicit) resolves into the one pair `clean`, `assemble`, `plan.render` and the QC targets read, an explicit `loudness_target_*` still wins, the EBU R128 s1 rule clamps the ceiling to -1 dBTP above -23 LUFS and -2 dBTP at or below -24 LUFS and refuses a looser explicit ceiling by name, and `GET /api/loudness/presets` publishes the table for the UI.
4. Dual-mono loudness compensation (S) — **done, opt-in** (Part D): `loudness.dual_mono_compensation`, **off by default**. Enabled, a mono *output* has its integrated target lowered by 3 LU (-16 -> -19, the Auphonic convention) in `clean`, `assemble`, `plan.render` and the QC targets, and receipts record `preset` / `target_i_effective` / `dual_mono_compensated`. It ships off because platforms measure the file you deliver, so most shows do not need it, and turning it on retargets existing mono exports.
5. Colour-code the edit list by cut origin and mark human-modified machine cuts (S) — makes a long review auditable at a glance.
6. Gap retargeting instead of gap deletion (M) — **done** (df519b2, afba1fe): splice rule 4 trims or pads every join toward `gap_target_ms` inside `gap_min_ms`/`gap_max_ms`, and an editorial `tighten` mark becomes a cut that removes only the silence beyond `target_ms`.
7. Cut-list export, JSON EDL plus FCP XML (M) — **partially done** (Part C): `GET .../parts/{part}/cutlist?format=json|edl` and the two download links in the editor's Preview tab ship JSON (id, kind, mode, requested and refined boundaries, reason) and a 25 fps CMX3600 EDL built from the saved plan. FCPXML is **not** implemented, and the EDL's `M2` mute line is a comment convention rather than a validated motion directive.
8. Server-persisted undo history with per-cut revert (M) — **partially done** (Part D): the newest 30 undo and 10 redo snapshots ride inside the same content-addressed draft snapshot (no new files, same 4 MB cap) and come back with **Restore draft** / **Load into draft**, so undo survives a reload, a restarted server and a browser change; the in-memory stack rose from 100 to 200 changes, and every **Edits** row gained **Revert** for its saved state. It is a bounded stack carried with the draft, not an unlimited server-side history, and a draft that would break the cap is stored without it.
9. Loudness graph panel with target-vs-measured delta (M) — **done** (Part D): `GET .../parts/{part}/loudness` turns one `ebur128=peak=true` pass into a cached <=2000-point series, and the QC tab draws short-term and momentary loudness with the target rule, its +/-2 LU band, red ticks for true-peak overshoots and a four-cell stat row whose last cell is the delta from target. Measured on demand only.
10. Async cancellable preview/render jobs (L) — **done** (Part C): preview and export both run as background `render` jobs with SSE progress and a real cancel, the editor stays writable while one runs, and only one render per part may be in flight. Verified on EP5 (see the Rendering row).

Of these ten, 1, 2, 3, 4, 6, 9 and 10 are done (4 ships opt-in) and 7 and 8 are
partially done (see the annotations above); only 5 (colour-coding the edit list
by cut origin) is not implemented. Numbers quoted from vendors are not
independently verified by us; the report's own "Unverified" list covers
Hindenburg mono auto-adjust, Adobe free/premium tiers, Descript Studio Sound
loudness target and Remove Retakes, Auphonic and Riverside and Podcastle
thresholds, Ardour ripple modes and REAPER Dynamic Split parameter names. Treat
those as leads, not as specifications.

## Known defects queued

From `ops/reports/2026-09-10-audit-b0422bf.md` via
`ops/reports/2026-09-10-lead-notes.md` "Deferred fixes". Still open at HEAD
1899d91 (H3, M5, M7, M8, M10 and the LOW splice-preview findings were verified
fixed in the tree and removed from this list on 2026-09-14):

- M6 `AudioEditorPage.tsx`: `selectedItemId` is never cleared when the selection moves, so an inspector edit can land on an item the user is no longer looking at.
- M4 `docs/AUDIO-EDITOR.md`: the splice-preview API line documents fields that do not exist (`draft`, `cut_start_s`, `render`); the real body is `{revision, cut_id|start+end, pre_roll_s, post_roll_s, mode, crossfade_ms, crossfade_curve, items}`.
- e2e: `web/e2e/editor.e2e.ts` has no coverage of the audition buttons or inspector gain/fade (the crossfade curve select is covered).

Added 2026-09-11 by the splice-engine and editorial lanes (sources:
`ops/reports/2026-09-11-splice-engine-part-b-backend.md` "Unresolved",
`ops/reports/2026-09-11-review-splice-backend.md` F7,
`ops/reports/2026-09-11-review-editorial-backend.md` and
`ops/reports/2026-09-11-fix-editorial-backend.md`):

- ~~Splice analysis costs one ffmpeg decode per join~~ **closed by Part D**: `analyze_joins` clusters windows that overlap or lie within 4 s into a single `decode_pcm_s16le_mono` call, capped at 60 s of PCM at a time and sliced in memory; 200 synthetic cuts on a 60-minute file now analyse in under 40 decodes, and the clustered result is asserted identical to the per-join path. A preview also stopped paying for `measure_joins` unless it asks (`?measure=true`); an export always measures and `GET /jobs/{id}` reports `measured`. `probe_audio` is memoized per (path, size, mtime).
- An editorial `tighten` mark still triggers one whole-file `silencedetect` pass inside the edit lock. The threshold and minimum duration were fixed to `splice.silence_db` and the shortest run that can still yield a cut, but the scan was deliberately left whole-file rather than per-span.
- Editorial candidates are published by **merging** into the shared `ai-suggestions/<fingerprint>.json` archive, and an editorial run adds to its own previous candidates rather than replacing them. Deliberate (deleting a human's in-progress queue is the failure mode the fix pass exists to prevent), but repeated runs accumulate proposals and there is no bulk clear.
- No real episode has been through the editorial pass with a human score. `ai-check --editorial` was exercised against Python fixture CLIs, and the live checks used a three-line synthetic transcript only.
- `codex` could not be checked against the editorial contract at all: its ChatGPT usage limit is exhausted until 2026-09-15, so the three-provider unanimity that autopilot mode `full` requires stays unqualified.
- Operational: a dashboard process started before these commits serves the previous build and does not expose `/joins` or `/editorial`; restart `dashboard.ps1` (port 8766 on this machine) after pulling. `docs/AUDIO-EDITOR.md` carries an earlier note of the same class from 2026-09-08.

Added 2026-09-12 by the Part C lanes (sources:
`ops/reports/2026-09-12-part-c-backend.md` "Unresolved",
`ops/reports/2026-09-12-fix-part-c-backend.md`,
`ops/reports/2026-09-12-fix-part-c-frontend.md` "Deliberately not fixed"):

- The first progress value on a long preview was observed roughly 40 s after the
  `202`, which is long enough to read as a hung render. It was measured while
  pytest was running on the same machine, so it must be re-measured on an idle
  machine before anyone treats it as the job's real latency.
- The EDL `M2` line marking a muted span is a comment-style convention, not a
  validated CMX3600 motion directive; an NLE that parses `M2` strictly may warn.
- A render job re-reads the plan on its own thread. A save that lands in the
  submit-to-thread window makes an **export** fail with a stale-revision message
  rather than exporting the wrong revision (a preview carrying its own `items` is
  unaffected). The behaviour is deliberate; the message is the part that reads as
  a race to the user.
- The evaluation corpus still has no human-scored real case: `corpus export`
  exists and is tested, but nothing has been exported from a finished episode and
  scored, so no accuracy number may be published.
- The cut-list links and **Export part** read the *saved* plan, so with a dirty
  draft they are one save behind what is on screen and nothing in the UI says so.
- Operational, same class as the 2026-09-11 note above: a dashboard process
  started before these commits serves the previous build and answers 404 on
  `.../editor/export` and `.../cutlist`; restart `dashboard.ps1` (port 8766 on
  this machine) after pulling.

Added 2026-09-12 by the Part D lanes (sources:
`ops/reports/2026-09-12-part-d-backend.md` "Notes for the reviewer",
`ops/reports/2026-09-12-review-part-d-backend.md`,
`ops/reports/2026-09-12-fix-part-d-backend.md` "Not fixed, deliberately",
`ops/reports/2026-09-12-review-part-d-frontend.md`,
`ops/reports/2026-09-12-fix-part-d-frontend.md` "Open"; the frontend lane filed
no implementation report):

- `docs/PART-D-SPEC.md:21` still specifies the filler guard rule as "room tone
  insertion > `gap_max_ms`", a state `analyze_joins` cannot emit (the gap is
  clamped into `[gap_min_ms, gap_max_ms]` before it is reported). The shipped
  rule reads the leftover `natural` pause instead, which the word guard or a
  protected region can genuinely leave above the ceiling. The spec owes a
  one-line amendment.
- The guard still runs a full `analyze_joins` pass under `autopilot.mode:
  review`, where every decision is demoted anyway. Cheap to skip, but the spec
  puts the guard before the mode gate, so skipping it would be a contract change.
- `clips.py:306` renders a clip to the top-level delivery pair, not the
  `voice_chain` part pair. Defensible (a clip is its own deliverable) and the one
  remaining `config.loudness_target_i` read outside `assemble`.
- The QC endpoint's default true-peak ceiling is now the profile's ceiling
  (-1.5 dBTP under the `podcast` preset) rather than the old hardcoded -1.0, and
  a newly written `plan.json` records the compensated target for a mono source
  when dual-mono compensation is switched on. Nothing reads those two numbers at
  render time today; they are recorded so a later reader sees what the part was
  targeted at.
- `tests/test_loudness_meter.py::test_symlinked_part_audio_is_refused` skips on
  this machine (no symlink privilege); the refusal itself is exercised through
  the code path shared with the other readers.
  `tests/test_loudness_presets.py::test_wave_fixture_is_mono` is tautological and
  kept only as a fixture guard.
- A project draft snapshot now carries up to 30 past and 10 future item arrays,
  so the per-part backup budget (1000 snapshots / 256 MB, nothing auto-deleted)
  is spent roughly an order of magnitude faster. A backup that would break the
  4 MB cap is retried without the stack: the items are always saved, only
  cross-session undo is given up.
- No unit test asserts that `App.tsx` wires `subscribeActiveRender` into
  `<StatusBar>`; that wiring is covered only by the Playwright queue scenario.
- `editorEs` in the editor message catalogs is dead code (`es` is not a supported
  locale) and the `vite build` chunk-size warning is pre-existing; both were left
  alone by the Part D frontend lane.
- No real episode has been listened to against the loudness meter, and no human
  has scored a guard demotion, so neither carries an accuracy claim.

Added 2026-09-13 by the Part E lanes (sources:
`ops/reports/2026-09-13-part-e-backend.md` and `-frontend.md`,
`ops/reports/2026-09-13-review-part-e-backend.md` and `-frontend.md`,
`ops/reports/2026-09-13-fix-part-e-backend.md` "Deliberately not fixed",
`ops/reports/2026-09-13-fix-part-e-frontend.md` "Low findings" and "Open"):

- Every episode of a split recording gets the manifest's intro, outro and BGM,
  because each range is assembled through `assemble_from_manifest` on its own.
  That is right for a recording serialized into separate episodes and wrong for
  one continuous programme cut into parts, and there is no per-episode override.
- Chapter filing assumes manifest chapter times are on the **finished export's**
  timeline (`intro + parts + 0.5 s room tone between parts + outro`), so
  `run.episode_ranges` / `rebase_chapters` shift the selection window by the
  intro's duration plus `assemble.ROOM_TONE_GAP_S` per preceding part boundary.
  A manifest that timed its chapters on the edited-parts-only timeline files
  them in the wrong episode, and nothing detects which convention was used.
- Carved-piece ids still differ between the browser (`<id>-<newid>-a`) and the
  server (`<id>-a`), and a cut split inside an older cut takes the first free
  `<id>-b`, `-b2`, ... Nothing reads those ids, so the divergence is cosmetic,
  but it means item-id uniqueness is enforced only by `audit_plan`'s
  duplicate-item-id check at save time, not by either carve. Making the two
  schemes identical needs an id-uniqueness pass on both sides.
- `nextEpisodeNumber` is highest + 1 regardless of where the split is inserted,
  so a boundary added before an existing one is numbered out of source order.
  The collision refusal (a number another episode or the manifest already
  carries) removes the harm; renumbering by source order is a behaviour change
  the spec does not ask for.
- The persisted undo stack stays item-only: the server's `DraftHistory` model
  validates `list[list[PlanItem]]`, so undo across a reload walks the items with
  the draft's current splits attached rather than a per-step split list.
  Changing it is a backend-lane model change.
- A stale `out/<id>/ep<NN>/` directory left behind by a renumbering is not
  pruned. Deleting rendered MP3s has no undo and would have to decide about a
  directory a human put there; the symptom is an orphan nobody links to. Needs a
  deliberate policy (prune, or list orphans in `RUN_REPORT.md`).
- The Episodes tab computes each episode's edited length from the draft, not
  from the receipt's segment map, so it answers before any render has happened
  and can differ from what the render measured.
- The split-inside-a-protected-region 422 text is exercised only through a
  mocked response (`web/test/editor-api.test.ts`), not against the real endpoint.
- No real show has been split, assembled, listened to and published. The lead's
  EP5 two-episode check was running when this was written; until it lands, Part
  E carries test evidence only and no quality claim.

Added 2026-09-14 by the Part F lane (sources:
`ops/reports/2026-09-13-part-f.md` "遺留",
`ops/reports/2026-09-14-review-part-f.md`,
`ops/reports/2026-09-14-fix-part-f.md` "遺留"; contract in
`docs/PART-F-SPEC.md`):

- The editor's **Versions** tab has no "migrate this revision" entry (review L6,
  `web/**` was outside the lane's ownership). A saved version whose source sha
  no longer matches the current clean WAV can only be recovered through
  `python -m podcast_autopilot plan migrate --from <revision>` or
  `POST .../editor/migrate`, and the browser does not read the `provenance`
  field those write.
- The migration guard is duration (within 1 ms) plus a `format_changed` flag for
  a changed channel count or sample rate (review L7). There is no timeline
  alignment check, so a re-render that shifted the audio while keeping its
  length would migrate every item onto the wrong position silently. An RMS
  envelope correlation was considered and rejected as too expensive to decode
  and too arbitrary to threshold.
- `plan migrate-evidence` moves only the newest `ai-suggestions/` and
  `editorial/` family whose recorded `source_hash` matches the old source, so a
  part with more than one AI run against that sha leaves the older `latest`
  archives behind; the `runs/` directory is copied whole.
- EP5's `plan-pauses` through `apply` stages still need one more run (about
  7.6 min) before that part reads fully `cached` again: the M1/M2/L3 fingerprint
  corrections legitimately invalidated them after the recovery, and the run was
  not repeated.
- `protection.carry_protections` (superseded by `plan.merge_replan`) and
  `run_part(profile_sha=...)` are dead: kept because the dashboard job runner
  and existing tests still pass them, and marked in comments rather than
  removed.
- `run --dry-run` still overwrites `out/<id>/RUN_REPORT.dry-run.md`. It is a
  preview file, not a deliverable, but it means a dry run is not strictly
  read-only on the output tree.
- The determinism evidence for `clean` is two renders of a 3 s synthetic fixture
  against one ffmpeg build (review note on `test_clean_audio_renders_the_same_
  bytes_twice`). It does not cover a changed ffmpeg version, which is the case
  that would turn migration from a safety net into a routine step.

Visual polish queued by the lead from the e2e screenshots: hide the native
`<audio controls>` widget behind a custom play/pause plus mono time (keep the
element, e2e drives `audio.play()`); merge the two header rows into one; replace
the two-line mono shortcut paragraph with `kbd` chips.

## Safety and automation policy

Start with review-required defaults. A future opt-in automatic mode may accept
only edits meeting configured removal limits, protected-region constraints,
independent review requirements and deterministic audio audits. Disagreement,
provider failure, invalid timestamps or low confidence must not count as approval.
Do not promise a numeric automatic-edit success rate until a representative
human-scored evaluation corpus measures unnecessary cuts and missed edits.

Existing cleaned files/plans must not be silently regenerated to adopt stereo:
their fingerprints anchor human decisions. That migration workflow now exists
(Part F, `1899d91`): stage caches are keyed on a per-stage config fingerprint
rather than the whole profile file, `cache rekey` carries legacy entries onto
the new fingerprints only while the profile file's own sha is unchanged
(otherwise `settings-changed`, and the stage re-runs), and a source whose
fingerprint did change is migrated by `plan migrate` — plan, splits and the AI
evidence archives moved onto the new audio, refused unless the durations match
within 1 ms — rather than rebuilt. `clean` is deterministic on both denoiser
paths, so migration is the exception, not a step of every run.

## Operational findings

Local executable discovery finds claude.exe, codex.exe and agy.EXE; that alone
does not prove headless support or authentication. Local `agy --help` confirms
print mode, JSON schema/output and sandbox options; `codex exec --help` confirms
stdin, schema and read-only sandbox options. Only help was invoked: provider
inference, authentication and consensus with real CLIs remain untested, which is
why autopilot mode `full` cannot yet be recommended.

(The earlier note that AGENTS.md pointed at a nonexistent agentboard directory no
longer holds: `C:\Users\a8878\ALL\agentboard\board` exists and is the live board.)

Progress as of 2026-09-12: reference survey, b0422bf audit and its fix commit,
the autopilot policy engine and the one-screen workspace all landed
(e5f6377, 763219b, 3050821); the splice engine (df519b2, b2cd584) and the AI
editorial pass (afba1fe, bc415a6) landed with their contract, review and fix
reports (62b7ffd, 00c14a2); and Part C closed the rendering gate with
asynchronous cancellable preview and export jobs, mute mode, per-span tighten
recovery and cut-list export, verified on the real EP5. Part D then closed four
of the survey's open recommendations in the working tree (uncommitted at the time
of writing): the splice-quality guard inside the autopilot, the loudness preset
table with the EBU R128 s1 true-peak rule and opt-in dual-mono compensation, a
cached loudness meter drawn in the QC tab, and undo that survives a reload, plus
decode clustering and a render row in the status bar. The goal remains active;
this is not an assertion that the professional-editor objective is complete.
Two open gates are unchanged: the evaluation corpus (the tooling now exists, but
no real episode has been exported and human-scored) and real-provider
qualification (codex is still unqualified, see above).

Part E then landed (`1cd54f7`, `0dcee05`, `4ae7d2d`) and Part F (`1899d91`)
closed the data-safety gap it exposed: a pipeline re-run merges into the human's
plan instead of replacing it, stage caches are keyed per stage, and a changed
source is migrated with its AI evidence. Part F is a durability fix, not a new
editorial capability; the two open gates above are untouched by it.
