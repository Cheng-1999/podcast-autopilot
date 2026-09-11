# Professional podcast editor: architecture and delivery gates

Status: active implementation, not complete. Date: 2026-09-12 (was 2026-09-11).
Tree at the time of writing: `feat/dashboard` HEAD f986fa8 plus the Part C work,
pytest 883 passed, vitest 387 passed, Playwright `editor.e2e.ts` 8/8, `tsc -b`
clean (Part C for 883 / 387 / 8; afba1fe for pytest 805 and bc415a6 for vitest
360 and 7/7 before it; earlier baseline in
ops/reports/2026-09-10-lead-notes.md).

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
| Audio foundation | Preserve mono/stereo through cleanup; per-channel waveforms; verified loudness/true peak | Actual stereo fixtures with distinct signals and no cross-channel mixing, mono regression, export inspection | Cleanup: 8 tests pass, including all denoiser paths; old cached audio unchanged; end-to-end export migration unverified |
| Durable project | Server-side proposals, decisions, autosaved draft revisions, restore/version browser, conflict handling | Restart/browser change/crash recovery and concurrent-write tests | Proposal archives, saved-version browser, immutable project draft snapshots implemented; restart/deduplication/source/revision checks tested; full undo stacks and suggestion dismissals remain browser-local |
| Manual editing | Trim/split/ripple delete, restore saved cuts, gain/fades, per-channel audition, transcript seeking, region protection | Interaction tests + actual rendered sample/duration comparisons | Cut revision/recovery, source-channel audition and no-cut protected regions implemented. Clip gain (-12..+12 dB) and fade in/out with tri/qsin/esin/log/hsin curves now actually render: derived keeps inherit the covering keep's gain/fade, fade-in applies to the first carved fragment and fade-out to the last, and gain on a `cut` item is documented as not rendered (e5f6377; real-ffmpeg check: -6 dB lowers output RMS by 6.0 +/- 0.5 dB, `tests/test_apply_gain_fades.py`). Transcript is word-level: click seeks, drag or shift-click selects a word range into the shared selection, so a transcript selection can be cut with the existing cut action (3050821). Undo/redo and dismissals stay browser-local (100-change in-memory stack) |
| AI CLI adapters | Claude, Codex, Antigravity health/config/auth diagnostics; bounded structured execution; provenance | Synthetic transcript smoke test for every installed provider, malformed/error/timeout tests | Built-in launchers and ai-check implemented; immutable run evidence and read-only history API added; Claude synthetic round-trip passes; model/vendor identity, Codex/Antigravity runtime and Windows isolation unverified |
| Cross-checking | Independent review, agreement/disagreement display, abstention/failure distinct from approval | Seeded ambiguous edits, failed provider, contradictory reviewer tests | Optional three-label CLI review path, persisted votes and editor display implemented; synthetic unit tests pass; real providers unverified (ADR-001) |
| Autopilot | Analysis -> proposed edit plan -> independent review -> policy/audit -> optional auto-apply -> QC | End-to-end fixtures plus curated real-episode evaluation; uncertain edits go to human queue | Policy engine `src/podcast_autopilot/autopilot.py` tiers pause/filler/repeat/AI candidates into `auto` / `review` / `rejected` under protected regions, `audit_plan`, the profile removal budget and a mode gate; contract in docs/AUTOPILOT-SPEC.md (763219b). Profile `autopilot:` block defaults to mode `review`, which enables nothing. Surfaces: CLI `autopilot <episode.yaml> [--part] [--ai]`, run stage between `plan-repeats` and `audit` (archived AI votes only), `POST/GET .../editor/autopilot`, Queue tab in the editor. 31 engine cases in `tests/test_autopilot.py` plus endpoint/stage/CLI cases inside pytest 580. Not done: mode `full` auto-enables an AI cut only on unanimous Claude/Codex/Antigravity approval, and those three providers are still built-in launchers with no qualification run against real CLIs (ADR-001), so `full` has never been exercised end to end; no measured accuracy exists (see benchmark row). Editorial pass added as a second candidate source (afba1fe, `src/podcast_autopilot/ai_editorial.py`): a configured CLI reads the whole transcript and returns typed marks; `cut` and `tighten` become audited candidates carrying `origin: "editorial"` and the mark's severity through the same three-reviewer pass and the same tiers (severity is reported, never an input to a tiering rule), `keep` becomes a disabled `protect` proposal, `chapter`/`flag`/`structure`/`summary` are stored only. On demand only, no new `run` stage. Live contract checks were synthetic: claude 6 s, antigravity 54 s, codex blocked by an exhausted ChatGPT usage limit until 2026-09-15 (afba1fe) |
| Rendering | Selected-splice A/B audition, asynchronous preview/export, progress and cancellation | Cancellation cleans temporary files; export matches preview | Selected-splice A/B audition implemented (b0422bf), with `Shift+A` / `Shift+B` shortcuts in the workspace (3050821). Asynchronous cancellable preview/export is **done (Part C)**: `POST .../editor/preview` with `Prefer: respond-async` and the new `POST .../editor/export` return a `kind: "render"` job carrying 0..1 progress over the existing SSE, a cancel kills the ffmpeg process tree and deletes only that job's own partial, the newest 3 previews per part are kept, and an export renders `<part>.edited.wav`, its receipt and the join scores through the same `run.render_part_export` the pipeline `apply` stage uses (no `assemble`). Render jobs no longer reserve the editor. Verified on the real EP5: the async preview was accepted with `202` and reported progress, a `PUT` to the editor *during* that render still returned `200`, and a cancel left no half-finished file behind; the export job finished in 49 s with QC on the edited file compliant at -16.5 LUFS / -2.1 dBTP, the render receipt reading `current`, and 14 joins scored (one flagged for a click). `splice-preview` request bounds and `mode`/curve validation carry open LOW findings (audit L1/L2/L6/L7). Splice engine landed (df519b2, `src/podcast_autopilot/splice.py`): every approved cut is refined at render time (snap to silence and a zero crossing under a transcript word guard, one breath, gap retargeting with room tone, per-join crossfade), protected regions and the audit removal budget cap every extension, plans with no silence structure render byte-identically, real EP5 plan 14 joins in 1.2 s; `POST .../editor/joins` and the refined `splice-preview` make the audition equal the export, and the inspector Join strip exposes gap/crossfade/Snap overrides (b2cd584). Adversarial review findings F1-F3 (room tone longer than the measured window, preview budget mismatch, colliding refinements) were fixed before commit |
| Audio QC | LUFS/true peak, clipping, channel/duration integrity, joins and silence checks; explicit report | Deliberately defective fixtures trigger correct failures | On-demand report over source or export: integrated loudness, true peak, sample peak, RMS, clipped samples, DC offset and silence spans, plus export freshness read from the render receipt (`qc.py`, `pcm_qc.py`, `export_freshness.py`, docs/AUDIO-QC.md); QC tab in the editor renders it and never auto-fetches (3050821, `web/test/qc-panel.test.tsx` inside vitest 267). Episode receipts serialize non-finite loudness as null and are written atomically (e5f6377). Join quality is now measured on the rendered file and recorded in the receipt: level jump, click, speech at the boundary, gap too short, a 0..1 score per join, a `Joins` line in `RUN_REPORT.md`, CLI `joins`, `GET .../parts/{part}/joins` and a listen-first Joins section in the QC tab (df519b2, b2cd584). Not done: loudness graph (integrated / short 3 s / momentary 400 ms), dual-mono compensation, published per-platform preset table |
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
| Splice-quality guard before proposing a cut | partial | every join is scored and flagged after render and surfaced in QC and the Queue (df519b2, b2cd584); nothing yet demotes a candidate *before* it is proposed |
| Gap shortening to a target length instead of removal | has | render-time `gap_target_ms` retargeting (df519b2) and editorial `tighten` marks that remove only the excess beyond `target_ms` (afba1fe); `plan-pauses` itself still removes |
| Cut list / EDL / NLE XML export | partial (Part C) | `GET .../parts/{part}/cutlist?format=json\|edl` gives JSON (requested and refined boundaries) and a 25 fps CMX3600 EDL; no FCPXML / NLE XML |
| Dual-mono loudness compensation (-16 stereo -> -19 mono) | lacks | our parts are often mono |
| Cut colour-coding by origin, human-modified marker | lacks | Auphonic convention |
| Loudness graph (integrated / short / momentary) | lacks | Ardour LAN, REAPER render stats |
| Persistent undo across sessions | partial | 100 in-memory changes; drafts snapshotted |
| Async cancellable render/preview | has (Part C) | background render jobs with progress and cancel for both preview and export |

