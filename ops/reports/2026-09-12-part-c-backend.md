# Part C backend (C1, C3, C2, C5, C4) — implementation report

Date: 2026-09-12. Lane: backend (`src/**`, Python `tests/**`, `tests/fixtures/**`,
`docs/API.md`, `profiles/default.example.yaml`). Spec: `docs/PART-C-SPEC.md`.
No `git commit`/`stash`/`checkout` was run; `web/**` and `docs/AUDIO-EDITOR.md` untouched.

## Test counts

| | Python tests |
|---|---|
| Before | 827 |
| After | 874 |

New files: `tests/test_render_jobs.py` (12), `tests/test_mute_mode.py` (9),
`tests/test_tighten_recovery.py` (12), `tests/test_cutlist.py` (9),
`tests/test_corpus_export.py` (5) = 47 new; 827 + 47 = 874.

## C1 — async cancellable render jobs

- `JobManager.submit_render(...)` at `src/podcast_autopilot/server/jobs.py:399` runs a
  render on its own thread, never on the single pipeline queue. It refuses
  `EpisodeDeletingError` / `EpisodeBusyError` (a `run` or `clips` job on the same
  episode) and `RenderBusyError` (another render on the same part, carrying the
  running job id).
- `_episode_busy_locked(..., include_render=False)` at `jobs.py:474` is the editor's
  view of busy, so `edit_episode` ignores renders. `submit`, `submit_clips` and
  `begin_delete` keep the old, render-inclusive view.
- `JobManager._run_render_job` (`jobs.py:589`) owns status/log/terminal state;
  `_run_render` (`jobs.py:769`) does the work, `_render_candidate` (`jobs.py:702`)
  re-checks the revision and re-audits on the render thread, `_prune_previews`
  (`jobs.py:731`) keeps the newest `PREVIEW_RETENTION = 3` (`jobs.py:39`), and
  `_record_export_cache` (`jobs.py:815`) writes the `apply` entry into the part's
  `stage_cache.json` through `run.py`'s own key/profile/version helpers.
- `ffmpeg.run_ffmpeg_with_progress` gained `should_cancel`; a watchdog thread polls it
  every `CANCEL_POLL_S` and calls `kill_process_tree` (`ffmpeg.py:38`, taskkill `/T` on
  Windows, `killpg` on POSIX where the process is started in its own session), then the
  call raises `FFmpegCancelled` (`ffmpeg.py:22`).
- `apply.apply_plan_with_joins` gained `progress`, `should_cancel` and `out_path`;
  progress is `0.05 + 0.9 * ffmpeg_fraction` against `_output_duration`
  (`apply.py:278`), which is the same arithmetic `_join_output_times` walks.
- `run.render_part_export` (`run.py:645`) is the single implementation of the `apply`
  stage's render+receipt, called both by `run_part` and by the export job.
- Endpoints: `POST .../editor/preview` honours `Prefer: respond-async` (202
  `{"job_id", "job"}`, blob otherwise) at `server/editor.py:548`; `POST .../editor/export`
  at `server/editor.py:580`; both go through `_submit_render` (`server/editor.py:513`).

## C3 — mute mode

- `PlanItem.mode` (`plan.py:86`), stripped at its default by `DEFAULT_ITEM_FIELDS`
  so every existing `plan.json` round-trips byte-identically; `is_mute` /
  `removes_time` (`plan.py:251`, `plan.py:262`) are the single predicates.
- `audit.py:151` rejects an unknown mode and a mode on a non-removable kind;
  `AuditResult.total_muted_duration` (`audit.py:53`) is separate from
  `total_cut_duration`, and enabled mutes get their own ceiling with their own
  message (`enabled mutes silence NN% of source; limit is < NN%`). Protected
  regions still refuse mutes (the existing overlap check covers them).
- Render: `_apply_mutes` (`apply.py:231`) splits segments after splice refinement,
  `_mute_filters` (`apply.py:195`) emits `atrim,aloop,atrim,afade` from the measured
  room tone (`splice.room_tone_level`, `splice.py:330`) or `volume=0` when the file has
  no quiet window, and `_join_plan` butt-joins around a mute so the timeline never moves.
