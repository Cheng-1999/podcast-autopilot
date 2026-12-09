# Part C: async render jobs, mute mode, tighten recovery, honest benchmark, cut-list export

Status: contract for concurrent implementation. Date: 2026-09-12. Owner: lead session.
Builds on `docs/AUTOPILOT-SPEC.md` and `docs/SPLICE-EDITORIAL-SPEC.md`. HEAD at writing: f986fa8.
Baseline: pytest 827, vitest 360, Playwright 7/7, tsc/eslint(0 errors)/build/impeccable clean.

Reporting, ownership and verification rules are those of the earlier specs: backend lane owns
`src/**`, `tests/**` (Python), `docs/API.md`, `docs/AUDIO-QC.md`, `profiles/*.example.yaml`;
frontend lane owns `web/**` and `docs/AUDIO-EDITOR.md` (Edit-only, not `## API`). Neither
edits the other's files; API shapes come from this document. Never `git commit`.

---

## C1 — Asynchronous, cancellable preview and export jobs

### Problem
`POST .../editor/preview` renders the whole part inside one HTTP request and returns the WAV as a
blob; `Save & apply` re-queues the entire pipeline. A 66-minute part blocks the browser and cannot
be cancelled. Every surveyed product renders asynchronously with progress and cancel.

### Backend
- `JobManager.submit_render(episode_id, part_id, part_dir, config, *, mode: "preview"|"export",
  items: list[PlanItem] | None, render: RenderSettings | None, revision: str) -> Job`, `kind="render"`.
  - `preview`: audit the draft exactly like `editor._candidate`; render with
    `apply.apply_plan_with_joins(..., progress=, should_cancel=)` to
    `out/<ep>/parts/<part>/previews/<job_id>.wav`; keep the newest 3 previews per part, delete
    older ones when a new one completes; never touch `<part>.edited.wav`, plan.json or receipt.
  - `export`: requires the saved plan (409 if `revision` != current plan sha, 422 if audit fails);
    renders `<part>.edited.wav`, writes the receipt (with joins and scores) and measures joins —
    the same code path as the pipeline `apply` stage (factor `run.render_part_export(part_dir,
    plan, clean_wav, config, progress, should_cancel)` and call it from both). Also updates the
    part's `stage_cache.json` apply entry so a later `run` treats the export as cached. Assemble is
    not run; the existing `Save & apply` (full run) remains for the episode MP3.
  - Render jobs do **not** block editor requests: `_episode_busy_locked` must ignore `render`
    jobs for the purpose of `edit_episode` reservations; they still exclude `run`/`clips`/delete
    of the same episode, and a running `run` excludes a render job (409 busy). Only one render job
    per part at a time (409 with the running job id).
  - Progress: `apply_plan_with_joins` accepts `progress: Callable[[float], None] | None` and
    `should_cancel: Callable[[], bool] | None`; it uses `ffmpeg.run_ffmpeg_with_progress` and
    the poll loop checks `should_cancel()` and kills the ffmpeg process tree on cancel
    (`ai_adapters._stop` pattern). Job events: `progress` with `progress` fraction and
    `stage="render"`, `part=<part>`.
  - Cancel: `POST /jobs/{id}/cancel` (existing) → status `cancelled`, partial output file deleted.
  - `GET /jobs/{id}` gains `result` when done: `{"mode", "part", "path" (project-relative),
    "url" (media URL the browser can play with Range), "duration_s", "joins_flagged": n}`.
  - Preview files are served through the existing media endpoint (`/media/.../parts/<part>/previews/<job_id>.wav`)
    with Range support; `_is_safe_segment` rules apply.
- `POST .../editor/preview` stays for compatibility but now returns 202 `{"job_id"}` when the
  header `Prefer: respond-async` is present, and the old synchronous blob otherwise (tests keep
  both). New `POST .../editor/export` body `{revision}` → 202 `{"job_id"}`.
- CLI unchanged (`apply` stage already renders exports).

### Frontend
- Preview tab: `Render edited preview` submits the async job (`Prefer: respond-async`), shows a
  progress bar + percent + `Cancel`; on done loads the preview URL into the player (no blob);
  stale logic unchanged (keyed by items + render); errors/cancel shown in role=status/alert.
- Header: new `Export part` button (enabled when the plan is saved and not dirty) → export job
  with the same progress UI in the Preview tab; on done the QC tab's `Check export` and Joins
  refresh; a status line shows the export time. `Save & apply` keeps its current meaning.
- Job progress uses the existing SSE (`createJobEventSource`) and job polling helpers; add
  `"render"` to `web/src/api/sse.ts` stage lists so the dashboard StatusBar can show it.
- Tests: unit tests for the job progress hook (queued/running/progress/done/cancelled/failed),
  Playwright: mocked 202 + SSE events + `/jobs/{id}` result → player src set, cancel path.

