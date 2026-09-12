# Part D: splice-quality guard, loudness presets, cross-session undo, loudness meter, performance, status

Status: contract for concurrent implementation. Date: 2026-09-12. Owner: lead session.
Builds on `docs/AUTOPILOT-SPEC.md`, `docs/SPLICE-EDITORIAL-SPEC.md`, `docs/PART-C-SPEC.md`.
HEAD at writing: 77b90d4. Baseline: pytest 883, vitest 387, Playwright 8/8, tsc/eslint(0)/build/impeccable clean.
Ownership, reporting and verification rules as in the earlier specs (backend: `src/**`, `tests/**`,
`docs/API.md`, `docs/AUDIO-QC.md`, `profiles/*.example.yaml`; frontend: `web/**`, `docs/AUDIO-EDITOR.md`
outside `## API`). API shapes come from this document. Never `git commit`.

---

## D1 — Splice-quality guard in the autopilot (survey rec. 2)

An `auto` decision must also sound right. Before the mode gate, the engine runs
`splice.analyze_joins` on the candidate plan (all candidates that survived rules 1–5 enabled
together, one analysis call, not one per candidate) and reads each candidate's join:
- `speech_at_boundary`-style evidence available before render: no silence found on either side
  of the refined span (`rules` contain both "no silence within the window before" and "after"),
  or the refined span had to be clamped to the next join, or `gap_source == "none"` for a
  non-filler cut → demote to `review` with rule `join quality: <reason>`.
- Revised 2026-09-12 (fix round 中-2): the room-tone branch was unreachable because the gap is
  clamped to `gap_max_ms` before it is reported; the rule now demotes a candidate whose join keeps
  a natural pause longer than `gap_max_ms` because the word guard blocked the trim.
- Record the predicted join summary on the decision: `join: {refined, gap_ms, gap_source,
  crossfade_ms, predicted_flags: [...]}`.
Config: `autopilot.join_guard: true|false` (default true). `splice.enabled: false` → guard skipped
with rule `join guard off`. Tests: candidate between two words with no pause → review; same
candidate with a pause → auto; guard off → auto; one analysis call per run (mock counts).
Frontend: Queue rows show the predicted gap/crossfade in the rules `<details>` (backend data only;
no new component).

## D2 — Loudness presets, true-peak rule, dual-mono compensation (survey rec. 3, 4)

- `profiles`: new top-level `loudness.preset: podcast|spotify|apple|youtube|ebu|custom`
  (default `podcast` = −16 LUFS / −1.5 dBTP; spotify −14 / −1; apple −16 / −1; youtube −14 / −1;
  ebu −23 / −1; custom uses the explicit `loudness_target_i/tp`). Explicit `loudness_target_*`
  values override the preset when present (custom); otherwise the preset fills them so every
  consumer (`voice_chain`, `assemble`, `plan.render`, `qc` targets) sees one pair of numbers.
- True-peak rule: when the chosen integrated target is above −23 LUFS the ceiling is at most
  −1 dBTP; at or below −24 LUFS at most −2 dBTP (EBU R128 s1); a stricter explicit value wins.
  Validation error text names the rule.
- Dual-mono compensation: `loudness.dual_mono_compensation` (**default false**, opt-in). Once on, a mono part or
  episode is measured by `ebur128` as if it were dual-mono (+3 LU perceived); when the output is
  mono, the effective integrated target is lowered by 3 LU (−16 → −19) for `clean` and `assemble`,
  and the QC endpoint reports `target_loudness_lufs` after compensation with
  `dual_mono_compensated: true`. Receipts record `loudness.preset`, `target_i_effective`,
  `dual_mono_compensated`. Revised 2026-09-12: the default is **false**, because the platforms measure the
  delivered file and a mono file is measured as mono (the -3 LU correction is an Auphonic option, not a
  requirement); compensating by default reported every existing -16 LUFS mono export as non-compliant.
  Tests that assert −19 on a mono fixture must now set `dual_mono_compensation: true` explicitly.
