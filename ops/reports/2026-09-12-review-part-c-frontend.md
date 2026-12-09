# Adversarial review — Part C frontend (uncommitted, vs HEAD f986fa8)

Date: 2026-09-12. Reviewer: fresh-context Claude session, read-only. Contract: `docs/PART-C-SPEC.md`.
Scope: `web/**` + `docs/AUDIO-EDITOR.md` working-tree changes only. No repo file was modified.

Verdict: **fix_first** — 4 must-fix (3 medium behaviour bugs + 1 ineffective test). Nothing high.
Gates run here: `npx tsc -b` clean; `npx eslint` on the five changed/new web files clean;
`npx vitest run test/render-jobs.test.tsx test/review-queue.test.tsx test/editor-draft.test.ts
test/editor-transcript.test.tsx test/sse-reducer.test.ts` → 88 passed (5 files). Build and
Playwright were not run, per the review brief.

---

## Findings

### 中 — 1. `Accept all` silently drops the removal mode

`web/src/editor/AudioEditorPage.tsx:652` (`onAcceptMany`), `web/src/editor/ReviewQueue.tsx:232`.
`onAcceptMany(itemIds)` calls `enableMany(current.present, itemIds)` and never writes `mode`, so the
per-row Cut/Mute select and the autopilot decision's recorded `mode` are both lost for bulk accept.
C3 says "Queue Accept respects the row's mode select (default from the decision)"; the single-row
path honours it, the bulk path does not, and the two live side by side in the same tier block.

Fix: pass the modes with the ids (`onAcceptMany(rows: {id, mode}[])`) and fold `updateItem` per id
into the same `change()` so it stays one undo step.

Repro: Queue tab → set a pending auto filler row's select to `Mute` → click `Accept all` → the item
is enabled with no `mode`, renders red in the transcript and carries no MUTE badge.

### 中 — 2. Switching UI language re-fires the export-completion side effects

`web/src/editor/AudioEditorPage.tsx:222-232` — the effect lists `locale` in its dependency array but
`job.status`/`job.result` are still `"done"`/the same object after an export. A locale change re-runs
the `else` branch: `setExportInfo({ time: new Date().toLocaleTimeString(locale), ... })` rewrites the
reported finish time to the current clock, `setQcRefresh(v => v + 1)` throws away the QC measurement
the user just took, and both query invalidations fire again.

Fix: keep the `Date` in state and format it during render (drop `locale` from the deps), or guard the
effect with a ref holding the job id it has already handled.

Repro: run `Export part`, wait a minute, take a QC measurement, switch the language selector →
"Export finished at" jumps to now and the QC report clears.

### 中 — 3. A render job whose polls keep failing never leaves `active`

`web/src/editor/renderJobs.ts:134` (`.catch(() => undefined)`) and `:164-167`. Every `fetchJob`
failure is swallowed by design, but nothing ever gives up: there is no consecutive-failure count and
no deadline, so the hook sits at `status: "queued" | "running"` forever. `job.active` gates both
`Render edited preview` (`AudioEditorPage.tsx:706`) and `Export part` (`:443`), so both stay disabled.
`cancel()`'s failure path only sets `error` and leaves `status` untouched, so Cancel cannot recover
it either. Only a page reload does.

Fix: after N consecutive poll failures (or a wall-clock deadline) transition to `failed` with the last
error; and have the `cancelJob` rejection path call `reset()` rather than only recording the message.

Repro: start a preview render, stop and restart the dashboard server (or delete the job) → the bar
stays at 0 %, `Cancel render` reports an error, Render/Export remain disabled until F5.

### 中 — 4. The "default from the decision" test does not test the decision

`web/test/review-queue.test.tsx:268` — "defaults a row's mode to the mode the autopilot decision
recorded" builds its fixture as `items.map(... { ...item, mode: "mute" })`, i.e. it sets the **plan
item's** mode, which exercises the `row.item?.mode` leg of `modeOf` (`ReviewQueue.tsx:191`). Deleting
`row.decision?.mode` from that chain leaves the test green. The spec'd behaviour (default from the
autopilot decision) is therefore unverified.

Fix: give the fixture an `AutopilotDecision` carrying `mode: "mute"` for a row whose plan item has no
mode, and keep the existing item-level case as a second assertion.

Repro: mentally delete `row.decision?.mode ??` at `ReviewQueue.tsx:191` → suite still passes.

### 低 — 5. The whole progress row is a live region

