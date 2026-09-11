# Splice engine (SPLICE-EDITORIAL-SPEC Part B, backend) — 2026-09-11

Interpreter `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\.venv\Scripts\python.exe`.
Baseline before work: **676 passed, 1 failed** (`tests/test_ai_suggest.py::test_boolean_timestamps_are_not_seconds`,
`AttributeError: module 'podcast_autopilot.ai_suggest' has no attribute '_execute'` — pre-existing, caused by the
concurrent lane's refactor of `src\podcast_autopilot\ai_suggest.py`; not in this lane's ownership, not touched).
After: **712 passed, 1 failed** (same pre-existing failure). +36 tests.

## What was built

`src\podcast_autopilot\splice.py` (new, ~640 lines) implements rules 1–8 of the spec:

| Rule | Implementation |
|---|---|
| 1 word guard | `_guard_low` / `_guard_high` from `transcribe.load_transcript` words; a boundary never crosses the previous/next kept word. Without a transcript, the silence detector alone. |
| 2 snap | `_left_side`/`_right_side` classify 10 ms frames as SILENCE / BREATH (`silence_db` .. `silence_db+18`) / SPEECH; the boundary walks into the adjacent silent run, bounded by `snap_window_ms`, then `_zero_crossing` lands it on a sign change within `zero_cross_ms`. |
| 3 breath | Qualifying runs (80 ms .. `breath_max_ms`) adjacent to speech; `keep_one` removes the left one and keeps the right; `keep_left` / `keep_right` force the side; `ignore` does nothing. A run longer than `breath_max_ms` or shorter than 80 ms is content, never removable. |
| 4 gap | Leftover silence on both sides is measured after snapping; excess is trimmed from the side with more (bounded by guards and budget), a short pause is padded with room tone from the quietest 300 ms of the decoded windows, and `room_tone: off` flags `gap_too_short`. |
| 5 crossfade | `crossfade_silence_ms` + `tri` when silence remains on both sides, else `crossfade_speech_ms` + `qsin`; a per-item `crossfade_ms` override wins; `_build_filter_complex` still clamps to half the shorter segment. |
| 6 guards | Protected regions and the audit's removal budget cap every extension, including the gap trim and the zero-crossing search; `apply_plan_with_joins` re-checks protected regions against the **refined** segments. |
| 7 determinism | No randomness, frame-quantised analysis, `argmin`/first-match tie-breaks, `splice_config_hash` in the receipt. |
| 8 measurement | `measure_joins` scores each join on the rendered file in a ±80 ms window: `level_jump`, `click`, `speech_at_boundary`, `gap_too_short`; `score = 1 - penalties`. |

## Two deliberate deviations from the spec text

1. **`cut_id` is always the plan item id**, including for carved filler/repeat joins (the spec's dataclass comment
   says `None` there). The spec's own frontend section asks queue rows to look up a score "for the row's cut id",
   which is impossible with `None`. The field stays `str | None` and the frontend TS type already allows both.
2. **A join with no silence on either side is left exactly as approved** — no room tone is inserted between two
   words inside a phrase; rules record `no silence within the window`, and `render.crossfade_ms: 0` keeps its
   butt join. Without this, every sample-exact existing test (e.g. `tests/test_reviewed_export.py`) would break
   and every mid-phrase cut would gain a 200 ms pause the human never asked for. This is also the mechanism that
   makes the task's "synthetic audio with no silence structure must render unchanged" constraint hold.

Related: `apply_plan(config=None)` and configs without a `splice` block (a `SimpleNamespace`, an older caller)
render byte-identically to before — `splice_config()` returns `None` and nothing is analysed.

## Acceptance evidence