Recommendations from the same report, in its priority order (size, one-line reason):

1. Mute / replace-with-gap for filler and repeat items (S) — **done** (Part C): `PlanItem.mode: "cut" | "mute"` on cut/filler/repeat items; a mute keeps the span's duration and replaces its audio with looped room tone faded 5 ms in and out, removes no time, is charged against its own audit ceiling rather than the removal budget, is still refused over an enabled `protect`, and is offered in the inspector, the Edits list, the transcript and the Queue. `autopilot.filler_mode` picks the mode for auto-enabled filler and repeat proposals.
2. Splice-quality guard before a cut is proposed (M) — **partially done** (df519b2, b2cd584): `measure_joins` scores every join on the rendered output and flags `level_jump` / `click` / `speech_at_boundary` / `gap_too_short`; the QC tab lists sub-0.6 and flagged joins first and Queue rows show the score. The measurement is post-render, so it informs a human instead of demoting a candidate at proposal time.
3. Publish loudness presets and an auto true-peak rule (S) — -14/-16/-18/-23/-24 LUFS, -1 dBTP above -23 and -2 dBTP at or below -24.
4. Dual-mono loudness compensation (S) — a mono part at -16 LUFS plays 3 LU loud against stereo; Auphonic corrects to -19.
5. Colour-code the edit list by cut origin and mark human-modified machine cuts (S) — makes a long review auditable at a glance.
6. Gap retargeting instead of gap deletion (M) — **done** (df519b2, afba1fe): splice rule 4 trims or pads every join toward `gap_target_ms` inside `gap_min_ms`/`gap_max_ms`, and an editorial `tighten` mark becomes a cut that removes only the silence beyond `target_ms`.
7. Cut-list export, JSON EDL plus FCP XML (M) — **partially done** (Part C): `GET .../parts/{part}/cutlist?format=json|edl` and the two download links in the editor's Preview tab ship JSON (id, kind, mode, requested and refined boundaries, reason) and a 25 fps CMX3600 EDL built from the saved plan. FCPXML is **not** implemented, and the EDL's `M2` mute line is a comment convention rather than a validated motion directive.
8. Server-persisted undo history with per-cut revert (M) — the in-memory stack is the weakest link in the review loop.
9. Loudness graph panel with target-vs-measured delta (M) — show the delta before committing a render.
10. Async cancellable preview/render jobs (L) — **done** (Part C): preview and export both run as background `render` jobs with SSE progress and a real cancel, the editor stays writable while one runs, and only one render per part may be in flight. Verified on EP5 (see the Rendering row).

