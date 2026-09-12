# Part D backend — fixes for the 2026-09-12 adversarial review

Source: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\ops\reports\2026-09-12-review-part-d-backend.md`
Contract: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\PART-D-SPEC.md`. Lane: Python backend, docs/API.md,
docs/AUDIO-QC.md, profiles/default.example.yaml. No `git commit` / `stash` / `checkout` was run.

## Verification

- Reviewer's targeted set (`tests/test_autopilot.py tests/test_loudness_presets.py
  tests/test_loudness_meter.py tests/test_splice_performance.py tests/test_editor.py
  tests/test_probe.py`): **226 passed, 1 skipped** (was 212 passed, 1 skipped — +14 new tests).
- Full suite (`.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`) before: **954 passed,
  1 skipped**; after: **968 passed, 1 skipped** (4 min 10 s; the 78 min of the baseline run was
  contention with the other lane, not this change). +14 tests, no test removed or loosened.

## 必修

### 中-1 — one pair of numbers per *part*
Chosen fix: the part-level consumers read the pair `clean` actually rendered the part to.
`voice_chain.loudness_target_i/_tp` is a documented, tested knob
(`tests/test_voice_chain.py:65` predates D2), so deleting the override branch in
`config.load_config` would have meant rewriting an existing test to accommodate the fix —
the one thing the reviewer called out. New single source of truth:

- `src/podcast_autopilot/config.py:166` `part_loudness_targets(config)` — the chain pair, falling
  back to the top-level pair.
- `src/podcast_autopilot/pauses.py:165` — `plan.render` now carries it (compensated).
- `src/podcast_autopilot/server/routes.py:1175` (`_qc_targets`) — QC and the loudness meter now
  quote it; the meter reuses `_qc_targets` so both endpoints cannot drift.
- `assemble` deliberately keeps the **top-level** pair: that is the episode master, not the chain.

Tests: `tests/test_loudness_presets.py::test_a_voice_chain_override_is_the_pair_every_part_level_reader_quotes`,
`::test_plan_render_follows_the_voice_chain_the_part_was_cleaned_with` (-23 chain → -26 effective on a
mono part, never the top-level -17), `::test_qc_targets_follow_the_voice_chain_override` (endpoint).

Docs: `docs/AUDIO-QC.md` "Which target the numbers are compared against" gained the split rule;
`profiles/default.example.yaml:42` explains what the chain pair does.

### 中-2 — the unreachable filler rule, re-pointed
`src/podcast_autopilot/autopilot.py:342` now reads `gap_source == "natural"` and a leftover pause above
`gap_max_ms` — the state the engine can actually produce, when the word guard or a protected region
blocks the trim (`splice.py:1019-1047`). The room-tone branch is gone: `_gap_target_ms` clamps the
target into `[gap_min_ms, gap_max_ms]` before `gap = target`, so it can never exceed the cap.
Reason text: `the pause left at the join <n> ms exceeds gap_max_ms <m> ms`.

Tests: the fake parametrise row is replaced by two rows (`"natural"` 900 ms demotes, `"room_tone"` at
the cap does not), plus
`tests/test_autopilot.py::test_analyze_joins_can_emit_the_oversized_filler_gap_the_guard_looks_for`
(real `analyze_joins`, asserts `gap_source == "natural"` and `gap_ms > gap_max_ms`) and
`::test_a_filler_whose_pause_cannot_be_trimmed_is_demoted_end_to_end` (a filler inside a 3 s pause with
protected regions on both shoulders → `review`, rule `join quality: the pause left at the join ...`).

Deviation from the contract: `docs/PART-D-SPEC.md:21` still says "room tone insertion > gap_max_ms".
The spec file is outside this lane and is the contract, so it was left alone; `docs/API.md` now
documents the reachable rule and the wording change. **The spec bullet needs a one-line amendment.**

### 中-3 — bounded history snapshots
- `src/podcast_autopilot/server/editor.py:61` `_Snapshot = Annotated[list[PlanItem], Field(max_length=20000)]`,
  used by `past`/`future` at `:94-95`. Measured: pydantic stops validating a snapshot at
  `max_length + 1` items, so an unbounded snapshot no longer materialises past the cap.
- `src/podcast_autopilot/server/editor.py:67` `_refuse_oversized_backup`, wired as a route dependency at
  `:371`: `content-length` above 4 MB is a 413 **before** the body is validated into models. (FastAPI
  still JSON-decodes the body first — that is a framework ordering, noted in the docstring; the
  per-snapshot cap is what bounds the model materialisation.)

Tests: `tests/test_editor.py::test_one_history_snapshot_is_bounded_like_the_draft_it_mirrors`,
`::test_an_oversized_backup_is_refused_on_its_declared_size` (unit check of the guard plus the
30 × 2000-item body still 413).

## 低 (also fixed)

| # | fix | test |
|---|---|---|
| 低-4 | `routes.py:1197` `_loudness_target_fields`; a cache hit re-resolves the target line (`:1322`) instead of replaying the numbers the first request embedded | `test_loudness_meter.py::test_a_profile_change_moves_the_target_line_without_remeasuring` (preset podcast → spotify, `measure_loudness_series` called once) |
| 低-5 | `ffmpeg.py:375` `decode_pcm_s16le_mono(..., sample_rate=)` → `-ar`; `splice.py:267,330,495` pass the rate they assume | `test_splice_performance.py::test_a_plan_whose_declared_rate_is_wrong_still_reads_the_right_audio` — pre-fix the refined spans were `[2.0, 2.56] / [4.0, 5.6]` against the honest `[1.94, 2.56] / [4.94, 5.66]`; `::test_decode_honours_the_sample_rate_the_caller_will_assume` |
| 低-6 | `config.py:137` interpolates the block name, so a `voice_chain` ceiling is refused by its own key | `test_loudness_presets.py::test_the_true_peak_refusal_names_the_block_the_ceiling_came_from` |
| 低-7 | `loudness.py:36` `SILENCE_FLOOR_DBFS` for the peak column; `_floor` takes the floor of the column's unit | `test_loudness_meter.py::test_a_frame_with_nothing_to_measure_reports_each_column_in_its_own_unit` (documents the floors; both constants share the value -120.7, so it pins the shape, not a behaviour change) |
| 低-8 | `probe.py:23` `_PROBE_CACHE_LOCK` around the three mutations only, never the ffmpeg pass | `test_probe.py::test_the_cache_survives_concurrent_probes_from_render_threads` (6 threads, 128 files, 4 rounds; a smoke test — the pre-fix `KeyError` is a rare interleaving) |
| 註 | `docs/API.md` now says the guard's `join` is a prediction of the *candidate set*, not a promise about the export | — |

Two call-signature updates followed 低-5: `tests/test_splice_performance.py:30` and
`tests/test_tighten_recovery.py:80` spies now accept `sample_rate`.

## Not fixed, deliberately

- `docs/PART-D-SPEC.md:21` (the room-tone wording) — the contract is outside this lane; see 中-2.
- `clips.py:306` renders a clip to the **top-level** pair, not the chain pair. A clip is its own
  deliverable, so the episode target is the defensible one; left as is, mentioned here because it is
  the one remaining `config.loudness_target_i` read that is not `assemble`.
- `autopilot.py` still runs the guard under `mode: review` (the reviewer's second "also noted").
  The spec says the guard runs *before* the mode gate; skipping it would be a contract change.
- `tests/test_loudness_presets.py::test_wave_fixture_is_mono` is still tautological (reviewer's bonus
  note). It is a fixture guard, not a claim about `_speech_wav`; left rather than deleted.
