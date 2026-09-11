# Part C frontend (C1 async render jobs, C3 mute mode, C5 cut list)

Date: 2026-09-12 · Lane: frontend (`web/**`, `docs/AUDIO-EDITOR.md` Edit-only) · Design family: Desk Dense
Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\PART-C-SPEC.md` (C1 Frontend, C3 Editor, C5 Editor)

## What shipped

### C1 — asynchronous, cancellable preview and export

- New module `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\renderJobs.ts`:
  - `startPreviewJob(episode, part, revision, items, render)` posts `.../editor/preview` with
    `Prefer: respond-async`. A 202 returns `{ jobId, blob: null }`; any other success returns
    `{ jobId: null, blob }`, which is the old synchronous path, so the existing Playwright
    assertions (200 + WAV) keep passing against old servers with no branch in the UI.
  - `startExportJob(episode, part, revision)` posts `.../editor/export` and returns the job id.
  - `cutlistUrl(episode, part, "json"|"edl")` builds the plain download URL (C5).
  - `useRenderJob(pollMs = 2000)` subscribes with `createJobEventSource` and polls `fetchJob`
    as a fallback; the poll is also what reads the terminal `result`, so a dropped SSE stream
    delays the answer instead of losing it. Exposes
    `{ jobId, mode, status, progress, result, error, active, start, cancel, reset }`.
    Terminal status closes the stream and clears the interval; unmount does the same.
- `AudioEditorPage`: `render()` submits the job (or keeps the blob when the server answers 200);
  new `exportPart()`; a completion effect loads a finished preview into the player from its media
  URL (`blob: false`, never revoked) and, for an export, writes the status line, bumps the QC
  refresh key and invalidates the `["episode", id]` and `["joins", id, part]` queries.
- Preview tab: Render / Cancel row, a `role="progressbar"` 3 px bar in `--semantic-blue` with the
  percent in tabular figures and the job state in words, plus `role="alert"` on failure and
  `role="status"` on cancel and on the export time.
- Header: `Export part`, disabled unless a snapshot is loaded, the draft is clean, and no job runs.
- `src/api/types.ts`: `JobStateResponse.kind` / `.result`, new `RenderJobResult`.
- `src/api/sse.ts`: `RENDER_STAGES` and `ALL_JOB_STAGES`. Deliberately **not** added to
  `ALL_PART_STAGES` / `ALL_PIPELINE_STAGES`: those drive the stage-grid columns and the skip
  checkbox list, and a render is neither. The reducer already records any stage name, so
  `findActiveStage` reports `render` to the status bar (covered by a new sse-reducer test).

### C3 — mute mode

- `PlanItem.mode?: "cut" | "mute"` plus `PlanItemMode` and `REMOVABLE_KINDS` in `src/api/types.ts`;
  `AutopilotDecision.mode` in `autopilotApi.ts`.
- Inspector row: `Cut / Mute` segmented toggle (two buttons with `aria-pressed`) for cut/filler/repeat.
  Mute writes `mode: "mute"`; Cut writes `undefined`, so a round trip leaves the plan byte-identical
  and `isDirty` returns to false. One `change()` step, undoable.
- Edits rows show a `MUTE` badge; `markFor` returns `tx-mute` (grey strikethrough) instead of
  `tx-cut` for an enabled muted span.
- Queue rows: compact `select.queue-mode` inside the existing actions cell (the grid column count is
  unchanged, which `review-queue.test.tsx` asserts), default from `decision.mode ?? item.mode ?? "cut"`,
  passed to `onToggle(itemId, mode)`. The second argument is optional, so the prop type stays
  backward compatible; the page applies the mode in the same history step as the enable.

### C5 — cut list

- `Download cut list (JSON)` / `(EDL)` anchors in the Preview tab, pointing straight at
  `.../parts/{part}/cutlist?format=...` with a `download` attribute. No blob, no fetch.

### i18n

21 new keys in `src/editor/inspectorMessages.ts` across all five locales (en, zh-TW, zh-CN, ja, ko).
They went there rather than `messages.ts` because that file also carries an unused `editorEs`
catalog typed against the English shape; the inspector catalog is exactly the five shipped locales.

## Verification

| Gate | Before | After |
|---|---|---|
| `npx.cmd tsc -b --force` | 0 | 0 |
| `npx.cmd vitest run` | 360 | **377** (30 files, run three times, stable) |
| `npx.cmd eslint .` | 0 errors | 0 errors (15 pre-existing react-refresh warnings) |
| `npm.cmd run build` | ok | ok |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 7 passed | **8 passed** |
| `npx.cmd impeccable detect` | clean | exit 0, no output |

New tests:

- `web/test/render-jobs.test.tsx` (10): queued → running → progress → done with result; failed with
  the server's reason; cancel through `/jobs/{id}/cancel`; done from polling with no event; stream
  and timer closed on unmount (no further polls); reset to idle; 202 vs 200 preview start; 409 export
  error text; cut-list URL shapes.
- `web/test/editor-draft.test.ts`: "records a mute mode as one undoable, dirty change and clears it
  on the way back".
- `web/test/editor-transcript.test.tsx`: markFor returns `tx-mute`; the pane renders `.tx-mute` on
  both covered words and no `.tx-cut`.
- `web/test/review-queue.test.tsx`: Accept carries `"cut"`; the select turns it into `"mute"`;
  the default comes from the item's recorded mode; no select on a row with no plan item.
- `web/test/sse-reducer.test.ts`: `render` is a job stage, not a pipeline stage.
- `web/e2e/editor.e2e.ts`: new scenario "preview and export render as cancellable jobs, and the cut
  list downloads" — mocked 202, SSE `progress 0.42`, `aria-valuenow="42"`, Cancel → cancelled text and
  no bar, second render → player `src` set to the job's media URL, Export disabled while dirty and
  enabled after Save, export finish line, both cut-list hrefs and `download` names.

## Notes and open issues

- `renderPreview` in `src/editor/api.ts` is now unused by the page but still exported; `checked` was
  exported from the same file so `renderJobs.ts` uses one error rule. Left in place rather than
  deleting an API another lane may still reference.
- `QCPanel` takes `refreshKey`; on a bump it clears the measured report and re-reads the joins. Its
  measurements are local state, not react-query, so this is the invalidation for that panel; the
  queue's `["joins", ...]` query and `["episode", id]` are invalidated through the query client.
- The existing review-queue assertion `onToggle("filler-1")` became `onToggle("filler-1", "cut")`.
  The prop signature is still compatible; only the test's expectation changed.
- Backend not yet present in this checkout: every shape above is mocked, so a divergence in the
  202 body key (`job_id`), the `result` block, or the cutlist query parameter would need a follow-up.
- Not covered by Playwright: the mute UI (unit-tested only) and the status bar showing a render job.
