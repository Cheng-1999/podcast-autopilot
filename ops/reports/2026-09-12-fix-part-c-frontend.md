# Fix round — Part C frontend (review of 2026-09-12, uncommitted, HEAD f986fa8)

Lane: `web/**` + `docs/AUDIO-EDITOR.md` (Edit-only, `## API` untouched). No git commit/stash/checkout run.
Source review: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\ops\reports\2026-09-12-review-part-c-frontend.md`.

## Must-fix (4/4 done, each pinned by a test that fails on the old behaviour)

### 1. `Accept all` dropped the removal mode
- `web/src/editor/draft.ts:54-72` — `enableMany(items, ids)` replaced by
  `acceptRows(items, rows: {id, mode?}[])`: enable + write the mode in one pass, so one `change()` is
  one undo. `"cut"` is cleared, not stored (a never-muted plan stays byte-identical to the saved one).
  `enableMany` is gone rather than left as a second, weaker entry point.
- `web/src/editor/ReviewQueue.tsx:22-24` prop is now `(rows: QueueAccept[]) => void`;
  `:157-159` `pendingAuto` carries `modeOf(row)` per row; `:57-59` new `isRemovable()` helper is the
  single reader of `REMOVABLE_KINDS` (also used at `:362` and `:375`), killing the duplicated literal
  (finding 11) together with `web/src/editor/AudioEditorPage.tsx:600`.
- `web/src/editor/AudioEditorPage.tsx:666-679` folds both into one `change()`.
- Pinned by: `editor-draft.test.ts` "carries each accepted row's removal mode into the same undoable
  step"; `review-queue.test.tsx` "carries each row's removal mode into accept all" and "carries the
  decision's mode into accept all when the row was left alone"; e2e "autopilot queue tiers …" now
  selects Mute before **Accept all auto** and asserts the `MUTE` badge in the Edits list.
- Mutation check: `acceptRows` reduced to `return enabled;` → 1 vitest failure + the e2e fails
  (`.editor-items .editor-badge` never appears). Note: the e2e runs `vite preview` over `dist`, so a
  mutation check there needs `npm run build` first.

### 2. A language switch re-fired the export-completion effect
- `web/src/editor/AudioEditorPage.tsx:93-96` `exportInfo` now holds `{ at: Date, flagged }`;
  `:748` formats with `locale` at render. `:104-105` + `:230-233` a `handledJob` ref makes the effect
  run once per finished job id; `locale` is out of the dependency array (`:243`).
- Pinned by: e2e "preview and export render …" — after the export it counts `GET /api/episodes/jobs-test`,
  switches en → zh-TW → en, requires the English line to be byte-identical and the call count unchanged.
- Mutation check: guard removed and `locale` put back in the deps → `expected 2, received 4`.

### 3. A job whose polls keep failing never left `active`
- `web/src/editor/renderJobs.ts:88-92` `MAX_POLL_FAILURES = 5`; `:143-157` counts *consecutive*
  `fetchJob` rejections and goes terminal (`status: "failed"`, last error) on the fifth, halting the
  stream and the timer. A single failure still means nothing and the counter resets on any good read.
- `:184-188` `reset(error?)` keeps a message on the idle state; `:190-202` a refused `cancelJob` now
  calls it, so Render / Export / Save & apply come back without F5.
- `web/src/editor/AudioEditorPage.tsx:744-746` shows an idle-with-error as an alert (an idle hook with
  a message is a job the editor gave up on). `reset()` therefore has a production caller (finding 9).
- Pinned by: `render-jobs.test.tsx` "gives up on a job whose polls keep failing instead of waiting
  forever", "keeps following a job across a single failed poll", "returns to idle when the cancel
  itself is refused, so the buttons come back".
- Mutation check: `MAX_POLL_FAILURES = 1e9` → the give-up test fails (3 s timeout).

### 4. The "default from the decision" test did not test the decision
- `web/test/review-queue.test.tsx:273-287` now mocks an `AutopilotDecision` with `mode: "mute"` on a row
  whose plan item has no mode (and asserts the item has none), with the old item-level case kept as
  "falls back to the plan item's mode when the decision recorded none" (which asserts the decision has
  no mode). Deleting `row.decision?.mode ??` from `ReviewQueue.tsx:200` now fails 2 tests.
- Fixture gained `protect-1` (a plan item + a review-tier decision, kind `protect`) so
  "offers no mode select on a row that is not a removal" exercises the removable-kind guard on a row
  that *does* have an Accept button; "accepts a non-removable row with no mode at all" asserts
  `onToggle("protect-1", undefined)`. Group count for `review` updated 1 → 2.

## Also fixed (low)

- 5. `role="status"` moved off the progress container onto the state word (`AudioEditorPage.tsx:737-741`).
- 7. `EditorTranscript.tsx:97-101` prefers a covering enabled **cut** over an overlapping mute, so removed
  audio is never painted grey. Pinned: `editor-transcript.test.tsx` "paints words red when a cut and a
  mute both cover them".
- 8. `AudioEditorPage.tsx:400-403` clears `exportInfo` when a new preview render starts.
- 10. `renderJobs.ts:32-36` takes the job-id path on 202 **or** an `application/json` content type.
  Pinned: `render-jobs.test.tsx` "reads the job id from a JSON body even when a proxy normalises 202 to 200".
- 11. See must-fix 1 (`REMOVABLE_KINDS` is now read in one place per file).
- 12. `inspector.css:330-332` `flex-wrap: wrap` on `.queue-actions` under `@media (max-width: 760px)`.
- 15. `AudioEditorPage.tsx:457-459` **Save & apply** is disabled while a render job is active (a running
  render excludes a pipeline run server-side, so the 409 is prevented rather than reported). Plain
  **Save** stays enabled: render jobs do not reserve the editor.
- Unrelated flake found while running the gate: `web/test/ai-review-history.test.tsx:194-216`
  ("shows damaged state for unreadable run record") raced the run-record query — one microtask was not
  enough on a loaded machine (observed 1 failure in 3 runs *before* any of my edits were in the assertion
  path; the file imports nothing this lane changed). Replaced with a bounded poll; 5/5 green after.

## Deliberately not fixed

- **6 — `RENDER_STAGES` / `ALL_JOB_STAGES` dead, StatusBar cannot see a render.** The editor owns the
  render job id and `web/src/App.tsx:57` subscribes to `activeEpisode.job_id`; wiring them needs
  app-level shared state and touches `App.tsx` / `StatusBar.tsx`, which the other lane is editing in
  this same checkout. Left for a follow-up task (the C1 line "so the dashboard StatusBar can show it"
  is still undelivered, and `sse-reducer.test.ts:163-164` is still the constants' only consumer).
- **13 — two mode writes read `history.present` from the closure.** Kept on purpose and now commented at
  `AudioEditorPage.tsx:666-672`: `toggleEdit`/`acceptRows` throw for protected regions, and React 18 may
  defer a functional updater, so the throw has to happen outside `setHistory` for the `catch` to fire.
- **14 — stale keyed by items only, not items + render.** Pre-existing at HEAD (the review verified this),
  no test covers crossfade-curve-vs-preview staleness, and changing `itemsKey` also moves the project
  backup identity and the chapter-notice reset. Needs its own task with its own test.
- **16 — export time is the browser's clock.** `JobStateResponse.finished_at` is a bare number with no
  documented unit and no other consumer in `web/`; guessing s vs ms would ship a wrong timestamp. The
  reported instant is at least stable now (fix 2). Backend lane owns the field's contract.

## Docs

`docs/AUDIO-EDITOR.md` (Edit-only, `## API` untouched): Accept all carrying each row's mode; cancel /
poll-failure recovery re-enabling the three buttons; and the cut-list links being one save behind a
dirty draft with nothing in the UI saying so (the gap the review named).

## Gates

| gate | before | after |
|---|---|---|
| `npx.cmd tsc -b` | 0 | 0 |
| `npx.cmd vitest run` | 377 passed / 30 files | **387 passed / 30 files** |
| `npx.cmd eslint .` | 0 errors, 15 warnings | 0 errors, 15 warnings (all pre-existing `react-refresh`) |
| `npm.cmd run build` | 0 | 0 |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 8 passed | 8 passed |
| `npx.cmd impeccable detect` | clean | clean |

New tests: +10 (3 render-jobs, 4 review-queue, 1 editor-draft, 1 editor-transcript, and one review-queue
case split in two), plus two new e2e assertions inside existing scenarios.
