# Fix pass — Part A editorial frontend review findings

Date: 2026-09-11. Lane: frontend (`web/**`, `docs/AUDIO-EDITOR.md`). Source review:
`C:\Users\a8878\OneDrive\桌面\podcast-autopilot\ops\reports\2026-09-11-review-editorial-frontend.md`.
Contract: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\SPLICE-EDITORIAL-SPEC.md` → "Frontend (Part A)".
No `git commit` / `stash` / `checkout` was run. Backend files untouched (another lane owns them).

## Findings, one by one

### 1 · HIGH — editorial badge broke the queue row grid. Fixed.

The badge and the severity ticks were direct children of `.queue-row`, a six-track grid, so a badged
row auto-placed everything one or two tracks right and dropped `.queue-actions` into an implicit
second row inside the 44px kind track.

- `web/src/editor/ReviewQueue.tsx:283` — badge + ticks now live inside one `<span className="queue-mark">`
  that is rendered on **every** row, empty or not.
- `web/src/editor/inspector.css:51` — seventh track added:
  `grid-template-columns: 112px 44px 92px minmax(0, 1fr) 124px 80px 184px;`
- `web/src/editor/inspector.css:80` — `.queue-mark` cell (flex, `min-width: 0`, `overflow: hidden`).
- `web/src/editor/inspector.css:328` — under 760px the row is flex, so `.queue-mark:empty { display: none }`
  is applied there only; hiding it in grid mode would shift every track and reintroduce the bug.

A detail the review did not mention: `.queue-why` (`inspector.css:167`) is an eighth child that spans
`grid-column: 1 / -1` on purpose. The invariant is therefore "children minus `.queue-why` == track
count", and that is what the new test asserts.

Test: `web/test/review-queue.test.tsx` → *"keeps every queue row on the grid's own track count, badged
or not"*. It reads `inspector.css` off disk, parses the declared track list, and compares the count to
the placed children of a badged row **and** an unbadged row. jsdom computes no layout, so this is the
only way to pin the defect from a unit test; deleting the `.queue-mark` wrapper fails it.

### 2 · MEDIUM — "Use as chapters" could not work on the documented deployment. Fixed.

`navigator.clipboard` does not exist on the dashboard's plain-HTTP LAN origin (`docs/DASHBOARD.md:16`),
so the only delivery path for the chapter JSON always threw.

- `web/src/editor/editorialApi.ts:171` — new `deliverChapters(chapters)` returns `{copied, json}` and
  never rejects: missing API and a rejected write are the same outcome, and the JSON always comes back.
- `web/src/editor/AudioEditorPage.tsx:264` — `copyChapters` stores the JSON when `copied` is false.
- `web/src/editor/AudioEditorPage.tsx:411` — a read-only `<textarea className="editor-chapters-json">`
  under the header, `onFocus` selects all of it.
- `web/src/editor/editor.css:104` — styling: full width, `box-sizing: border-box`, `resize: vertical`.
- Copy reworded in all five locales; `chaptersCopyFailed` now takes `{{count}}` and says the JSON is below.

Tests: `web/test/editorial-block.test.tsx` → *"hands back the chapter JSON when the browser has no
clipboard, and says so"* (no clipboard → `copied:false` + JSON; rejecting `writeText` → `copied:false`;
resolving → `copied:true`). End-to-end: `web/e2e/editor.e2e.ts` deletes `navigator.clipboard` in the
page, clicks **Use as chapters**, and asserts `textarea.editor-chapters-json` holds the JSON, with
`saves === 0` still true.

### 3 · MEDIUM — candidates from the pass were invisible until autopilot ran again. Fixed.

- `web/src/editor/EditorialBlock.tsx:89` — `queryClient.invalidateQueries({ queryKey: ["autopilot", id, part] })`
  after a successful run, matching the key `ReviewQueue.tsx:88` uses.
- `web/src/editor/EditorialBlock.tsx:144` — `.editorial-candidates` prints how many cut/tighten
  proposals the run produced and says they went to the tiers below.

Test: `web/test/editorial-block.test.tsx` → *"counts the cut and tighten candidates and refetches the
board that tiers them"*; e2e asserts `.editorial-candidates` contains `tiers below: 0`.

### 4 · MEDIUM — the consent gate failed open. Fixed.

`web/src/editor/EditorialBlock.tsx:80`:
`if (typeof window.confirm !== "function" || !window.confirm(lines.join("\n"))) return;`

Test: `web/test/editorial-block.test.tsx` → *"refuses to run at all when the browser offers no confirm
to answer"* — deletes `window.confirm`, clicks Analyze, asserts `runEditorial` was never called.

### 5 · LOW — Protect's error path could escape its own try/catch. Fixed.

`web/src/editor/AudioEditorPage.tsx:250` now computes `protectSelection(history.present, …)` eagerly
and passes the result into `setHistory(current => change(current, next))`, the same shape as the manual
protect at `:498`. No new test: the hazard is a React scheduling state the review itself calls
non-deterministic, and a test that pinned it would pin React's internals rather than the code.

### 6 · LOW — "1 marks dropped by validation". Fixed by rewording.

`editor.editorial.dropped` is now `"dropped by validation: {{count}}"` (and the equivalent in zh-TW,
zh-CN, ja, ko), which reads correctly at every count. `web/e2e/editor.e2e.ts` updated to match.

### 7 · LOW — unknown mark kinds were silently dropped. Fixed.

- `web/src/editor/editorialApi.ts:141` — `marksOfUnknownKind(run)`.
- `web/src/editor/EditorialBlock.tsx:69` + the `data-group="other"` block — a mark of a kind this build
  has no group for is listed with its kind and reason, so the comment at `editorialApi.ts:7-9` is true.

Test: `web/test/editorial-block.test.tsx` → *"shows a mark of an unknown kind as text instead of
swallowing it"*.

### 8 · LOW — the chapters notice never cleared. Fixed.

`web/src/editor/AudioEditorPage.tsx:133` — an effect keyed on `itemsKey` clears the notice and the JSON
box on the next draft change. No dedicated test: there is no component harness for `AudioEditorPage` in
this suite, and adding one for a one-line effect costs more than it pins.

### 9 · LOW — severity ticks may not be announced. Fixed.

`web/src/editor/EditorialBlock.tsx:32` — `role="img"` beside the existing `aria-label`/`title`.
Pinned inside the existing *"renders the summary, the structure, the keeps, the flags and the chapters"*
test.

### 10 · Self-reported test counts were wrong. Not fixed here — deliberately.

The wrong counts live in `ops/reports/2026-09-11-editorial-frontend.md`, the previous lane's own report.
It is a historical record, not a build artifact, and it is outside this task's ownership list. The
correct figures for the files as they stand now are recorded below instead.

## Gates

| Gate | Command (from `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web`) | Result |
|---|---|---|
| Types | `npx.cmd tsc -b` | exit 0 |
| Unit | `npx.cmd vitest run` | 29 files, **360 passed** (baseline 355) |
| Lint | `npx.cmd eslint .` | **0 errors**, 15 pre-existing `react-refresh` warnings |
| Build | `npm.cmd run build` | exit 0, built in 3.17s |
| E2E | `npx.cmd playwright test --config editor.playwright.config.ts` | **7 passed** |
| Design | `npx.cmd impeccable detect` | silent, exit 0 |

File counts after this pass: `editorial-block.test.tsx` 19 tests, `editorial-api.test.ts` 8,
`review-queue.test.tsx` 34, `editor-transcript.test.tsx` 16.

## Changed files

```
web/src/editor/ReviewQueue.tsx          web/src/editor/EditorialBlock.tsx
web/src/editor/editorialApi.ts          web/src/editor/AudioEditorPage.tsx
web/src/editor/inspector.css            web/src/editor/editor.css
web/src/editor/inspectorMessages.ts     web/e2e/editor.e2e.ts
web/test/review-queue.test.tsx          web/test/editorial-block.test.tsx
docs/AUDIO-EDITOR.md   (## API section untouched)
```

## Unresolved / notes for the lead

- Finding 5 and finding 8 carry no test, for the reasons stated above.
- At 761–850px the reason column is now ~85px instead of ~180px, because the badge track costs 92px +
  a gap. `title` still carries the full reason and below 760px the row wraps, so nothing is lost, but
  a narrower badge label would buy the reason back if that width matters.
- Finding 10 is left in the other lane's report on purpose; correcting it would mean editing a file
  this task does not own while another agent works in the same checkout.
- Nothing was committed.