- `splice._mute_joins` (`splice.py:722`) reports muted spans with `kind` suffixed
  `-mute`, `gap_source: "mute"` and no `output_time`.
- `autopilot.filler_mode` (`config.py:149`) is applied to auto-enabled filler/repeat
  only (never AI cuts); decisions carry `mode`, and a mute spends the mute cap
  rather than the removal budget.

## C2 — tighten recovery

- `splice.silence_runs` (`splice.py:363`) and `splice.span_silence_runs`
  (`splice.py:399`) measure silent runs on the decoded span ±0.5 s with the splice
  engine's own 10 ms frames and resolved threshold.
- `routes._span_silence_detector` (`routes.py:858`, pad at `routes.py:855`) replaces the
  whole-file `pauses.detect_silences` pass in `run_editorial_pass`; the now-unused
  `_editorial_silence_config` helper was deleted.
- `ai_editorial.convert_marks` accepts a per-mark callable, drops an edit mark that
  overlaps an enabled cut with `overlaps enabled cut <id>` (`ai_editorial.py:568`), and
  every tighten drop names the measured pause via `longest_pause`
  (`ai_editorial.py:504`) / `_no_silence_reason` (`ai_editorial.py:550`).
- Structure spans out of range are clamped and record `rules: ["clamped"]` instead of
  being dropped.
- Fixture: `tests/fixtures/ep5-editorial-marks.json` — 137 marks copied from
  `out/ep5-ep09/parts/EP5/editorial/b2f542114c4b7f57a6ea93cb4df883d11c88af3d9e03136f00158a901e1c3162.json`
  (kind/start/end/severity/target_ms only; provenance documented in the file). Replayed
  against a silence map derived from those spans, 66 of 67 tighten marks convert
  (the archived run converted 7).

## C5 — cut list

- `src/podcast_autopilot/cutlist.py`: `seconds_to_timecode` truncates at 25 fps
  (100.5 s → `00:01:40:12`), `cutlist_rows` reports requested and refined columns,
  `render_edl` emits one event per kept segment plus `M2`/`* MUTE:` lines for muted
  spans.
- `GET .../parts/{part}/cutlist?format=json|edl` at `server/routes.py:1222`, with
  `Content-Disposition: attachment; filename="<part>.cutlist.<ext>"`.

## C4 — honest benchmark

- `python -m podcast_autopilot corpus export <episode.yaml> [--part] [--out ...]` at
  `cli.py:86` (sub-app at `cli.py:81`) writes one case per part via
  `eval_benchmark.build_case` (`eval_benchmark.py:469`): gold from the saved plan,
  candidates from every `autopilot.json` decision with `tier`/`confidence`, plus
  `declined` and source/plan/transcript digests. No audio, no transcript text.
- `eval_benchmark.tier_report` (`eval_benchmark.py:199`) and `_tier_summary`
  (`eval_benchmark.py:426`) report precision/recall for `auto` and `auto+review` and
  list the auto false positives by id. A corpus without tiers reports `{}`.

## Docs

`docs/API.md`: new *Render jobs* subsection under `GET /api/jobs/{id}` (kind/mode/
progress/result), `POST .../editor/preview`, `POST .../editor/export`,
`GET .../cutlist`, the `PlanItem` optional-field table including `mode`, and the
render-job wording on `POST /api/jobs/{id}/cancel`. `profiles/default.example.yaml`
documents `autopilot.filler_mode`.

## Unresolved

- `README.md` (zh-TW benchmark section) and the roadmap row are outside this lane's
  ownership, so the C4 documentation note in the spec is not done here.
- The EDL `M2` line is a comment-style convention, not a validated CMX3600 motion
  directive; an NLE that parses `M2` strictly may warn on it. Documented in `API.md`.
- Preview renders measure joins (`measure=True`), which costs one short decode per
  join. Acceptable today, but on a part with hundreds of joins it is the first thing
  to make optional if preview latency becomes a complaint.
