# Adversarial review — Part D frontend (uncommitted, HEAD 77b90d4)

Reviewer: fresh-context Claude session, 2026-09-12. Read-only; no repo file changed except this report.
Scope: `web/**` + `docs/AUDIO-EDITOR.md` working-tree changes against `docs/PART-D-SPEC.md`.
Verification run: `npx tsc -b` (clean), `vitest run` on the 9 named files — 163 tests, all pass
(loudness-chart 11, editor-draft 19, editor-recovery 6, sse-reducer 12, qc-panel 32, review-queue 44,
render-jobs 16, stage-progress-ui 18, deliverables-page 5). Playwright not run (out of scope by brief).

Verdict: **fix_first** — four fixes below, then commit.

---

## Findings

### 1. 高 — project draft backup can now 413 and lose the backup entirely
`web/src/editor/api.ts:40-45` (`backupProjectDraft`) attaches `boundHistory(history)` to every PUT with
no size fallback, while the server (`src/podcast_autopilot/server/editor.py:354-362`) rejects the whole
document at 4 MB with `413 "Draft exceeds the 4 MB backup limit"`. The tab-local path deliberately has a
fallback (`AudioEditorPage.tsx:30-34`: drop `history`, keep the items); the network path does not, so a
plan large enough that 31 snapshots exceed the cap loses the *entire* project backup — a pre-existing,
working crash-recovery feature — and shows a permanent "backup failed" banner after every edit.
- Fix: catch the 413 (or measure `JSON.stringify(payload).length`) and retry once without `history`,
  mirroring the sessionStorage fallback.
- Repro: open a part whose plan has ≈1200+ items (~110 B each × 31 snapshots ≈ 4.1 MB), make one edit,
  wait for the 1.5 s debounce → PUT `.../editor/draft-backups` returns 413; before this change it saved.

### 2. 中 — `Revert` re-enables a row without the protected-region check
`web/src/editor/draft.ts:450-462` (`revertItem`) assigns `enabled` straight from the saved plan, bypassing
the overlap guard that `toggleEdit` (`draft.ts:81-87`) enforces for every other way of enabling a row;
the button in `AudioEditorPage.tsx:85-91` has no guard either (`canRevertItem` only diffs fields).
The draft can then hold an enabled cut inside an enabled `protect` region — a state the UI's own rules
forbid — and the failure only surfaces later as audit error `item <id>: cut overlaps protected audio`
(`src/podcast_autopilot/audit.py:214-218`) on save/preview.
- Fix: run the same overlap test in `revertItem` (throw `"protected"`, caught into `editor.protectedError`)
  or make `canRevertItem` return false for that case.
- Repro: take a saved plan with an enabled cut at 10–12 s → uncheck it → mark 10–12 s as protected
  (allowed, the cut is disabled) → click `Revert` on the cut row → cut is enabled over protected audio;
  Save and apply then fails 422.

### 3. 中 — the overshoot count is neither the window count nor the ticks drawn
`web/src/editor/QCPanel.tsx:190-193` computes the count from `overshootMarks(...)` on a **nominal**
600×140 scale, i.e. after per-pixel collapsing (`LoudnessChart.tsx:90-105`). The copy says
`"{{count}} windows over the {{ceiling}} dBTP ceiling"` (`inspectorMessages.ts:571`), but a run of 40
consecutive overshooting windows prints `1`, and at the real inspector width (≈340 px at 390 vw, wider on
desktop) the number of red ticks actually drawn differs from the printed number.
- Fix: for the text use `loudness.points.filter(p => Number.isFinite(p.tp) && p.tp > loudness.target_tp).length`;
  keep `overshootMarks` for the drawing only.
- Repro: feed a series with 40 consecutive `tp > target_tp` windows → the line reads "1 windows".