## C2 — Tighten recovery (editorial)

- Replace the whole-file `silencedetect` in the tighten conversion with the splice detector on
  the decoded span ±0.5 s (`splice.silence_runs(pcm, sr, threshold_db)` — factor from
  `splice.py`), using the resolved relative threshold. Convert when the longest silent run
  inside the span is longer than `target_ms`; the cut removes the excess from the run's middle
  outward (keeping `target_ms/2` on each side). The dropped reason names the measured longest
  run: `"longest pause 0.41 s < target 0.50 s"`.
- Structure spans beyond the duration are clamped, not dropped; the mark records `clamped`.
- Marks whose `[start,end]` overlap an existing enabled cut are dropped with reason
  `"overlaps enabled cut <id>"` (today they can produce audit-invalid candidates).
- Tests: synthetic spans with 0/1/2 silent runs; clamp; overlap; replay of the archived EP5
  editorial record (`tests/fixtures/ep5-editorial-marks.json`, marks only, no audio — copy the
  137 marks with start/end/kind/target_ms) must convert at least 45 of the 67 tighten marks
  against a synthetic silence map derived from those spans (document the fixture's provenance).

## C3 — Mute mode (timing-preserving removal)

- `PlanItem.mode: "cut" | "mute" = "cut"` on `cut`/`filler`/`repeat` items (strip default in
  `plan_document`). `mute` keeps the span's duration and replaces its audio with room tone
  (`splice.room_tone_window`, looped with `aloop` to the span length) faded 5 ms in/out; if no
  quiet window exists, `volume=0` with the same fades. Never counts toward the removal budget
  (no time removed); audit caps enabled mutes at the same `max_removed_fraction` of duration as
  a separate check with its own error text; protected regions still refuse mutes.
- Splice engine: muted spans get no join (no time discontinuity) but are listed in joins output
  with `kind` suffix `-mute` and `gap_source: "mute"` so the QC Joins list shows them.
- Autopilot: `autopilot.filler_mode: cut | mute` (default `cut`) applied to auto-enabled filler
  and repeat proposals; decisions record `mode`.
- Editor: inspector row gets a `Cut / Mute` segmented toggle for the selected removable item
  (undoable); Edits list rows show `MUTE` badge; transcript renders muted words with `.tx-mute`
  (grey strikethrough); Queue Accept respects the row's mode select (default from the decision).
- Tests: render a 2 s tone with a muted 0.5 s span → output duration unchanged (±2 ms) and the
  muted region's RMS below −50 dBFS relative to the tone; audit cap; autopilot mode; UI toggles.

## C4 — Honest benchmark from real human decisions

- `python -m podcast_autopilot corpus export <episode.yaml> [--part] [--out benchmarks/corpus/real]`
  writes one case per part: `gold_cuts` = enabled cut/filler/repeat spans in the saved plan (the
  human's final decisions, kind preserved), `gold_protected` = enabled protect spans,
  `candidate_cuts` = every decision in `autopilot.json` (all tiers, with `tier` and `confidence`),
  plus `declined` keys. Source and transcript hashes go into the case for provenance; no audio
  or transcript text is copied.
- `benchmark` learns to score tiers: report precision/recall for `auto` alone and for
  `auto+review`, and list the false positives (auto-enabled but not in gold) by id — those are
  the dangerous ones.
- Editor: none. Docs: README benchmark section updated (zh-TW), roadmap "human-scored corpus"
  row updated to "tooling done, corpus pending".

## C5 — Cut-list export

- `GET .../parts/{part}/cutlist?format=json|edl` returns the enabled removals (after splice
  refinement when `splice.enabled`) as a JSON list `[{id, kind, mode, source_in, source_out,
  refined_in, refined_out, reason}]` or a CMX3600 EDL (`TITLE`, `FCM: NON-DROP FRAME`, one event
  per kept segment, 25 fps timecode from seconds, comments carrying the cut ids), plus
  `Content-Disposition` with `<part>.cutlist.<ext>`. Muted spans appear as events with
  `M2`-style comment lines, not as removals.
- Editor: `Download cut list (JSON / EDL)` in the Preview tab next to the WAV download.
- Tests: JSON round trip; EDL timecode math (00:00:00:00 → 00:01:40:12 at 25 fps for 100.5 s);
  muted spans not removed; refined vs requested columns.

---

## Sequencing
One workflow: backend lane implements C1–C5 in the order C1, C3, C2, C5, C4; frontend lane
implements C1, C3, C5 UI in parallel against these shapes with mocked APIs. Then fresh-context
adversarial review per lane, then a fix round. Lead verifies on EP5 (preview job with progress,
cancel, export job → QC current, cut list download) and commits per slice.
