# Part C backend — fixes for the adversarial review (2026-09-12)

Source: `ops/reports/2026-09-12-review-part-c-backend.md`. Lane: Python only
(`src/podcast_autopilot/**`, `tests/**`, `docs/API.md`, `docs/AUDIO-QC.md`).
No `git commit`/`stash`/`checkout` was run (the task's reporting contract
forbids it, overriding the "commit when done" line in the goal).

Tests: **883 passed in 256 s** (`.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`).
Reviewer's baseline was 874; the nine additions are the pins listed below.

## Must fix

### H1 — a cancelled export deleted the last good export

`src/podcast_autopilot/run.py:674-687` now renders to an explicit scratch path
(`<part>/<stem>/<stem>.edited.wav`, passed as `out_path`) and, on any
`BaseException`, unlinks that file and removes its directory. The move onto
`<part>.edited.wav` still happens only after a successful render, so the
previous export and the `receipt.json` describing it survive a cancel.
`src/podcast_autopilot/server/jobs.py:800-816` no longer unlinks
`<part>.edited.wav` — the job never wrote it, and the render owns its own
partial.

Pin: `tests/test_render_jobs.py::test_a_cancelled_export_keeps_the_last_good_export_and_deletes_only_its_own_partial`
— exports for real, cancels a second export mid-render, then asserts the WAV
bytes and the receipt are unchanged, `parts/voice/voice.clean/` is gone, and QC
still reports `render_receipt.status == "current"`.

### H2 — a save during an export made `stage_cache` claim the new plan

`src/podcast_autopilot/server/jobs.py:843-847`: `_record_export_cache` returns
without writing when `_plan_revision(plan_path) != job.revision`. A re-render
costs minutes; a wrong export costs an episode.

The same window also made the *receipt* lie, because `write_receipt` hashed
`plan.json` after the render. `receipts.py:19-62` gained an optional
`plan_sha256` (default: hash the file, so the pipeline is unchanged),
`run.py:645-697` passes it through, and `jobs.py:806-812` hands it
`job.revision`.

Pin: `tests/test_render_jobs.py::test_an_export_does_not_cache_a_plan_that_changed_while_it_rendered`
— gates `apply_plan_with_joins`, saves a different plan through `PUT /editor`
mid-render, then asserts `"apply" not in stage_cache.json` and
`receipt["plan"]["sha256"] == the rendered revision`.

### M1 — `corpus export` copied transcript words into the corpus

`src/podcast_autopilot/eval_benchmark.py:468-483` adds `_candidate_label`: a
decision's `reason` is reduced to its leading detector name, and only if that
name is in `_CANDIDATE_LABELS` (`filler`, `repeat`, `pause`, `tighten`,
`editorial`, `ai-suggested`, …). `filler:{word} p=…` becomes `filler`; a
model's prose becomes `""`. A whitelist rather than a regex, so a new detector
degrades to an empty label instead of leaking a first word. `build_case`'s
docstring now says what the code does.

Pin: `tests/test_corpus_export.py::test_the_exported_corpus_never_carries_a_spoken_word_or_a_models_prose`.

## Also fixed (low severity)

- **L1** `src/podcast_autopilot/apply.py:560-590`: a join abutting a muted span
  is butt-joined by the render, so `_record_output_times` now zeroes that row's
  `crossfade_ms`/`gap_ms`, clears a `room_tone` gap source and appends the rule
  `abuts a muted span: rendered as a butt join`. Receipt, QC list and
  `X-Splice-*` headers stop advertising geometry nobody rendered.
  Pin: `tests/test_mute_mode.py::test_a_join_that_abuts_a_mute_reports_the_butt_join_it_actually_rendered`.
- **L2** `src/podcast_autopilot/cli.py:817-830`: the joins table prints `-` in
  the gap column when `gap_source == "mute"`.
  Pin: `tests/test_mute_mode.py::test_the_joins_table_does_not_print_a_gap_a_mute_never_inserted`.
- **L3** `src/podcast_autopilot/server/jobs.py:814-819`: `_run_render` re-checks
  `job.cancel_requested` before assigning `job.result`, so a cancel that lands
  during the (uncancellable) join measurement reports `cancelled`, not `done`.
  Pin: `tests/test_render_jobs.py::test_a_cancel_that_arrives_after_ffmpeg_exits_still_reports_cancelled`.
- **L4** `src/podcast_autopilot/server/jobs.py:714-720`: the stale-revision
  refusal no longer applies to a preview that carries its own `items` — that
  render does not depend on the saved plan. An export still refuses.
  Pin: `tests/test_render_jobs.py::test_a_preview_of_the_drafts_items_survives_a_save_but_an_export_does_not`.
- **L5** documented rather than changed: `docs/AUDIO-QC.md` gains a "Mutes"
  section saying room tone is only looked for in the first 120 s, that the
  fallback is indistinguishable in the join row, and that `gap_ms` on a mute
  row is not an inserted gap.
- **L6** `src/podcast_autopilot/audit.py:245-252`: a muted `cut` is added back
  to `total_keep` when the editor carved the enclosing keep around it, so
  `coverage_ratio` stops reporting audio that is still in the file as gone.
  Pin: `tests/test_mute_mode.py::test_a_muted_cut_still_counts_as_audio_that_stayed_in_the_episode`.
- **M2** (a claim, not a defect): `tests/test_tighten_recovery.py` — the EP5
  replay is renamed to
  `test_the_archived_ep5_tighten_spans_are_long_enough_to_convert`, its
  docstring states that `span_silence_runs` is not executed by it, and the
  bound is pinned at the value the construction actually yields (66 of 67, with
  the one failure identified as the 0.36 s span). A new test,
  `test_the_real_span_detector_converts_the_shortest_archived_tighten_spans`,
  renders audio at the twelve shortest archived span lengths and drives the
  real `splice.span_silence_runs` over it. **45/67 must not be cited anywhere
  as a detector result** — it never was one.

## Not done

- `CHANGELOG.md` is outside this lane; if it repeats "45 of 67" as a recovery
  measurement, that line needs the same retraction (see M2).
- Nothing else from the review is outstanding.

## Files changed

`src/podcast_autopilot/run.py`, `src/podcast_autopilot/server/jobs.py`,
`src/podcast_autopilot/receipts.py`, `src/podcast_autopilot/apply.py`,
`src/podcast_autopilot/audit.py`, `src/podcast_autopilot/cli.py`,
`src/podcast_autopilot/eval_benchmark.py`, `tests/test_render_jobs.py`,
`tests/test_mute_mode.py`, `tests/test_corpus_export.py`,
`tests/test_tighten_recovery.py`, `docs/API.md`, `docs/AUDIO-QC.md`.
