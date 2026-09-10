# Part B1 — workspace layout + transcript-driven editing

Date: 2026-09-11. Owner: B1 session. Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\AUTOPILOT-SPEC.md` (Part B, B1).

## Status

Complete. All acceptance gates green on a clean verification pass.

## Gate results (verification pass, this session)

| Gate | Command (from `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web`) | Result |
|---|---|---|
| Types | `npx.cmd tsc -b` | exit 0, no output |
| Unit | `npx.cmd vitest run` | 25 files, **267 passed** (spec baseline 219) |
| Build | `npm.cmd run build` | exit 0, `built in 2.07s`; only the pre-existing 500 kB chunk-size advisory |
| E2E | `npx.cmd playwright test --config editor.playwright.config.ts` | **6 passed (22.3s)**, baseline 5 |
| Lint | `npx.cmd eslint src e2e test` | **0 errors**, 11 warnings (all `react-refresh/only-export-components`; 5 pre-existing in `src/i18n/context.tsx` + `src/tour/context.tsx`, 6 new of the same class for the pure helpers exported alongside `Overview`/`EditorTranscript`) |
| Design | `npx.cmd impeccable detect` | exit 0, clean |

B1-owned unit tests alone: `test/overview.test.tsx` + `test/editor-transcript.test.tsx` + `test/editor-draft.test.ts` = 21 passed.

## Layout delivered

`AudioEditorPage.tsx` is now header → transport → overview minimap → timeline → selection row →
contextual inspector row (only when `matchedItem` resolves) → `.editor-columns` grid with
`EditorTranscript` left and the tabbed inspector right.

Tabs are `role="tablist"` / `role="tab"` with `aria-selected` and `aria-controls`, each panel a
`role="tabpanel"` toggled with `hidden`. Order `queue | edits | ai | versions | qc | preview`,
default `queue`, persisted to `sessionStorage["autopilot.editor.tab"]` inside a try/catch so a
storage-refusing browser still switches tabs.

Panel contents: Queue = `ReviewQueue`; Edits = the untouched `.editor-items` list (`data-tour="item-list"`);
AI = `AISuggestions` + `AIReviewHistory` unchanged; Versions = `SavedVersions`; QC = `QCPanel`;
Preview = the render/download block.

## Overview minimap (`web/src/editor/Overview.tsx`)

44 px canvas over the whole recording, drawn from the same 2000-bucket peaks through
`resampleForView`. Enabled `cut`/`filler`/`repeat` draw a red 4 px tick, enabled `protect` amber,
the playhead a white hairline, the detail window a blue translucent rectangle with a 1 px border.
`role="img"` with `aria-label={t("editor.overview")}`. Pointer down/move (with pointer capture)
moves the offset.

Offset math is pure and unit-tested: `offsetFromFraction(fraction, duration, span)` centres the
window on the pointer and clamps to `[0, duration - span]`; `viewportRect(offset, duration, span, pixels)`
returns the rectangle with a 2 px minimum width. Canvas access is wrapped in try/catch so jsdom
(no 2D context) renders an empty minimap instead of throwing.

## EditorTranscript (`web/src/editor/EditorTranscript.tsx`)

`TranscriptPane.tsx` was **not** touched; the editor gets its own component.

- `segmentUnits(segment)` yields one unit per word when `words` carry finite, increasing timings,
  otherwise a single whole-segment unit (the fallback the spec requires).
- `flattenUnits(segments)` gives a single index space so a drag crosses segment boundaries.
- `markFor(start, end, items)` assigns exactly one class by precedence: enabled cut/filler/repeat →
  `.tx-cut`, else enabled protect → `.tx-protect`, else disabled proposal → `.tx-proposal`.
- `rangeBetween(units, from, to)` returns `{start: first.start, end: last.end}` in either drag
  direction.
- Click seeks and, when the word carries a mark, calls `onSelectItem(id)` which drives the
  contextual inspector row. Shift-click and drag extend from the anchor without re-seeking.
- Active word (`currentTime` inside the unit) gets `.tx-active` and `scrollIntoView({block:"nearest"})`,
  suppressed for 3 s after a user scroll. A `programmatic` ref keeps the auto-scroll from being
  mistaken for a user scroll.
- Search box retained, filtering segments by lowercase substring.

## Parent wiring (exact, as contracted)

- `onRun(result)` → `setSnapshot({plan: result.plan, revision: result.revision})`,
  `setHistory({past: [], present: result.plan.items, future: []})`, `setPreview(null)`,
  `setSaved(false)`, `setError("")` — the same shape `reload` uses.
- `onToggle(itemId)` → `change(current, toggleEdit(current.present, itemId))`, catching to
  `editor.protectedError`. Undoable.
- `onAcceptMany(ids)` → `change(current, enableMany(current.present, ids))` — one history step.
  `enableMany` is the only addition to `draft.ts`: a reduce over `toggleEdit` that skips ids
  already enabled or absent, so it throws on protection exactly as `toggleEdit` does.
- `onAudition(mode, itemId)` → the existing `handleAudition(mode, itemId)`.
- `onSelect(range, itemId)` → `focusRange`, which sets selection, `selectedItemId`,
  `offset = max(0, start - 1)` and seeks — identical to the Edits-list button.
- `aiReady` comes from a `useQuery` on key `["ai-suggest-status", profileName]`, the **same key**
  `AISuggestions` uses, so react-query dedupes it to one request. `AISuggestions` untouched.
- `editedAvailable` = `exported || (preview !== null && !stale)`. `exported` is
  `Boolean(episode.parts_detail.find(d => d.stem === active)?.loudness_after)` — resolved in
  `AudioEditorPage` and passed down, so the fallback the brief allowed was not needed.

## Keyboard

Space / Ctrl+Z / Ctrl+Shift+Z / Delete preserved verbatim. Added:

- `[` sets `selection.start` to the playhead (clamping `end` up), `]` sets `selection.end`.
- `Shift+A` / `Shift+B` audition cut / original when `validRange`.

Both read the newest playhead and selection through a `latest` ref so the listener is not
re-registered on every `timeupdate` frame. Inputs, textareas, selects, media elements and
contenteditable are still excluded by the existing guard, so `A`/`B` typing is unaffected.

The `editor.shortcuts` hint was rewritten in all catalogs: en, zh-TW, zh-CN, ja, ko and es
(the repo carries six, not the five the spec names).

## New message keys

`editor.overview`, `editor.inspector`, `editor.tab.queue|edits|ai|versions|qc|preview`,
`transcript.noResults` — present in all six catalogs (verified: 6 occurrences of each key).

## Preserved labels

Every label the e2e depends on is unchanged, including "Audio Editor", "Time window",
"Timeline position", "Next window", "Previous window",
"Source monitor only · exports unchanged" (`messages.ts:21`), "Start (seconds)", "End (seconds)",
"Cut selection", "Protect selection from cuts", "Undo", "Redo", "Save", "Save & apply",
"Render edited preview", "Download edited WAV", "Cut audio (uncheck to restore)",
"Saved versions", "Load into draft", "Version collection", "AI review history",
"✨ AI suggest cuts" (grandfathered), "Add", "Dismiss", "Restore draft", "Download draft JSON",
"Discard draft", "Retry draft backup", "Draft backed up to project", "Preview is out of date."

Assertions that now sit inside a tab got a tab click added ahead of them rather than being
removed — `tab("Edits")` before the cut checkbox, `tab("Preview")` before render and before the
stale-preview assertion, `tab("Versions")` before the saved-versions summary, `tab("Queue")`
before the desktop screenshot.

## E2E additions

Existing test (`editor 1ch` / `editor 2ch`, both channels):
- Default tab is Queue with `aria-selected="true"`, Edits `"false"`; clicking AI flips it and
  writes `"ai"` to `sessionStorage["autopilot.editor.tab"]`.
- Word-level transcript fixtures replace the empty `words: []` arrays.
- Word-drag selection: pointer down on `.tx-word` first, up on `.tx-word` nth(5) → Start ≈ 0,
  End ≈ 3.2 (the sixth word's end).

New test `autopilot queue tiers proposals and QC measures the source without saving`:
- A filler proposal with no autopilot record is listed under `[data-tier="review"]` with the
  confidence parsed from `p=0.91`.
- `Run autopilot` POSTs `{revision, profile: "default", run_ai: false}` (asserted exactly),
  the mocked response adds an `ai-0001` item, and the queue re-groups into one `auto` and one
  `review` row with the disputed-consensus warning.
- `Accept all auto` then a row `Accept` enable both items, status reads "Unsaved", and
  `saves === 0` — accepting never writes the plan. One Undo drops back to one checked box,
  proving `onAcceptMany` was a single history step.
- QC tab: `Check export` disabled (nothing exported), `Check source` renders the mocked
  `/qc` report, `[data-metric="loudness"]` shows -16.4, and clicking `.qc-span` selects
  41.5 s.
- 390 px viewport: `document.documentElement.scrollWidth <= window.innerWidth`.

## Screenshots

Written through `testInfo.outputPath` under
`C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test-results\`:

- `editor.e2e.ts-editor-1ch-s-dacfa-s-and-protects-stale-drafts-chromium\editor-desktop.png`
- `editor.e2e.ts-editor-1ch-s-dacfa-s-and-protects-stale-drafts-chromium\editor-mobile.png`
- `editor.e2e.ts-editor-1ch-s-dacfa-s-and-protects-stale-drafts-chromium\editor-conflict.png`
- `editor.e2e.ts-editor-2ch-s-30391-s-and-protects-stale-drafts-chromium\editor-desktop.png`
- `editor.e2e.ts-editor-2ch-s-30391-s-and-protects-stale-drafts-chromium\editor-mobile.png`
- `editor.e2e.ts-editor-2ch-s-30391-s-and-protects-stale-drafts-chromium\editor-conflict.png`
- `editor.e2e.ts-autopilot-qu-62115-s-the-source-without-saving-chromium\queue-desktop.png`
- `editor.e2e.ts-autopilot-qu-62115-s-the-source-without-saving-chromium\queue-mobile.png`

Playwright clears `test-results\` at the start of each run, so these paths are valid until the
next e2e run.

## Design conformance (Desk Dense)

Panels one shade apart, 1px borders, 2px radius, no shadows or gradients, mono tabular numerals
on every time and number, 11px uppercase `.label-caps` labels, semantic colors from
`web/src/styles/tokens.css` only (green ok, red cut, amber proposal/protect, blue selection).
No emoji or em-dashes in new copy. Redundancy removed: one transport, one selection row, the
inspector row only when an item is matched, A/B controls only in the selection row, the
inspector row and the Edits list rows. Under 760px the grid stacks to one column and the tab
strip wraps.

## Files changed

- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\AudioEditorPage.tsx` — restructured
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\Overview.tsx` — new
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\EditorTranscript.tsx` — new
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\editor.css` — workspace grid, tabs, overview, transcript classes
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\messages.ts` — new keys, rewritten shortcuts hint, six locales
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\draft.ts` — `enableMany` only
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\e2e\editor.e2e.ts` — tab clicks, word drag, new queue/QC test
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\editor-draft.test.ts` — `enableMany` cases
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\overview.test.tsx` — new
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\editor-transcript.test.tsx` — new
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\AUDIO-EDITOR.md` — workspace, transcript,
  rewritten walkthrough, Queue and QC sections; API and Data sections left accurate

`Timeline.tsx` needed no change: its props and canvas behaviour already matched the new layout.
No B2-owned file (`ReviewQueue.tsx`, `QCPanel.tsx`, `autopilotApi.ts`, `qcApi.ts`,
`inspectorMessages.ts`) and no file outside `web/src/editor`, `web/test`, `web/e2e` was edited by B1.

## Open items

1. Six ESLint `react-refresh/only-export-components` warnings from `Overview.tsx` and
   `EditorTranscript.tsx` exporting pure helpers next to their component. Zero errors, and the
   repo already carries five of the same class in `src/i18n/context.tsx` and `src/tour/context.tsx`.
   Moving the helpers to `overviewMath.ts` / `transcriptUnits.ts` would clear them; not done
   because the spec fixed the B1 file list.
2. `editedAvailable` also turns true for an unsaved rendered preview. That is intentional
   (QC of what you just rendered) but means "Check export" can measure the last export while the
   draft has moved on; the panel's own freshness line covers that case.
3. The main bundle is 514 kB. Pre-existing, unrelated to B1.