Of these ten, 1, 6 and 10 are done and 2 and 7 are partially done (see the
annotations above); the other five are not implemented. Numbers quoted from vendors are not
independently verified by us; the report's own "Unverified" list covers
Hindenburg mono auto-adjust, Adobe free/premium tiers, Descript Studio Sound
loudness target and Remove Retakes, Auphonic and Riverside and Podcastle
thresholds, Ardour ripple modes and REAPER Dynamic Split parameter names. Treat
those as leads, not as specifications.

## Known defects queued

From `ops/reports/2026-09-10-audit-b0422bf.md` via
`ops/reports/2026-09-10-lead-notes.md` "Deferred fixes". Open at HEAD 3050821:

- H3 `web/src/editor/AudioEditorPage.tsx`: crossfade curve does not participate in `dirty`, project backup or the navigation guard, so a curve-only change cannot be saved. Fix: include `render` in the draft identity.
- M5 `AudioEditorPage.tsx`: docs promised A/B shortcuts; the workspace added `Shift+A` / `Shift+B` (3050821). Verify the docs match before closing.
- M6 `AudioEditorPage.tsx`: `selectedItemId` is never cleared when the selection moves, so an inspector edit can land on an item the user is no longer looking at.
- M7 `src/podcast_autopilot/server/editor.py`: `SplicePreviewRequest.items` is unbounded; needs `max_length=20000` like `Draft`.
- M8 `src/podcast_autopilot/server/routes.py`: the QC endpoint holds `@exclusive_edit` for the whole scan; drop the lock or shorten it (a hash check before and after already exists).
- M10 `src/podcast_autopilot/plan.py`: `crossfade_curve` is always emitted, so every re-save rewrites `plan.json` bytes and bumps the revision; strip it when `"tri"` or bump the apply stage version deliberately.
- M4 `docs/AUDIO-EDITOR.md`: the splice-preview API line documents fields that do not exist (`draft`, `cut_start_s`, `render`); the real body is `{revision, cut_id|start+end, pre_roll_s, post_roll_s, mode, crossfade_ms, crossfade_curve, items}`.
- e2e: `web/e2e/editor.e2e.ts` has no coverage of the audition buttons, inspector gain/fade or the curve select.
- LOW: splice-preview `mode` is reflected into a response header unvalidated (422 on unknown mode); curve allowlist is missing at the apply boundary; three conflicting pre-roll ranges (UI 0.1-10 step 0.5, docs 0.1-5, server clamp 0.1-10) need unifying to 0.1-5.