- `GET /api/loudness/presets` returns the table (name, i, tp, note) for the UI; the New Episode
  wizard and Run controls are out of scope; the Deliverables page shows the preset used (from the
  episode receipt) — frontend reads it from the existing receipt fetch.

## D3 — Cross-session undo (survey rec. 8)

- The project draft backup (`PUT .../editor/draft-backups`) gains an optional `history` field:
  `{"past": [items…], "future": [items…]}` bounded to the newest 30 past and 10 future snapshots,
  each snapshot ≤ the existing 4 MB cap in total; the server stores it inside the same
  content-addressed draft snapshot (no new files). `GET .../editor/history/{version}?drafts=true`
  returns `history` when present.
- Editor: when a project draft is restored (Restore draft or Load into draft with drafts=true),
  its `history` is restored too, so Undo works across a reload/browser change. The tab-local
  sessionStorage draft also carries the bounded history. Undo stack limit rises from 100 to 200
  in memory. Per-item revert: the Edits list row gets `Revert` (restore that item's saved state
  from the snapshot: enabled/mode/gain/fades/splice) as one undoable change.
- Tests: backup round trip with history; bound enforcement (31 past → 30); restore then Undo
  returns the pre-restore items; Revert row.

## D4 — Loudness meter (survey rec. 9)

- Backend: `GET .../parts/{part}/loudness?variant=source|edited` runs `ffmpeg -af ebur128=peak=true`
  once, parses the per-100 ms lines (M, S, I, LRA, FTPK) into a downsampled series (max 2,000
  points; momentary/short-term in LUFS, integrated running value, true-peak per window), plus the
  final integrated/LRA/true peak; cached per (file sha, variant) in `parts/<part>/loudness-<variant>.json`
  (invalidated by sha). 404 for a missing export. Rejects symlinks like the other readers.
- Frontend: QC tab "Loudness" section: a flat canvas chart (Desk Dense: 1 px lines, gridlines at 8 %,
  no fills) of short-term (3 s) and momentary (400 ms) loudness over time with the target line
  and the ±2 LU band, true-peak overshoots marked in red on the time axis, integrated / LRA /
  max true peak / target delta as a four-cell mono stat row; click on the chart seeks. Fetched on
  demand (button), never on mount. Unit test the series → pixel mapping and the overshoot markers.

## D5 — Performance

- `splice.analyze_joins`: cluster joins whose ±2 s windows overlap or lie within 4 s of each
  other into one decode (`decode_pcm_s16le_mono` per cluster), slice in memory; deterministic
  results identical to the per-join path (test: same plan, both paths, identical joins). Target:
  200 synthetic cuts on a 60-minute synthetic file analysed with ≤ 40 decodes.
- Preview render jobs skip `measure_joins` unless `?measure=true`; export always measures.
  `GET /jobs/{id}` result carries `measured: bool`.
- `probe_audio` results used by splice/loudness are cached per (path, size, mtime) in-process.

## D6 — Status and stage lists

- `web/src/api/sse.ts` stage lists gain `plan-repeats`, `autopilot` (pipeline) and `render`
  (job kind); StageGrid shows the two pipeline stages in order; StatusBar shows a running render
  job as `Rendering <part> NN%` with its Cancel; both localized in five catalogs.
- Tests: reducer with autopilot/plan-repeats events; StatusBar render-job row; e2e queue scenario
  asserts the StatusBar line during the mocked async preview.

---

## Sequencing
One workflow: backend lane in the order D1, D2, D5, D4, D3(server side); frontend lane in the order
D6, D3(client), D4(chart), D2(preset on Deliverables), D1(rules display). Then fresh-context
adversarial review per lane, then a fix round. Lead verifies on EP5 (autopilot run with the guard,
loudness meter on the export, undo after reload) and commits per slice.