`web/src/editor/AudioEditorPage.tsx:709` — `role="status"` wraps the label, the progressbar, the
percent and the state word, so every SSE progress frame re-announces the entire group to a screen
reader for the length of a 66-minute render.

Fix: put `role="status"` on the state word alone (or `aria-live="off"` on the container); the
`role="progressbar"` with `aria-valuenow` already carries the percent for AT.

Repro: VoiceOver/NVDA on the Preview tab during a render — continuous re-announcement.

### 低 — 6. `RENDER_STAGES` / `ALL_JOB_STAGES` are dead; the StatusBar still cannot see a render

`web/src/api/sse.ts:68,71` — nothing under `web/src/` imports either constant; the only consumers are
`web/test/sse-reducer.test.ts:163-164`. `web/src/App.tsx:57` subscribes only to
`activeEpisode.job_id`, which is the pipeline `run` job, so a render job's `stage: "render"` events
never reach `findActiveStage`. C1's "so the dashboard StatusBar can show it" is not delivered, and the
test that asserts the constants' contents is tautological.

Fix: either wire the editor's active render job id into the App-level event subscription, or drop the
two constants and the test and record the StatusBar item as deferred.

Repro: run a preview job and watch the global status bar — nothing appears.

### 低 — 7. Mute wins over an overlapping cut in the transcript

`web/src/editor/EditorTranscript.tsx:98` — `items.find(...)` returns the first enabled covering
removal and its `mode` decides the class, so if a mute is listed before an overlapping real cut the
words paint `.tx-mute` grey/struck even though that audio is removed.

Fix: among covering enabled removals prefer a `cut` over a `mute` before choosing the class.

Repro: a plan with an enabled `mode: "mute"` filler at 0–0.5 s listed before an enabled `cut` at
0–1 s → `markFor(0, 0.5, items)` returns `tx-mute`.

### 低 — 8. The export status line never clears

`web/src/editor/AudioEditorPage.tsx:720` — `exportInfo` is cleared only at the start of the next
export (`:403`). After an export the "Export finished at …" line stays in the Preview tab through any
number of later preview renders, next to a preview it does not describe.

Fix: `setExportInfo(null)` at the top of `render()`.

Repro: export, then render a preview → both the preview player and the old export line are shown.

### 低 — 9. `reset()` is exported and tested but never called

`web/src/editor/renderJobs.ts:170`, asserted by `web/test/render-jobs.test.tsx:147`. It is the only
part of the hook's public surface with no production caller — and it is the natural fix for finding 3,
so wire it rather than delete it.

### 低 — 10. The 202 decision is by status code, not content type

`web/src/editor/renderJobs.ts:32` — `response.status === 202`. This matches the backend contract and
the e2e mock, but the brief asked for a content-type decision: a proxy that normalises 202 → 200 would
send the JSON body into `response.blob()` and set the `<audio src>` to an object URL over JSON, which
fails silently.

Fix: `if (response.status === 202 || response.headers.get("content-type")?.includes("application/json"))`.

Repro: replace the 202 in `web/test/render-jobs.test.tsx:164` with 200 and the same JSON body → the
hook takes the blob path.

### 低 — 11. The removable-kind list is duplicated

`web/src/editor/AudioEditorPage.tsx:588` uses the literal `["cut", "filler", "repeat"]` while
`web/src/editor/ReviewQueue.tsx:351` uses `REMOVABLE_KINDS` from `web/src/api/types.ts:129`. Two
places to update when a fourth removable kind appears.

### 低 — 12. `.queue-actions` gains a fourth child with no wrap rule

`web/src/editor/inspector.css:330` — under `@media (max-width: 760px)` the cell becomes
`flex: 1 1 100%` but keeps `flex-wrap` unset. Children now measure roughly 34 + 34 + ~62 + 52 + 12 =
194 px, which still fits the ~350 px available at a 390 px viewport, so there is no horizontal scroll
today; there is also no slack left for a longer translated option label.

Fix: add `flex-wrap: wrap` to the `@media` rule.

### 低 — 13. Two mode writes read `history.present` from the render closure

`web/src/editor/AudioEditorPage.tsx:591` (inspector toggle) and `:646` (queue accept). The pre-change
`onToggle` used `setHistory(current => change(current, toggleEdit(current.present, itemId)))`; the new
code computes the next items from the closure's `history.present` and only the `change()` call is
functional, so two writes inside one React batch would lose the first. Note this is deliberate for the
queue path: `toggleEdit` throws for protected regions and React 18 may defer the updater, so the throw
has to happen outside `setHistory` for the `catch` at `:650` to fire. Keeping it is defensible;
document the trade-off rather than silently regressing the pattern.