| Item | Test |
|---|---|
| word guard never enters a word | `tests/test_splice.py::test_the_word_guard_stops_the_start_at_the_previous_word_end` |
| snap lands on a zero crossing in the window | `::test_snap_moves_the_start_into_silence_and_lands_on_a_zero_crossing` (asserts the sign change in the source samples) |
| breath keep_one removes exactly one | `::test_breath_policy_removes_exactly_one_breath[keep_one/keep_left/keep_right]`, `::test_breath_ignore_leaves_both_breaths_in_place` |
| gap trims excess / inserts room tone | `::test_excess_natural_silence_is_trimmed_to_the_gap_target`, `::test_a_short_pause_is_padded_with_room_tone_from_the_quietest_window`, `::test_room_tone_off_keeps_the_short_gap_and_flags_it`, `::test_room_tone_window_finds_the_quietest_three_hundred_milliseconds` |
| crossfade by silence/speech | `::test_crossfade_is_short_and_triangular_when_both_sides_stay_silent`, `::test_crossfade_is_equal_power_when_speech_reaches_the_boundary`, `::test_a_zero_crossfade_plan_keeps_its_butt_join` |
| per-item overrides | `::test_per_item_overrides_win_over_the_profile` |
| protected region blocks extension | `::test_a_protected_region_blocks_the_extension` |
| budget blocks extension | `::test_the_removal_budget_caps_the_extension` |
| determinism | `::test_the_same_inputs_produce_identical_joins`, `::test_splice_disabled_analyses_nothing` |
| measurement flags a −20 dB step and a click | `::test_measure_joins_flags_a_twenty_decibel_step`, `::test_measure_joins_flags_a_click`, `::test_a_clean_silent_join_scores_well` |
| real render, predicted duration ≤ 2 ms, receipt with scores | `::test_two_cut_plan_renders_the_predicted_duration_and_a_receipt_with_scores` |
| legacy render path unchanged | `::test_a_config_without_a_splice_block_renders_exactly_the_approved_span`, plus the whole pre-existing suite |
| `POST .../editor/joins` 200/409/422 | `tests/test_splice_api.py::test_joins_endpoint_reports_the_refinement_without_rendering`, `::test_joins_endpoint_rejects_a_stale_revision_and_an_invalid_draft` |
| `GET .../parts/{part}/joins` 200/404 | `::test_part_joins_are_404_until_a_receipt_records_them`, `::test_part_joins_are_404_when_the_receipt_predates_the_splice_engine` |
| splice-preview headers match `analyze_joins` | `::test_splice_preview_auditions_the_refined_span_the_export_will_use`, `::test_splice_preview_of_a_raw_range_reports_its_refinement` |
| CLI `joins` | `::test_cli_joins_prints_the_last_receipts_table`, `::test_cli_joins_reports_a_part_with_no_recorded_joins` |
| RUN_REPORT `Joins` line | `::test_run_report_carries_a_joins_line_per_part`, `::test_run_report_omits_the_joins_line_when_nothing_was_spliced`, `::test_receipt_joins_helper_ignores_damaged_receipts` |
| documented profile block parses to the defaults | `::test_the_default_profile_documents_the_splice_block` |

Observed refinement through the live API on a synthetic part (speech / 600 ms room / speech), cut `[2.25, 2.35]`:
`refined [2.01, 2.41]`, `gap 200 ms natural`, `crossfade 5 ms tri`, rules
`["start snapped -60 ms to silence", "end snapped +60 ms to silence", "gap trimmed 180 ms toward the 200 ms target"]`;
the splice-preview headers returned the identical span, gap and crossfade.

## Changed files

- `src\podcast_autopilot\splice.py` — new module.
- `src\podcast_autopilot\config.py:38` `SpliceConfigError`, `:112` `SpliceConfig`, `:281` `_load_splice_config`, wired into `AppConfig.splice` and `load_config`.
- `src\podcast_autopilot\plan.py:34` `SpliceOverride`, `:76` `PlanItem.splice`, `:116` `strip_optional_item_fields` (shared by `plan_document` and the editor's item dump).
- `src\podcast_autopilot\audit.py:16` breath/gap/crossfade override bounds, `:142` per-item validation.
- `src\podcast_autopilot\apply.py:6` splice import, `:29` `_RenderSegment` join fields, `:149` `_join_plan`, `:167` `_join_output_times`, `:229` `_append_join` (room-tone segments in `_build_filter_complex`), `:232` `apply_plan` wrapper, `:259` `apply_plan_with_joins`, `:380` `_record_output_times`.
- `src\podcast_autopilot\receipts.py:24` `joins=` parameter, `:79` additive `joins`/`splice` keys.
- `src\podcast_autopilot\run.py:127` `PartReport.joins`, `:610` apply stage renders through `apply_plan_with_joins` with the transcript, `:645` `_receipt_joins`, `:813` `_fmt_joins`, `:836` report line.
- `src\podcast_autopilot\cli.py:22` splice import, `:113` `apply` records joins, `:616` new `joins` command.
- `src\podcast_autopilot\server\editor.py:129` `_profile_config`, `:141` `_transcript_for`, `:159` `POST /joins`, `:416` `_preview_join`, `:455`-`:545` splice-preview renders the refined span with room tone and reports the `X-Splice-*` headers.
- `src\podcast_autopilot\server\routes.py:935` `GET /episodes/{id}/parts/{part}/joins`.
- `docs\API.md` — both endpoints plus the splice-preview headers; `docs\AUDIO-QC.md` — join-quality section.
- `profiles\default.example.yaml` — commented `splice:` block (verified to parse into the defaults by a test).
- `tests\test_splice.py` (24), `tests\test_splice_api.py` (12) new; `tests\test_plan.py` fixture now strips every optional item field via `plan.OPTIONAL_ITEM_FIELDS`.

## Unresolved

1. `tests/test_ai_suggest.py::test_boolean_timestamps_are_not_seconds` fails on the baseline and still fails; it
   belongs to the concurrent `ai_suggest` lane.
2. Analysis cost is one ffmpeg decode per join (two when a cut is longer than 4 s). On Windows, process spawn
   dominates: ~200 cuts ≈ 20 s, above the spec's "a few seconds". Clustering neighbouring joins into one decode
   would fix it and is not implemented.
3. `measure_joins` runs only from the apply stage and the CLI (`apply_plan` passes `measure=False`), so the
   editor's whole-part preview does not pay for QC it never displays.
4. The frontend lane's `Join` TS interface (`web/src/editor/splicesApi.ts`) matches the JSON exactly; it does not
   yet read the additive `splice` / `listen` / `created` fields the endpoints return.
