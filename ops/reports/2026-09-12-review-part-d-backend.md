# Adversarial review — Part D backend (uncommitted, HEAD 77b90d4)

Reviewer: fresh-context Claude session, 2026-09-12. Read-only; no repo file changed except this report.
Contract: `docs/PART-D-SPEC.md`. Scope: D1, D2, D3(server), D4, D5 backend only.

Verification run:
`.venv\Scripts\python.exe -m pytest -q tests/test_autopilot.py tests/test_loudness_presets.py
tests/test_loudness_meter.py tests/test_splice_performance.py tests/test_editor.py tests/test_probe.py`
→ **212 passed, 1 skipped in 20.6 s**. No test was rewritten to pass; the pre-existing −16 LUFS mono
assertions were given `dual_mono_compensation: false` rather than loosened, exactly as D2 requires
(`tests/test_voice_chain.py:51`, `tests/test_run.py:242`).

---

## Findings

### 中-1 — `voice_chain.loudness_target_i` diverges from `plan.render` and the QC endpoint
`src/podcast_autopilot/config.py:610` resolves a *second, independent* pair for `voice_chain`, but
`src/podcast_autopilot/pauses.py:161` and `src/podcast_autopilot/server/routes.py:1181`
(`_qc_targets`) both read the **top-level** `config.loudness_target_i`. D2 requires that
`voice_chain`, `assemble`, `plan.render` and the QC targets "all see one pair of numbers".

Repro:
```
profile: name: x / loudness: {preset: podcast} / voice_chain: {loudness_target_i: -23, loudness_target_tp: -1.0}
python -c "from podcast_autopilot.config import load_config; c=load_config(p); print(c.loudness_target_i, c.voice_chain.loudness_target_i)"
→ -16.0  -23.0
```
`clean` then renders the part to −23 (−26 mono after compensation) while `GET .../qc` reports
`target_loudness_lufs: -19.0` and flags every part ~7 LU quiet; `plan.render.loudness_target_i` is
likewise −19. Only profiles that set `voice_chain.loudness_target_*` are affected (none shipped),
which is why the whole suite is green.

Fix: make the part-level consumers use the part's chain target — pass
`config.voice_chain.loudness_target_i` into `effective_loudness_target_i` in `pauses.build_pause_plan`
and `_qc_targets`, or drop the `voice_chain` override branch in `load_config` so there is genuinely
one pair.

### 中-2 — D1's filler room-tone rule is unreachable, and its only test fakes the input
`src/podcast_autopilot/autopilot.py:334`
(`is_filler and join.gap_source == "room_tone" and join.gap_ms > gap_max_ms`) can never be true:
`src/podcast_autopilot/splice.py:626` clamps the gap target to `[gap_min_ms, gap_max_ms]` *before*
`_refine_one` assigns `gap = target` on the room-tone branch, so `gap_source == "room_tone"` implies
`gap_ms <= gap_max_ms` by construction. The spec bullet "fillers whose refined join needs room tone
insertion > `gap_max_ms` → review" is therefore not delivered.

Repro: the only coverage is a hand-built `Join(kind="filler", gap_source="room_tone", gap_ms=900)` in
`tests/test_autopilot.py:754` — a value `analyze_joins` cannot emit; no end-to-end test demotes a
filler for this reason.

Fix (pick one): drop the dead branch and the fake parametrise row, or re-point the rule at the
condition that *can* fire — a filler whose `gap_source == "natural"` leftover exceeds `gap_max_ms`
because the word guard blocked the trim (`splice.py:1019-1047`).

### 中-3 — `DraftHistory` bounds the snapshot count but not the items inside each snapshot
`src/podcast_autopilot/server/editor.py:66-67`: `past`/`future` are capped at
`DRAFT_HISTORY_PARSE_LIMIT = 200` entries, but each entry is an unbounded `list[PlanItem]` (the
top-level `Draft.items` has `max_length=20000`; the history lists have no inner cap). The 4 MB cap in
`backup_draft` is only checked *after* the whole body is parsed and re-serialised.

Repro: `tests/test_editor.py:938` itself posts `{"history": {"past": [heavy] * 30}}` with
30 × 2000 items ≈ 27 MB, all materialised as pydantic models before the 413. 200 × 20000 is
accepted by the parser.

Fix: `past: list[Annotated[list[PlanItem], Field(max_length=20000)]]` (same for `future`), or check
`len(await request.body())` before validation.

### 低-4 — loudness-meter cache is keyed by sha only, so a profile change serves a stale target line
`src/podcast_autopilot/server/routes.py:1293` returns the cached payload whenever
`sha256`/`variant` match, but the payload embeds `target_i`, `target_tp`, `loudness_preset` and
`dual_mono_compensated`, which come from the profile, not the file. Repro: fetch
`.../parts/voice/loudness`, edit the part's profile from `podcast` to `spotify`, fetch again → the
chart still draws the −19 line. (Spec says "cached per (file sha, variant)", so this is
spec-conformant but user-visibly wrong.) Fix: add the resolved targets to the cache key, or strip
them from the cached body and re-attach on every response.