### 低 — 14. The stale key is items only, not items + render

`web/src/editor/AudioEditorPage.tsx:142` — `itemsKey = JSON.stringify(history.present)`. Changing the
crossfade curve changes what a render produces (`renderConf()` at `:151` feeds it into the request)
but does not mark an existing preview stale. Unchanged from HEAD (verified with
`git show HEAD:web/src/editor/AudioEditorPage.tsx`), so this is not a Part C regression, but the
acceptance line "stale keyed by items + render" is not actually true today.

### 低 — 15. Save / Save & apply stay enabled during a render job

`web/src/editor/AudioEditorPage.tsx:443-444` — neither is gated on `job.active`. Per C1 a running
`run` excludes a render job, so `Save & apply` during a preview render will come back 409 busy from
the server instead of being prevented in the UI.

### 低 — 16. The export time is the browser's clock, not the job's

`web/src/editor/AudioEditorPage.tsx:226` — `new Date().toLocaleTimeString(locale)` is taken when the
effect observes `status === "done"`, i.e. up to one poll interval (2 s) after the fact, and on an
idle/background tab potentially much later. `JobStateResponse.finished_at` is available and exact.

---

## Areas checked and found clean, and how

- **Unmount cleanup / no setState after unmount** — read `renderJobs.ts:96-112` (`live` ref set false
  and `stop.current()` called in the effect's cleanup), `:120` and `:160` (every `apply` and cancel
  continuation re-checks `live.current` and `current.current === jobId`), `:151` (`stop` closes both
  the event source and the interval). `render-jobs.test.tsx:134` unmounts with `pollMs = 10`, waits
  40 ms and asserts `close` called exactly once and a frozen `fetchJob` call count. Ran it.
- **SSE drop → polling takes over** — `renderJobs.ts:150` starts the interval unconditionally
  alongside the stream, and `:119-131` (`apply`) is the only reader of the terminal `result`, so the
  stream is a latency optimisation, not a dependency. `render-jobs.test.tsx:123` reaches `done` with
  no event at all.
- **202 vs 200 path, blob ownership** — `AudioEditorPage.tsx:212` revokes only when `preview.blob` is
  true; `:395` is the only place that sets `blob: true`; `:225` sets `blob: false` for a job URL.
  `render-jobs.test.tsx:162,176` cover both responses.
- **Progress / Cancel state machine** — `renderJobs.ts:83-87` maps all five server statuses;
  `:126` pins progress to 1 on done; `:130`/`:162` halt on any terminal status; `:178` derives
  `active`. Covered by the first three hook tests.
- **Export gated on saved-and-clean, and the post-export refresh** — `AudioEditorPage.tsx:443`
  (`disabled={busy || backupPending || !snapshot || dirty || job.active}`), `:401` re-checks in the
  handler, `:227-230` bumps `qcRefresh` and invalidates `["episode", id]` and `["joins", id, part]`.
  `QCPanel.tsx:54-58` drops `report`/`variant` and refetches joins on `refreshKey`;
  `ReviewQueue.tsx:101` is the real consumer of the `["joins", …]` key; `AudioEditorPage.tsx:35`
  recomputes `exported` (which gates `Check export`) from the invalidated episode query.
- **Cut/Mute undoable + dirty + backup** — `editor-draft.test.ts:85` asserts `updateItem` → `change`
  → `undo`/`redo` round trip and that clearing back to `mode: undefined` makes `isDirty` false again;
  `backupIdentity` at `:146` is built from `itemsKey`, so a mode change re-arms the project backup.
- **`onToggle` back-compat** — `ReviewQueue.tsx:21` makes `mode` optional and
  `AudioEditorPage.tsx:647` skips `updateItem` when it is absent; the pre-existing "accepts one row"
  test was updated to the two-argument call and still passes.
- **Cut-list links are plain anchors** — `AudioEditorPage.tsx:728-729` are `<a href>` with a `download`
  attribute onto `cutlistUrl()` (`renderJobs.ts:53`); no `fetch`, no `URL.createObjectURL`, no blob.
- **Five locales** — the 18 new keys are present in `inspectorEn`, `inspectorZhTW`, `inspectorZhCN`,
  `inspectorJa`, `inspectorKo`; `InspectorMessages` is a mapped type over `inspectorEn`, so a missing
  key is a `tsc` error and `npx tsc -b` is clean. `t(key, params)` accepts
  `Record<string, string | number>` (`web/src/i18n/context.tsx:28`), which matches both
  `{ percent }` and the `exportInfo` object.
