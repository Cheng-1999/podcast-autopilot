# Part D backend — D1, D2, D5, D4, D3(server)

Date: 2026-09-12. Lane: backend (`src/podcast_autopilot/**`, `tests/**`, `docs/API.md`,
`docs/AUDIO-QC.md`, `profiles/default.example.yaml`). HEAD at start: `77b90d4`. No commits made.
Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\PART-D-SPEC.md`.

## D1 — splice-quality guard in the autopilot

`autopilot.join_guard` (default `true`, `config.py:AutopilotConfig`). The tiering loop was split in
two: every candidate that clears rules 1–5 goes into `survivors`, then `_guard_joins` runs
**one** `splice.analyze_joins` over the whole candidate plan (all survivors enabled together, each in
the mode it would be enabled in), then the mode gate and the removal budget run as before.

`join_guard_reason(join, cfg)` is the whole policy, and it is a pure function of a `Join`:

| reason | evidence |
|---|---|
| `speech runs up to both sides of the cut` | both "no silence within the window before/after" rules |
| `the refined span was clamped to a neighbouring cut` | neighbour-limit rule present |
| `no pause at the join` | non-filler cut with `gap_source == "none"` |
| `room tone insertion <n> ms exceeds gap_max_ms <m> ms` | filler needing more tone than policy allows |
| `join analysis unavailable (<error>)` | fail closed: an unanalysable part goes to the human |

Invariants held: demote-only (`auto` → `review`); an already-enabled item never reaches the guard
(it is decided earlier, rule 3); `splice.enabled: false` skips the guard and stamps `join guard off`
on the affected decisions; exactly one analysis call per run, and none at all when there are no
survivors. Every guarded decision carries `join: {refined, gap_ms, gap_source, crossfade_ms,
predicted_flags}`; the key is absent where the guard did not look. `transcript` is now an optional
argument of `run_autopilot`, passed by the endpoint, the `run` stage and the CLI so the guard's
analysis has the same word guard the export will have.

Existing suites that tier candidates on fixtures with no pauses (digital silence or a continuous
tone) now pass `join_guard: false` explicitly rather than having their assertions loosened:
`tests/test_autopilot.py::_config`, `tests/test_reviewed_export.py`, `tests/test_run.py`
(`_run_autopilot_stage`, the profile-archive test), `tests/test_editorial_api.py::_run_autopilot`.

## D2 — loudness presets, EBU true-peak rule, dual-mono compensation

`config.LOUDNESS_PRESETS` (`podcast` −16/−1.5, `spotify` −14/−1, `apple` −16/−1, `youtube` −14/−1,
`ebu` −23/−1, `custom`) plus `LoudnessConfig{preset, dual_mono_compensation}` and
`resolve_loudness_targets()`, which every consumer now reads: `voice_chain`, `assemble`,
`plan.render` (set in `pauses.build_pause_plan`) and the QC endpoint's default targets.

True-peak rule (`true_peak_ceiling`): above −23 LUFS → at most −1 dBTP; at or below −24 LUFS → at
most −2 dBTP; the band in between is unconstrained, which is where R128's own −23 target sits. The
rule **tightens** a preset silently and **refuses** an explicit ceiling that is looser, with a
message naming "EBU R128 s1 true-peak rule". A stricter explicit ceiling always wins.

Dual-mono compensation lowers the integrated target by 3 LU when the *output* is mono, in `clean`,
`assemble`, `plan.render` and the QC endpoint (`dual_mono_compensated: true`). Receipts record
`loudness.preset`, `target_i`, `target_i_effective`, `dual_mono_compensated`. `GET
/api/loudness/presets` serves the table plus `dual_mono_compensation_lu`.

Mono fixtures that assert −16 now pass `LoudnessConfig(dual_mono_compensation=False)` explicitly:
`tests/test_voice_chain.py` (two tests), `tests/test_run.py::test_run_report_records_loudness_*`.

## D5 — performance

- `splice._cluster_intervals` / `_WindowSource`: analysis windows that overlap or lie within
  `CLUSTER_GAP_S = 4.0` are decoded in one ffmpeg call and sliced in memory, capped at
  `MAX_CLUSTER_S = 60.0` so the PCM held at once stays bounded. A slice is sample-identical to the
  same window decoded alone (`round(t*sr)` on both sides; verified against ffmpeg before writing
  the code), and only one cluster's PCM is kept at a time.
- Preview render jobs skip `measure_joins` unless `?measure=true`; an export always measures and
  ignores the flag. `Job.measure` carries it and `GET /jobs/{id}` `result.measured` reports it.
- `probe.probe_audio` is memoized on `(path, size, mtime_ns)`, 64 entries, copy in and copy out,
  with `clear_probe_cache()` for callers that rewrote a file.

## D4 — loudness meter

New `src/podcast_autopilot/loudness.py`: `measure_loudness_series()` runs
`ffmpeg -af ebur128=peak=true` once and `parse_ebur128()` turns its 100 ms lines into at most
`MAX_POINTS = 2000` points `{t, m, s, i, tp}` plus the summary's integrated / LRA / true peak.
Downsampling keeps each bucket's **loudest** m/s/tp sample (an overshoot must survive) and the last
cumulative `i`. `GET .../parts/{part}/loudness?variant=source|edited` caches to
`parts/<part>/loudness-<variant>.json` keyed by the file's sha256, refuses symlinks, 404s a missing
export, 409s a file that changed mid-pass.

Wire shape: the frontend lane had already pinned `points[].tp`, `integrated`, `lra`, `true_peak`,
`target_i`, `target_tp`, `dual_mono_compensated` in `web/src/editor/qcApi.ts`; the endpoint was
written to match it rather than force a fix round. `target_i`/`target_tp` are the profile's
(compensated) delivery targets, not ebur128's own −23 LUFS reference, which is not returned.

## D3 — cross-session undo (server side)

`PUT .../editor/draft-backups` accepts an optional `history: {past, future}` of item-list snapshots,
bounded to the newest 30 past / 10 future, stored **inside** the same content-addressed snapshot (no
sidecar) and counted against the existing 4 MB cap. `GET .../editor/history/{version}?drafts=true`
returns `history` when the snapshot has one; it is re-validated and re-bounded on the way out, and a
snapshot whose history cannot be parsed is served without it rather than refused. A backup without
history serialises byte-identically to before. The bounds match the frontend's `STORED_PAST_LIMIT` /
`STORED_FUTURE_LIMIT`.

## Verification

Baseline `883 passed` (~4 min). After: `954 passed, 1 skipped in 278.40s` -- +71 tests, none removed,
no assertion loosened. New test files:
`tests/test_loudness_presets.py`, `tests/test_loudness_meter.py`, `tests/test_splice_performance.py`;
new tests appended to `tests/test_autopilot.py`, `tests/test_editor.py`, `tests/test_probe.py`,
`tests/test_render_jobs.py`.

The one skip is `test_loudness_meter.py::test_symlinked_part_audio_is_refused`, which needs symlink
privilege this account does not have; the endpoint's symlink refusal is exercised by the code path
it shares with the other readers.

`tests/test_cli.py::_autopilot_episode` also had to pass `join_guard: false` (same continuous-tone
fixture reason as the other suites above).

## Notes for the reviewer

- `GET .../qc` default targets now come from the part's profile rather than the hardcoded
  −16/−1 pair, so `max_true_peak_dbtp` defaults to −1.5 under the `podcast` preset. An explicit
  query parameter is taken verbatim and switches dual-mono compensation off.
- `plan.render.loudness_target_i` now carries the *compensated* target for a mono source, so new
  plan.json files differ from old ones in those two numbers. Nothing reads them at render time
  today; they are recorded so a later reader sees what the part was targeted at.
- The guard's "room tone insertion > gap_max_ms" branch cannot fire through `analyze_joins` today
  (the gap is clamped to `gap_max_ms` before it is reported); it is kept as a defensive check and
  covered by a unit test on a constructed `Join`.