Added 2026-09-11 by the splice-engine and editorial lanes (sources:
`ops/reports/2026-09-11-splice-engine-part-b-backend.md` "Unresolved",
`ops/reports/2026-09-11-review-splice-backend.md` F7,
`ops/reports/2026-09-11-review-editorial-backend.md` and
`ops/reports/2026-09-11-fix-editorial-backend.md`):

- Splice analysis costs one ffmpeg decode per join (two when a cut exceeds 4 s), plus one more per join in `measure_joins`. Measured: a 3600 s part with 200 three-second cuts makes 200 decode calls; on Windows process spawn dominates and a 200-cut export is roughly 20 s, above the spec's "a few seconds". Fix: one decode pass reused across `analyze_joins` and `measure_joins`, or clustering neighbouring joins. Deliberately not fixed in df519b2 (latency, not correctness).
- `measure_joins` runs only from the apply stage and the CLI, so the editor's whole-part preview never produces scores; `POST .../editor/preview` still pays the full per-join analysis cost.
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
- A preview also runs `measure_joins`, one short decode per join. Fine today;
  the first thing to make optional if preview latency becomes a complaint.
- The evaluation corpus still has no human-scored real case: `corpus export`
  exists and is tested, but nothing has been exported from a finished episode and
  scored, so no accuracy number may be published.
- The cut-list links and **Export part** read the *saved* plan, so with a dirty
  draft they are one save behind what is on screen and nothing in the UI says so.
- `RENDER_STAGES` / `ALL_JOB_STAGES` exist in `web/src/api/sse.ts` but the
  dashboard StatusBar is still not wired to a render job (needs app-level shared
  state in `App.tsx` / `StatusBar.tsx`).
- Operational, same class as the 2026-09-11 note above: a dashboard process
  started before these commits serves the previous build and answers 404 on
  `.../editor/export` and `.../cutlist`; restart `dashboard.ps1` (port 8766 on
  this machine) after pulling.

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
their fingerprints anchor human decisions. Introduce an explicit versioned
reprocess/migration workflow before invalidating existing cleanup caches.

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
recovery and cut-list export, verified on the real EP5. The goal remains active;
this is not an assertion that the professional-editor objective is complete.
Two open gates are unchanged: the evaluation corpus (the tooling now exists, but
no real episode has been exported and human-scored) and real-provider
qualification (codex is still unqualified, see above).