### 4. 中 — clicking the chart in the `edited` variant seeks the wrong place
`QCPanel.tsx:237` → `AudioEditorPage.tsx:744` → `seek()` (`AudioEditorPage.tsx:260-266`) sets
`audio.currentTime` on the **source** transport, but the series can be measured on the exported file
(`variant=edited`), whose timeline is the source minus every applied cut. A click at 20:00 on an edited
chart lands minutes away in the source. `docs/AUDIO-EDITOR.md:441` promises "Clicking the chart moves the
playhead to that second", which is true only for `source`.
- Fix: pass `onSeek` only while `loudnessVariant === "source"` (the chart already no-ops without it), or
  map edited-time → source-time through the enabled removals.
- Repro: export a part with cuts, QC → Loudness → variant `edited` → Measure → click mid-chart; the
  playhead lands at the edited second, not at the corresponding source second.

### 5. 低 — no plural form on the overshoot line
`inspectorMessages.ts:571` (en) and the e2e assertion `web/e2e/editor.e2e.ts:156` enshrine
`"1 windows over the -1.0 dBTP ceiling"`. Reword ("Windows over the -1.0 dBTP ceiling: 1") or branch on
count, in all five catalogs.

### 6. 低 — status-bar render row: style drift and an unbounded part name
`web/src/components/StatusBar.tsx:110-131`. The sibling job badge is a pill
(`borderRadius: var(--radius-max)`, line 179); the new row is a square 1 px box — defensible under Desk
Dense, but the two now disagree inside one bar. `renderJob.part` is printed unbounded with no
`min-width:0`/ellipsis, so a long part stem widens the bar (the header wraps, so no page scroll). The
e2e cancels the render before the 390 px check, so the row is never measured at phone width.

### 7. 低 — docs lag the UI in two places
`docs/AUDIO-EDITOR.md:258-268` still describes preview/export progress and Cancel as living in the
Preview tab only; the new status-bar row and its **Stop render** are undocumented (D6 is user-visible).
`docs/AUDIO-EDITOR.md:435` says "no area fills" while `LoudnessChart.tsx:150-152` fills the ±2 LU band
(`fillRect`, alpha 0.08) — intended, but the sentence should say "no fills under the data".

### 8. 低 — `clearActiveRender(null)` clears whichever render is published
`web/src/editor/renderJobs.ts:910-913`: when the hook is idle `state.jobId` is null, and
`clearActiveRender` (`api/activeRender.ts:46-51`) skips its owner check for a falsy id, so an idle hook
retires a row it does not own. Harmless with one editor per tab; make the guard `if (!jobId) return;`
if a second publisher is ever added.

### 9. 低 — a disabled `Revert` on every row
`AudioEditorPage.tsx:85-91` renders the button for every item including `keep` rows, where it is
permanently disabled; `editor.css:48` had to add `flex-wrap` to `.editor-item` to fit it. Consider
rendering it only when the row exists in the saved plan.

### 10. 低 — draft-backup disk budget now spends ~30× faster
Each project snapshot carries up to 30 past + 10 future item arrays inside the same file
(`server/editor.py:351-362`). `docs/AUDIO-EDITOR.md:33-37` still states "1000 snapshots/256 MB per part;
nothing is automatically deleted" without noting that the per-snapshot size grew by an order of
magnitude. One sentence in the D3 doc update would cover it.

---

## Areas checked and found sound (with method)

- **D6 stage list**: `ALL_PART_STAGES` (`api/sse.ts:54-64`) now matches `run.py:35 STAGE_ORDER` name for
  name and in order; both new names are honoured by `--skip` (`run.py:452`, `run.py:503`), which matters
  because `RunControls.tsx:159` builds the skip menu from `ALL_PIPELINE_STAGES`; `render` stayed out of
  the pipeline lists. StageGrid prints raw stage names, so no new message key is owed. 12 reducer tests pass.
- **Five-catalog localisation**: `SUPPORTED_LOCALES` is exactly 5 (`i18n/types.ts:1`); ja/ko/zh-CN/zh-TW are
  typed `Record<MessageKey, string>` and the inspector catalogs `InspectorMessages`, so `tsc -b` passing is
  proof of completeness. Spot-read all five for `status.render`, `status.renderCancel`,
  `deliverables.loudnessPreset/dualMono`, `editor.revert*`, `editor.qc.loudness.*`, `editor.queue.join*`.
  (`editorEs` exists but `es` is not a supported locale — pre-existing dead code, untouched.)