### 低-5 — `_WindowSource` positions its slices with the plan's declared sample rate
`src/podcast_autopilot/splice.py:331`:
`offset = round(start*sr) - round(cluster[0]*sr)`, where `sr` comes from `_sample_rate(...,
fallback=plan.source.sr)` which **returns the plan's value without probing**. The pre-D5 path never
used `sr` for positioning — `_decode_window` seeks by time — so a plan whose `source.sr` disagrees
with the file (re-encoded audio, hand-edited plan) now slices at the wrong offset, by up to
`MAX_CLUSTER_S × (1 − sr_real/sr_plan)`. Repro: set `source.sr` to 48000 on a 44.1 kHz part and
compare `analyze_joins` against the `_cluster_intervals`-disabled path. Fix: pass `-ar sr` in
`decode_pcm_s16le_mono`, or derive the offset from `len(samples)/(cluster[1]-cluster[0])`.

### 低-6 — the `where="voice_chain"` argument never reaches the true-peak refusal text
`src/podcast_autopilot/config.py:140`: the message hardcodes `loudness_target_tp`, so a ceiling
refused because of `voice_chain.loudness_target_tp` names the top-level key. One-line fix: interpolate
`where`.

### 低-7 — a non-finite FTPK is reported as a LUFS floor
`src/podcast_autopilot/loudness.py:67`: `_floor` maps `-inf` (digital silence) to
`SILENCE_FLOOR_LUFS = -120.7` for the `tp` field too, so a true-peak column silently carries a
loudness constant. Harmless for the chart, misleading for a reader of the cached JSON.

### 低-8 — `_PROBE_CACHE` is mutated without a lock
`src/podcast_autopilot/probe.py:19-23`: `move_to_end` / `popitem` run from render-job threads. A
`move_to_end` racing an eviction of the same key raises `KeyError` out of `probe_audio`. Needs 64+
distinct files in one process to reach; a `threading.Lock` around the three mutations closes it.

### 註 (not a defect) — the guard's prediction is candidate-set dependent
`_guard_joins` enables **all** survivors together (spec-mandated), and `_neighbour_limits` clamps each
join against its neighbours. A candidate can therefore be demoted with "the refined span was clamped
to a neighbouring cut" because of a neighbour that the mode gate or the removal budget later sends to
`review`. Deterministic (the candidate set is a pure function of the plan), so not non-determinism —
but the predicted join on an `auto` decision is not always the join the export will produce. Worth a
sentence in `docs/API.md` rather than a code change.

Also noted: with `autopilot.mode: review` the guard still pays a full `analyze_joins` pass even though
every decision is demoted anyway (`autopilot.py:541` runs before the mode gate at `:552`). Cheap to
skip; spec says "before the mode gate", so left alone.

---

## Areas checked and found clean, with the method used