- **Desk Dense / guardrails** — every new custom property resolves in `web/src/styles/tokens.css`
  (`--font-size-xs: 11px`, `--semantic-blue: #4C8DFF`, `--border-subtle: 1px solid rgba(…,.1)`,
  `--text-muted: #8B93A1` ≈ 5.6:1 on `--surface-bg`); the bar is a 3 px `--semantic-blue` fill with no
  radius, shadow, card or icon; percent and the export line use `font-variant-numeric: tabular-nums`;
  `grep "—"` over `inspectorMessages.ts` returns nothing (no em-dashes in UI copy).
- **390 px** — `.render-job` and both `.editor-toolbar` rows are `flex-wrap: wrap`
  (`editor.css:2,120`); `.render-bar` is `flex: 1 1 120px` with `max-width: 220px`, so it shrinks
  rather than pushing the row. Only the queue actions cell is tight (finding 12).
- **docs/AUDIO-EDITOR.md vs the UI** — the new "Preview and export jobs", "Removal mode: cut or mute"
  and "Cut list export" sections match the built behaviour, including the `Cancel render` label, the
  tabular percent, the QC drop-and-refetch, and the cut list coming from the saved plan. The frontend
  lane's `## API` section was not touched (the edited bullet sits above that heading). One gap worth
  a line: the docs say the cut list reflects the saved plan, but the UI gives no hint when the draft
  is dirty — the links are neither disabled nor annotated.

## Test-validity spot checks (3)

1. `web/test/render-jobs.test.tsx:134` "closes the event stream and the poll timer when the editor
   unmounts" — **valid**. It fails if either cleanup is removed: `close` count catches the event
   source, the frozen `fetchJob` count catches the interval, and `pollMs = 10` with a 40 ms wait
   gives four missed polls of margin. Gap: it does not assert "no setState after unmount" directly,
   but with the interval cleared and the stream closed there is no caller left to try.
2. `web/test/review-queue.test.tsx:268` "defaults a row's mode to the mode the autopilot decision
   recorded" — **invalid for its claim**; see finding 4. It covers `row.item?.mode`, not
   `row.decision?.mode`. Related weakness: `:278` "offers no mode select on a row that is not a
   removal" picks `ai:30-40`, a row with no plan item at all (its own comment admits it), so the
   `REMOVABLE_KINDS` guard at `ReviewQueue.tsx:351` is never exercised.
3. `web/test/editor-draft.test.ts:85` "records a mute mode as one undoable, dirty change" — **valid
   for the draft primitives, not for the UI**. It calls `updateItem`/`change`/`undo`/`redo`/`isDirty`
   directly; its comment says "Exactly what the inspector's Cut/Mute toggle does", which is an
   assertion about code it does not run. The inspector toggle at `AudioEditorPage.tsx:589-598` has no
   unit coverage and no e2e coverage, so a wrong argument there (e.g. writing `"cut"` instead of
   `undefined`) would ship green.

## Playwright scenario

`web/e2e/editor.e2e.ts:631` asserts behaviour, not markup: `aria-valuenow="42"` derived from a real
SSE frame carrying `progress: 0.42`; cancel flips the mock's server-side job record to `cancelled`
(asserted) and removes the bar; the second job's `result.url` lands on the `<audio src>` with no blob;
`Export part` is enabled → disabled after a cut → enabled after Save, and the export request carries
the current `revision`; both cut-list `href`s and `download` attributes. The two original preview
tests still cover the synchronous 200 path. Not asserted anywhere end to end: the mute UI (badge,
`.tx-mute`, queue select) and the QC/Joins refresh after an export. Timing note: the app's default
`pollMs` is 2000 and the test flips `jobs["job-2"].status` right before a 5 s `expect` — it passes
with ~2.5 s of margin, so it is fine but not generous.

## Must fix before commit

1. `onAcceptMany` must carry the removal mode (finding 1).
2. Drop `locale` from the export-done effect deps / guard by handled job id (finding 2).
3. Give a repeatedly-failing job a terminal state, and let a failed cancel reset the hook (finding 3).
4. Rewrite `review-queue.test.tsx:268` to actually set an `AutopilotDecision.mode`, and add a
   `REMOVABLE_KINDS` case using a non-removable row that has a plan item (finding 4).

Everything else (5-16) is safe to ship and worth a follow-up task.