- **D3 backward compatibility**: `recovery.ts:820-827` drops a damaged/oversized stack and keeps the items;
  `restoreHistory` with no stored stack is provably equal to the old `change()` (asserted directly in
  `editor-draft.test.ts`); server returns `history` only for `drafts=true` (`server/editor.py:331-340`).
- **D3 bounds**: 200 in memory (`draft.ts:385`, `change` slices to `HISTORY_LIMIT-1`), 30/10 stored on both
  sides (`draft.ts:390-403`, `server/editor.py:46-48`), re-bounded again on read.
- **D2 receipt compatibility**: `DeliverablesPage.tsx:44-46,116-122` renders the line only when
  `receipt.loudness.preset` is present, and shows `-` for a missing `target_i_effective`; the
  "receipt written before presets" case is covered and also asserts the rest of the panel still rendered.
- **D4 pixel mapping**: re-derived the inset arithmetic by hand (600×140 → plot x 44…592, y 8…124) and it
  matches the assertions; clamping, the silence floor, the single-point series and the divide-by-zero
  guard are all exercised. Grid values are filtered to the axis and sorted.
- **D1 join summary**: rendered inside the existing `queue-why` `<details>`, guarded by `decision?.join`,
  unknown `gap_source` passed through rather than hidden; backend always writes all five join fields
  (`autopilot.py:343-347`), so no undefined-index risk on a present `join`.
- **390 px**: header (`StatusBar.tsx:93`) and `.editor-item` wrap; `.qc-loudness-stats` drops to two
  columns (`inspector.css:546`); the canvas is `width:100%` inside a `min-width:0` parent and is sized
  from `parentElement.clientWidth`, so it cannot force a scroll; the e2e asserts
  `scrollWidth <= innerWidth` on the QC tab with the chart present.
- **e2e asserts behaviour, not markup**: the queue scenario drives Measure loudness (and proves
  `loudnessRequests === 0` before the click), reads the four stats and the overshoot attribute, starts a
  real async preview, asserts `Rendering voice 42%` in the status bar, stops it from there and checks the
  job was cancelled once and `saves === 0`; the editor scenario asserts undo depth 2 → 1 → 2 across a
  reload, and Revert → Undo on a real row.

## Test-validity spot checks (3)

1. `loudness-chart.test.ts` "ignores silence so one gap does not flatten the chart" — **valid**.
   Mutation-sensitive: delete the `value <= SILENCE_FLOOR` guard in `loudnessScale` and `lo` becomes -170,
   failing the `[-23, -9]` assertion. It tests the behaviour, not the constant.
2. `render-jobs.test.tsx` "publishes the live render to the status bar and retires it when it ends" —
   **valid**. Goes through the real `activeRender` module (not a mock), covers publish → progress →
   cancel-from-the-bar → retire, and separately the done path. Removing the publishing effect fails at the
   first `toMatchObject`; removing the clear-on-terminal fails at the last assertion.
3. `qc-panel.test.tsx` "measures nothing until asked, then keeps the series" — **valid**. Asserts
   `fetchLoudness` uncalled on mount *and* after a QC check (the on-demand rule of D4), then that the
   canvas appears only afterwards. It would fail on any eager fetch.
   Gap worth noting: no unit test asserts `App.tsx` wires `subscribeActiveRender` into `<StatusBar>` —
   `stage-progress-ui.test.ts` hands the prop in by hand. That wiring is covered only by the Playwright
   queue scenario, which was not run here.

## Must fix before commit

1. Finding 1 — retry the project backup without `history` on 413 (or pre-measure the body).
2. Finding 2 — `Revert` must honour protected regions.
3. Finding 3 — count overshooting windows for the text, not pixel-collapsed marks at a nominal width.
4. Finding 4 — do not seek from an `edited`-variant chart into the source transport.