| Area | Method | Result |
|---|---|---|
| D1 demote-only | read `_guard_joins` return type — it yields only a `reason`, never a tier; `run_autopilot:545-556` can only append `review` | no promotion path exists |
| D1 never touches human edits | `autopilot.py:505-507` decides `item.enabled` → `auto` **before** `survivors.append` at `:536`; `test_join_guard_never_touches_an_edit_a_human_enabled` uses a 10–12 s mid-speech manual cut the guard *would* demote | clean |
| D1 one `analyze_joins` per run | `grep analyze_joins src/podcast_autopilot/autopilot.py` → single call site; mock-count test asserts `len(calls) == 1` and that the one call carried all three candidate ids | clean |
| D1 guard-off paths | `join_guard: false` → no rule added, no analysis; `splice.enabled: false` → rule `join guard off`; both tested and both re-read in source | clean, matches spec wording |
| D1 demote reason texts | compared `join_guard_reason` strings against `_refine_one`'s rule lines (`_NO_SILENCE_*` matched as prefixes, `_CLAMPED_RULES` by equality against `splice.py:938-944`) | prefixes correct; equality strings exist verbatim |
| D1 `filler_mode: mute` | guard's `modes` map (`autopilot.py:632`) is character-identical to the budget loop's (`:570`), so the trial plan is analysed in the mode it will be enabled in; muted items return `gap_source == "mute"` → `reason None` | consistent, no mismatch |
| D2 preset vs explicit precedence | `resolve_loudness_targets` + `test_explicit_targets_override_the_preset`; `custom` carries the historical −16/−1.5 | clean |
| D2 TP rule only tightens | `true_peak_ceiling` parametrised over the −23/−24 band; preset clamped silently, explicit looser value refused **by name** (`"EBU R128 s1 true-peak rule"` asserted in the message) | clean |
| D2 dual-mono only on mono output | `effective_loudness_target_i(channels=1|2|None)`; `assemble` passes `fmt.channels` (the *output* format), `clean` passes the rendered channel count | clean; receipts carry `preset`/`target_i_effective`/`dual_mono_compensated` in both `voice_chain.py:256` and `assemble.py:598` |
| D2 existing −16 assertions | `git diff tests/` — every touched assertion gained `LoudnessConfig(dual_mono_compensation=False)`; none was widened to a range | clean, as the spec demands |
| D5 clustering ≡ per-join | ran `test_clustered_analysis_matches_the_per_join_path` (8 real cuts, real ffmpeg, `to_dict()` equality) | passes; see test-validity note below |
| D5 200 cuts ≤ 40 decodes | traced the geometry by hand: 20 bursts × 10 cuts, each window 4.2 s with 0.3 s between → one 26.7 s cluster per burst (< `MAX_CLUSTER_S`) → 20 decodes; test asserts ≤ 40 | clean, 2× headroom |
| D5 preview/export measure | `jobs.py:445` `measure=bool(measure) or mode == "export"` — an export cannot be switched off; three tests cover default-off, `?measure=true`, and `?measure=false` on export | clean; `result.measured` present |
| D4 ebur128 parsing | read `_FRAME`/`_FTPK`/`_SUMMARY_*` against a real framelog (`TARGET:-23` with no space, `S:-120.7` with no space, multi-value `FTPK`), `-inf` accepted by the number alternation | parses; fragile only if a future ffmpeg drops `TARGET:` (would raise "produced no measurements", fail-closed) |
| D4 ≤2000 points | `_downsample` keeps the bucket **maximum** for m/s/tp (an overshoot survives) and the bucket's last sample for the cumulative `i`; 40 000-line test asserts exactly `MAX_POINTS` | clean, and the right aggregation for a meter |
| D4 sha cache / symlink / 404 | endpoint tests: cache hit, cache invalidated by re-render, `variant=edited` 404 before render, `variant=nonsense` 422, symlinked `.edited.wav` 400 | clean (aside from 低-4) |
| D3 history bounds | 31 past → 30, 13 future → 10, oldest past dropped, nearest redo kept | clean |
| D3 4 MB cap | history serialised **into** the snapshot before the length check (`editor.py:354-362`) | clean |
| D3 old-snapshot compatibility | `test_a_draft_without_history_is_unchanged_and_answers_without_one` asserts the stored file has no `history` key and the response omits it; `_stored_history` re-validates and re-bounds anything found on disk | clean |
| D3 saved plans never carry a stack | `drafts=false` → `history` never attached (`editor.py:338`) | clean |

---

## Test-validity spot checks

1. **`tests/test_autopilot.py::test_join_guard_reason_reads_only_pre_render_evidence` — partly fake.**
   Six of the seven rows exercise reachable states, but the
   `("filler", [], "room_tone", 900.0, "room tone insertion 900 ms exceeds gap_max_ms 400 ms")` row
   feeds a `Join` the engine cannot produce (finding 中-2). It is the only coverage of that branch,
   so the branch reads as tested when it is unreachable.

2. **`tests/test_autopilot.py::test_join_guard_analyses_the_whole_plan_once_per_run` — valid and
   load-bearing.** It patches `splice_mod.analyze_joins` (the exact attribute `autopilot.py` resolves
   at call time), asserts `len(calls) == 1`, and asserts the single call carried *all three* candidate
   ids — so it fails both on a per-candidate loop and on a per-candidate trial plan. Independently
   confirmed there is no second `analyze_joins` call site in `run_autopilot`.

3. **`tests/test_splice_performance.py::test_clustered_analysis_matches_the_per_join_path` — valid but
   weaker than it reads.** Both sides run through `_WindowSource`; the monkeypatch only changes the
   cluster *granularity* to one-cluster-per-window. That still compares clustered slicing against
   individual `decode_pcm_s16le_mono` calls with identical arguments to the old `_decode_window`, so
   the claim holds — but it would not catch a defect in `_WindowSource`'s slicing that is common to
   both granularities (e.g. finding 低-5, the `sr`-based offset). A stronger version would pin
   `splice._decode_window` output for one join and compare.

   (Bonus: `tests/test_loudness_presets.py::test_wave_fixture_is_mono` is tautological — it converts a
   file with `-ac 1` and then asserts the result is mono. It proves nothing about `_speech_wav`.)

---

## Verdict

**fix_first** — no 高-severity defect, but three cheap fixes belong in the same commit:

1. **中-1** `pauses.py:161` + `routes.py:1181` must use the same target `clean` renders to, or the
   `voice_chain` override must go. Otherwise QC silently mis-reports on any profile using that knob.
2. **中-2** decide the D1 filler rule: delete the dead branch and its fake test row, or re-point it at
   `gap_source == "natural"`. Shipping an unreachable rule with a green test is the worst of the three
   options.
3. **中-3** bound the inner `list[PlanItem]` in `DraftHistory` (one `Annotated[..., Field(max_length=…)]`).

低-4 … 低-8 are follow-ups; none blocks the commit. Everything else in D1–D5 matches the contract and
the 212 targeted tests pass.
