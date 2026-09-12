# Part D frontend — fix round (review 2026-09-12, HEAD 77b90d4)

Lane: `web/**` + `docs/AUDIO-EDITOR.md` (outside `## API`). No git command run. Backend lane untouched.
Source review: `ops/reports/2026-09-12-review-part-d-frontend.md`.

## State found on entry

Findings 1, 2, 3, 4 and 9 were already implemented in the working tree when this session started
(an earlier, unreported pass of the same fix task), but **none of them had a test**. This round
verified each fix by reading it, pinned every one with a mutation-sensitive test, and then fixed the
remaining low-severity findings.

## Must-fix list

| # | Fix | Where | Test |
|---|---|---|---|
| 1 | 413 on the project backup retries once without `history`; items always saved, `false` returned so the caller knows the stack was dropped | `web/src/editor/api.ts:45-58` | `web/test/editor-api.test.ts` — "retries without the history when the stack pushes the body over the server cap", plus "still fails when the items alone are over the cap" and "raises any other refusal instead of retrying" |
| 2 | `revertItem` runs `protectedConflict` before restoring an `enabled` the saved plan had; throws `"protected"`, caught in `AudioEditorPage.tsx:716` into `editor.protectedError` | `web/src/editor/draft.ts:144-165` | `web/test/editor-draft.test.ts` — "refuses a revert that would re-enable a cut inside protected audio" |
| 3 | The overshoot sentence counts windows in the series (`points.filter(p => Number.isFinite(p.tp) && p.tp > target_tp).length`); `overshootMarks` stays for the drawing only | `web/src/editor/QCPanel.tsx:99-107` | `web/test/qc-panel.test.tsx` — "counts every overshooting window, not the ticks the chart collapses" |
| 4 | `onSeek` passed only while `loudnessVariant === "source"`; the legend's click sentence moved to its own key and shown under the same condition | `web/src/editor/QCPanel.tsx:326,328` | `web/test/qc-panel.test.tsx` — "seeks from a source chart only, never from the edited one" |

Mutation evidence for #3: the same 40-window series through `loudnessScale(…, 600, 140)` +
`overshootMarks` yields **8** marks (measured in a scratch test, since deleted), so the old
implementation printed 8 where the test demands 40.

## Lower-severity findings

- **5 (plural)** — `editor.qc.loudness.overshoots` reworded count-last: `"Windows over the {{ceiling}} dBTP ceiling: {{count}}"` (`inspectorMessages.ts:137`); the four other catalogs already read naturally and were left alone. e2e assertion updated (`web/e2e/editor.e2e.ts:632`).
- **6 (status-bar row)** — the row now wears the sibling badge's pill (`StatusBar.tsx:168`) and clips a long part stem at 24 chars with the full stem in `title` (`StatusBar.tsx:37-42,172-178`). Test: `stage-progress-ui.test.ts` "clips a long part stem to keep the bar narrow, keeping the full name in the tooltip". The helper is module-private so no new `react-refresh` lint warning appears (eslint warnings stay at 21).
- **7 / 10 (docs)** — `docs/AUDIO-EDITOR.md`: status-bar render row and **Stop render** documented in "Preview and export jobs"; "no area fills" reworded to "no fills under the data (the ±2 LU band … is the one tinted area)"; the click-to-seek sentence now says source-only and explains why; the draft-backup budget notes that a project snapshot carries up to 30 past / 10 future item arrays and that a 413 retry drops the stack and keeps the items.
- **8 (`clearActiveRender(null)`)** — `clearActiveRender` now ignores a falsy id (`web/src/api/activeRender.ts:44-52`) and `useRenderJob` remembers the id it published (`renderJobs.ts:112-114,213-233`), because `reset()` drops `state.jobId` before the effect runs and a naive `if (!jobId) return;` alone would have left a stale row after a refused cancel. Test: `render-jobs.test.tsx` "retires only the render it published" (covers both halves).
- **9 (disabled Revert on every row)** — already fixed in the tree: the button renders only for rows present in the saved plan (`AudioEditorPage.tsx:709`).

## Deliberately not changed

- The `.editor-item` `flex-wrap` added for the Revert button (`editor.css:48`) stays: rows still wrap at 390 px and removing it would regress the phone layout.
- `editorEs` dead code (noted by the reviewer as pre-existing) — out of this lane's scope.
- Chunk-size warning from `vite build` — pre-existing, unrelated to Part D.

## Verification (all from `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web`)

| Gate | Result |
|---|---|
| `npx.cmd tsc -b` | exit 0 |
| `npx.cmd vitest run` | 33 files, **438 passed** (baseline before this round: 32 files / 428) |
| `npx.cmd eslint .` | 0 errors, 21 warnings (all pre-existing `react-refresh/only-export-components`) |
| `npm.cmd run build` | built in 2.57 s, exit 0 |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 8/8 passed (38.8 s) |
| `npx.cmd impeccable detect` | exit 0, no findings |

## Files changed this round

- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\api\activeRender.ts:44`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\renderJobs.ts:112,213,233`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\components\StatusBar.tsx:37,168,172`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\QCPanel.tsx:328`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\inspectorMessages.ts:132,137,325,329,512,517,699,705,886,893`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\e2e\editor.e2e.ts:632`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\editor-api.test.ts` (new, 5 tests)
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\editor-draft.test.ts:193`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\qc-panel.test.tsx:204,222`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\render-jobs.test.tsx:141`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\stage-progress-ui.test.ts:216`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\AUDIO-EDITOR.md:36,266,436,448`

## Open

- The lead still owes the commit (this lane never runs git). The backend lane was editing `src/**`
  concurrently; the vitest/Playwright numbers above were measured with that tree in place.
- No unit test asserts `App.tsx` wires `subscribeActiveRender` into `<StatusBar>` (reviewer's gap
  note); still covered only by the Playwright queue scenario, which now runs green here.
