# Adversarial review — audio editor frontend rework (Part B)

Reviewer: claude (Opus 5), read-only. Date: 2026-09-11.
Scope reviewed: `web/src/editor/*`, `web/test/*`, `web/e2e/editor.e2e.ts`,
`web/src/i18n/messages/*.ts`, `docs/AUDIO-EDITOR.md`.

**Note on the baseline.** The task described these changes as uncommitted against `b0422bf`.
While the review was running the lead committed them: HEAD is now `3050821`
("feat(editor): one-screen workspace…") on top of `763219b` (autopilot engine). The working
tree is clean apart from `ops/`. File contents reviewed are byte-identical to what the brief
described; all line numbers below are as of `3050821`.

Method: read `docs/AUTOPILOT-SPEC.md` (Part B contract), `ops/reports/2026-09-10-b1-workspace-transcript.md`,
`ops/reports/2026-09-10-audit-b0422bf.md` (H3/M4/M5/M6 + e2e), the diff `b0422bf..HEAD` over the
scope, then whole-file reads of `AudioEditorPage.tsx`, `EditorTranscript.tsx`, `Overview.tsx`,
`ReviewQueue.tsx`, `QCPanel.tsx`, `autopilotApi.ts`, `qcApi.ts`, `inspectorMessages.ts`,
`inspector.css`, `editor.css`, `draft.ts`, `messages.ts`, `editor.e2e.ts` and the four new test
files. Executed (read-only): `npx.cmd vitest run` on the five affected test files → **56 passed**;
`npx.cmd tsc -b` → **exit 0**. Screenshots read from `web/test-results/**` (queue-desktop,
queue-mobile, editor-desktop) produced by the background e2e run.

---

## HIGH

### H1 — "Run autopilot" replaces the saved plan on disk while the panel says nothing is written
`web/src/editor/ReviewQueue.tsx:94-107` · `web/src/editor/inspectorMessages.ts:5` ·
`src/podcast_autopilot/server/editor.py:288` (`_write_plan`, docstring at `:213-219`)

The Queue hint reads *"Autopilot tiers the current proposals. Nothing reaches the export until you
save."* and `docs/AUDIO-EDITOR.md` says the run *"writes `autopilot.json` for the part, and
replaces the draft"*. In fact `POST .../editor/autopilot` calls the same `_write_plan` a human
Save uses: `plan.json` is atomically replaced with a new revision and the old revision is moved
into `editor-history/`. The confirmation prompt (`ReviewQueue.tsx:95`) only fires when `dirty` is
true, so with a clean draft one click permanently rewrites the project's working plan with no
dialog at all. Other open sessions holding the old revision now get 409 on save.

Repro: open Queue with no unsaved edits → click **Run autopilot** → `out/<ep>/parts/<part>/plan.json`
has new bytes and a new revision; the previous plan exists only under `parts/<part>/editor-history/`.

Fix: prompt unconditionally and say what it does — replace `editor.queue.hint` and
`editor.queue.dirtyConfirm` with copy stating the saved plan is replaced (previous revision kept in
Versions), and drop the `dirty &&` guard on the confirm.

### H2 — Crossfade curve still cannot be saved (prior audit H3 unfixed)
`web/src/editor/AudioEditorPage.tsx:106` (dirty), `:320` (Save), `:386` (onChange), `:166-168` (guards)

```ts
const dirty = snapshot !== null && itemsKey !== JSON.stringify(snapshot.plan.items);   // :106
<button className="dense-btn" disabled={busy || !snapshot || !dirty} …>{t("common.save")}</button> // :320
onChange={e => { setCrossfadeCurve(e.target.value); setSaved(false); }}                 // :386
```

`crossfadeCurve` still lives outside `history.present`, so changing it leaves `dirty === false`:
**Save stays disabled**, the navigation guard (`:166`) and `beforeunload` (`:168`) do not warn, and
the project draft-backup effect (`:111-122`) never runs. Only "Save & apply" (not gated on `dirty`)
persists it. Verbatim recurrence of `ops/reports/2026-09-10-audit-b0422bf.md` H3.

Repro: load a part, set **Crossfade curve** to `qsin`, observe Save disabled → navigate away with no
prompt → return: the curve is back to `tri`.

Fix: `const curveDirty = snapshot !== null && crossfadeCurve !== ((snapshot.plan.render as {crossfade_curve?: string})?.crossfade_curve ?? "tri");`
and use `dirty || curveDirty` for the Save button, the guards and the backup effect.

### H3 — Inspector target still sticks; clip gain and fades land on the wrong item (prior M6 half-fixed)
`web/src/editor/AudioEditorPage.tsx:290-291`, `:369`, `:430`, `:184-189` ·
`web/src/editor/EditorTranscript.tsx:65`, `:115`

`focusRange` (`:184`) now clears `selectedItemId` (`setSelectedItemId(itemId ?? null)`), so the
Queue, Edits, AI and QC entry points are fine. But the two *drag* paths pass `setSelection` raw:

```tsx
<Timeline … onSelect={setSelection} onSeek={seek} />                                    // :369
<EditorTranscript … onSelect={setSelection} onSelectItem={setSelectedItemId} />          // :430
const matchedItem = selectedItem ?? (validRange ? (…range fallback…) : undefined);        // :291
```

Neither clears `selectedItemId`, and `EditorTranscript` only calls `onSelectItem` when the clicked
word carries a mark (`:115`) — the prop is typed `(itemId: string) => void`, so it *cannot* clear.
Once any queue/edits row has been clicked the item inspector row is pinned to that item forever
while the visible selection moves elsewhere, and Clip gain / Fade in / Fade out (`:399`, `:407`,
`:414`) write to the pinned item.

Repro: Queue tab → click a row's time range (pins `ai-0001`) → drag a fresh range on the waveform →
the inspector row still reads `[cut] AI: long tangent`; typing `-3` into Clip gain edits `ai-0001`,
not the dragged range.

Fix: widen `onSelectItem` to `(itemId: string | null) => void`, call it with `null` on unmarked
words, and pass `range => { setSelection(range); setSelectedItemId(null); }` to both `Timeline` and
`EditorTranscript`.

---

## MEDIUM

### M1 — "Accept all auto" overrides rows the user explicitly skipped
`web/src/editor/ReviewQueue.tsx:91-92`

```ts
const visible = showSkipped ? rows : rows.filter(row => !skipped.includes(row.item.id));
const pendingAuto = rows.filter(row => row.tier === "auto" && !row.item.enabled).map(row => row.item.id);
```

`pendingAuto` is built from `rows`, not `visible`. Skipping an auto-tier row hides it, then
**Accept all auto** enables it anyway — the row reappears as `Accepted` only if you toggle
"Show skipped". Skip is the queue's only "no" verb; this silently reverses it.

Repro: Skip the `filler-0001` row → click **Accept all auto** → the item is enabled in the draft
(`.editor-items` checkbox checked) with no visible row explaining it.

Fix: `const pendingAuto = visible.filter(…)`, or exclude `skipped` explicitly.

### M2 — A skipped row can never be un-skipped
`web/src/editor/ReviewQueue.tsx:109-117`, `:233-235`, `:255-262`

`handleSkip` only appends. With "Show skipped" on, the revealed row still renders a **Skip** button
that is now a no-op; there is no Unskip, and the set lives in `sessionStorage` under
`autopilot.queue.skipped:<episode>:<part>`. The only recovery is closing the browser tab.

Repro: Skip a row → **Show skipped** → click **Skip** on it again → nothing changes; the row stays
counted as skipped.

Fix: make `handleSkip` a toggle and label the button `Unskip` when `skipped.includes(item.id)`.

### M3 — "Check export" is enabled by a browser-only preview and then measures a different file
`web/src/editor/AudioEditorPage.tsx:491` · `web/src/editor/QCPanel.tsx:107-114` ·
`web/src/editor/qcApi.ts:24-27` · `docs/AUDIO-EDITOR.md` ("Audio QC (QC tab)")

```tsx
<QCPanel … editedAvailable={exported || (preview !== null && !stale)} … />   // :491
```

`preview` is an in-memory blob from `POST .../editor/preview`; it is never written to the project.
`fetchQc(id, part, "edited")` reads the *saved export* on disk. So on a part that has never been
exported, rendering a preview enables **Check export**, and the button either errors or reports an
older export's numbers as if they described what was just rendered. The docs claim the opposite:
"**Check export** measures the saved export and stays disabled until one exists." The implementer's
own report (`ops/reports/2026-09-10-b1-workspace-transcript.md`, Open items 2) records this as
intentional; the freshness line only covers it when a receipt exists, and not at all when the fetch
404s.

Repro: part with no `loudness_after` → Preview tab → **Render edited preview** → QC tab →
**Check export** is enabled → click → red alert (or stale numbers), no export exists.

Fix: `editedAvailable={exported}` and, if QC-of-preview is wanted, add a separate labelled action
that posts the rendered bytes.

### M4 — Docs still describe a splice-preview request body that does not exist (prior audit M4 unfixed)
`docs/AUDIO-EDITOR.md:247` vs `src/podcast_autopilot/server/editor.py` (`SplicePreviewRequest`)

Doc: `{draft, cut_id, cut_start_s, cut_end_s, pre_roll_s, post_roll_s, mode, render}`.
Actual: `{revision, cut_id, start, end, pre_roll_s, post_roll_s, mode, crossfade_ms,
crossfade_curve, items}`. `draft`, `cut_start_s`, `cut_end_s`, `render` do not exist; a client
written from the doc gets 422 (missing `revision`). The surrounding API block *was* edited in this
change (the `qc` and `autopilot` lines were added), so the stale line was seen and left.

Repro: `curl -X POST .../editor/splice-preview -d '{"draft":…,"cut_start_s":1}'` → 422.

Fix: replace the line with the real field list.

### M5 — An autopilot run destroys the undo stack and the recovery draft with no in-app way back
`web/src/editor/AudioEditorPage.tsx:439-443` · `:150-163`

```tsx
onRun={result => { setSnapshot({ plan: result.plan, revision: result.revision });
  setHistory({ past: [], present: result.plan.items, future: [] }); … }}
```

`past` is emptied, so **Undo** cannot revert the run. Because the new `present` equals the new
snapshot, `dirty` flips false and the effect at `:160` deletes `sessionStorage[draftKey]` — the
browser-side recovery draft for the pre-run edits is gone too. The pre-run plan survives only in
`editor-history/` (Versions tab) and, if the 1.5 s debounce fired, in project draft-backups. The
spec does mandate this history shape, so this is a copy/affordance gap rather than a contract
breach — but the confirm text never mentions Versions.

Repro: make edits, Run autopilot, accept the confirm → **Undo** is disabled and
`sessionStorage.getItem("autopilot.editor.draft:<ep>:<part>")` is `null`.

Fix: name the Versions tab in `editor.queue.dirtyConfirm`, or push the pre-run items onto `past` so
one Undo restores them.

### M6 — Transcript editing is mouse-only; its focus styling is dead code
`web/src/editor/EditorTranscript.tsx:141-148` · `web/src/editor/editor.css:54`

Word units are `<span data-unit>` with `onPointerDown` only — no `tabIndex`, no `role`, no key
handler. `editor.css:54` styles `.tx-word:focus-visible`, which can never match. Transcript-driven
selection is the headline feature of this change and there is no keyboard path to it; `[` / `]`
only move the selection edges to the playhead, they cannot pick a word.

Repro: Tab through the transcript pane — focus jumps from the search box to the segment time
buttons and out; no word can be focused or activated.

Fix: `tabIndex={0}` + `role="button"` on each unit, `Enter`/`Space` → `pick(index, false)`,
`Shift+Arrow` → `pick(index, true)`.

---

## LOW

### L1 — Auto-scroll suppression can swallow the user's first real scroll
`web/src/editor/EditorTranscript.tsx:94-99`, `:124-126`

`programmatic.current = true` is set before `scrollIntoView({block:"nearest"})`. When the active
word is already in view no scroll event fires, the flag stays `true`, and the next genuine user
scroll is consumed as "programmatic" — `scrolledAt` is not updated, so the 3 s grace period never
starts and the pane immediately yanks back to the playhead.

Repro: play with the active word centred, scroll the pane once → the pane snaps back on the next
`timeupdate` instead of holding for 3 s.

Fix: clear the flag on a `setTimeout(…, 0)` after the call instead of on the next scroll event.

### L2 — QC shows an amber dot next to a "fail" verdict for DC offset
`web/src/editor/QCPanel.tsx:60`, `:92`

`dcDot` is `"amber"` when `|dc_offset| > 0.01`, but the status cell overrides `verdict(amber)`
("Warnings") with `t("editor.qc.fail")` = "Outside target". Amber + fail contradicts the Desk Dense
semantic mapping (red = fail, amber = warning).

Repro: mock `/qc` with `dc_offset: 0.05` → the row shows an amber dot labelled "Outside target".

Fix: pick one — red dot with "Outside target", or amber with a dedicated advisory string.

### L3 — Redundant surfaces for the same action
`web/src/editor/AudioEditorPage.tsx:328-334`, `:348`, `:368`, `:381-382`, `:420-421`, `:464-465` ·
`web/src/editor/ReviewQueue.tsx:210-225`

- Two clocks side by side: the native `<audio controls>` widget shows `0:00 / 1:00` and the
  `<output className="mono">` immediately right of it shows `00:00.0 / 01:00.0` (`:328-334`).
- Four A/B audition surfaces: selection row (`:381-382`), item inspector row (`:420-421`), every
  Edits row (`:464-465`), every Queue row (`ReviewQueue.tsx:210-225`) — plus the `Shift+A/B`
  shortcut. The B1 report claims "A/B controls only in the selection row, the inspector row and the
  Edits list rows"; the Queue adds a fourth.
- Two viewport scrubbers: the `Timeline position` range input (`:348`) and the Overview minimap
  (`:368`) drive the same `offset`.

Fix: hide the native audio controls behind a custom transport (or drop the duplicate `<output>`),
and keep A/B on the item inspector row only.

### L4 — Empty tier groups always render
`web/src/editor/ReviewQueue.tsx:181-189` — `TIERS.map` renders the group head unconditionally, so
"REJECTED 0 items" is always on screen (visible in `queue-desktop.png`). Fix: skip a tier when
`group.length === 0` unless it is the only content.

### L5 — Em dash in a prominently displayed UI string
`web/src/editor/messages.ts:37` — `"editor.consensus.disputed": "Review disputed — listen before
accepting"` renders as a full-width uppercase `.label-caps` band inside every disputed queue row
(`ReviewQueue.tsx:209`). Pre-existing string, but `00-GUARDRAILS.md` forbids em dashes in UI copy
and the new layout makes it a heading-weight element. `inspectorMessages.ts` itself is clean:
0 em dashes, 0 emoji (checked by scan).

### L6 — Hard-coded canvas colors instead of tokens
`web/src/editor/Overview.tsx:60`, `:65`, `:73-74`, `:78`, `:85`, `:87` (`#0f1216`, `#41638e`,
`#f5a524`, `#e5484d`, `rgba(76,141,255,.14)`, `#4c8dff`) and `web/src/editor/editor.css:52`
(`rgba(245,165,36,.18)`). The spec says "Tokens live in `web/src/styles/tokens.css`; reuse them, do
not invent colors." Canvas cannot read CSS variables directly, so this matches `Timeline.tsx`'s
existing approach — but the CSS one has no such excuse. Fix: `var(--semantic-amber)` with a
`color-mix()` alpha in `editor.css`; read tokens via `getComputedStyle` once in `Overview`.

### L7 — `.qc-list` drops the marker but keeps the indent
`web/src/editor/inspector.css:131-136` — `list-style: none` without `padding-inline-start: 0`, so
silence spans and warnings sit ~40px in from every other row in the panel.

### L8 — Per-keystroke O(units × items) recomputation in the transcript
`web/src/editor/EditorTranscript.tsx:85-86` — `marks` re-maps every unit against every item on any
`items` change, and `activeIndex` linear-scans all units on every `timeupdate`. Fine for the 8-word
fixture; a 60-minute part with ~9,000 words and 200 proposals is 1.8 M comparisons per keystroke in
the Queue. Fix: sort items once and binary-search, or bucket marks by second.

### L9 — The new e2e never renders a working detail waveform
`web/e2e/editor.e2e.ts:327` — the queue test's `/peaks` mock ignores the `start`/`end` query
parameters and always answers `{start: 0, end: 60}`, so `Timeline` rejects the window and shows
"Could not read this audio interval. Retry to load the waveform" (plainly visible in
`queue-desktop.png`). The queue/QC test therefore asserts nothing about the timeline it screenshots.
Fix: echo the requested range as the 1ch/2ch test's mock does (`:40-43`).

---

## Checked and clean (what was checked, and how)

- **Accept / Accept all / onToggle never save.** Grepped every call site of `saveEditor`: exactly
  one, `AudioEditorPage.tsx:266`, inside `save()`, reachable only from **Save** (`:320`) and
  **Save & apply** (`:321`). The Queue handlers at `:445-452` call `change(…, toggleEdit/enableMany)`
  and nothing else. `enableMany` (`draft.ts:57-62`) is a reduce that throws before returning if any
  id conflicts with protected audio, so the accept-all step is all-or-nothing and stays one history
  entry.
- **Does `saves === 0` cover the `onRun` path?** Yes for the client: `editor.e2e.ts:330` increments
  `saves` only on `PUT …/editor`, `:319` handles `…/editor/autopilot` first, and the assertion at
  `:354` sits after the run at `:343`. But it proves only that the *browser* issued no PUT — the
  server-side write in H1 is invisible to it. Worth saying so in the test comment.
- **Tab switching does not lose in-flight AI work.** `panel()` (`:293-294`) renders all six panels
  and toggles `hidden`; `.editor-panel` (`editor.css:31`) sets `min-width/max-height/overflow` and
  no `display`, so the UA `[hidden]{display:none}` applies and nothing unmounts. `AISuggestions`
  keeps its `mounted` ref, its request and its localStorage-restored state across tab switches.
- **Queue skip key vs part switching.** `storageKey` is `autopilot.queue.skipped:${id}:${part}`
  (`ReviewQueue.tsx:64`) read once in a lazy `useState` (`:65`); `EditorSession` is keyed
  `${id}/${active}` (`AudioEditorPage.tsx:42`), so a part change remounts the whole session and the
  correct key is re-read. No cross-part leakage.
- **`[` / `]` / `Shift+A` / `Shift+B` vs typing.** The keydown guard (`:242`) excludes
  `HTMLInputElement`, `HTMLTextAreaElement`, `HTMLSelectElement`, `HTMLMediaElement` and
  `isContentEditable` before any branch, so `Shift+A` inside the Time window select or the Start
  field is untouched. `[`/`]` (`:246-249`) clamp so `end >= start` in both directions. No collision
  with the existing Ctrl+Z / Delete / Space branches.
- **`markFor` precedence and the no-words fallback.** `EditorTranscript.tsx:40-49`: enabled
  cut/filler/repeat → `.tx-cut`, else enabled protect → `.tx-protect`, else disabled proposal →
  `.tx-proposal`, overlap test is half-open (`item.start < end && item.end > start`) so touching
  ranges do not bleed. `segmentUnits` (`:25-29`) drops words with non-finite or non-increasing
  timings and falls back to one whole-segment unit — verified by the unit tests and by
  `editor-desktop.png`, where the 10-15 s cut strikes exactly segment 2.
- **Reverse and cross-segment drag.** `rangeBetween` (`:52-56`) uses `Math.min/max` on the flat
  index space built by `flattenUnits` (`:32-36`), so a right-to-left drag and a drag spanning
  segments both yield `{first.start, last.end}`. Unit-tested at `editor-transcript.test.tsx:74-80`
  and e2e-tested at `editor.e2e.ts:153-158`.
- **Overview offset maths at the edges.** `offsetFromFraction` / `viewportRect`
  (`Overview.tsx:10-23`) clamp `duration <= 0`, non-finite `span`, `span > duration` and
  `fraction` outside `[0,1]`; at `zoom === 1` the page passes `span = duration`
  (`AudioEditorPage.tsx:110`), giving `x = 0` and a full-width viewport box, which is what
  `queue-desktop.png` shows. `duration === 0` returns a zero-width rect rather than `NaN`.
- **i18n completeness.** `inspectorMessages.ts` carries 85 keys in each of the five catalogs
  (`inspectorEn/ZhTW/ZhCN/Ja/Ko`), all typed `InspectorMessages`; the six new `editor.*` keys are in
  all six editor catalogs (`es` has no locale file, so it is unused). `MessageKey = keyof typeof en`
  plus `Record<MessageKey, string>` on ja/ko/zh-CN/zh-TW makes a missing key a type error, and
  `tsc -b` exits 0 — no key can fall back to its own name. `editor.consensus.*`, `editor.vote.*`
  and `editor.reviewAdvisory`, which `ReviewQueue` consumes, already exist in `messages.ts:36-44`.
- **390 px.** Both e2e tests assert `document.documentElement.scrollWidth <= window.innerWidth`
  (`:248`, `:368`); `queue-mobile.png` confirms it. The one wide element, the QC table
  (`white-space: nowrap`), is wrapped in `.qc-table-wrap { overflow-x: auto }` under 760 px
  (`inspector.css:163-165`), and `.editor-panel { max-height: none }` removes the nested scroller
  (`editor.css:62`).
- **ARIA plumbing.** `role="tablist"` with `aria-label` (`:433`), `role="tab"` + `id` +
  `aria-controls` + `aria-selected` on every tab (`:434-435`), `role="tabpanel"` + `id` +
  `aria-labelledby` on every panel (`:294`) — ids match on both sides. `role="alert"` for the error
  banner (`:296`), the storage failure (`:297`), the failed backup (`:318`), the run failure
  (`ReviewQueue.tsx:158-159`) and the QC failure (`QCPanel.tsx:120`); `role="status"` for the
  save-state line (`:317`), the stale-preview notice (`:496`) and both loading lines. Buttons are
  real `<button>`s so Tab/Enter works; only arrow-key roving is missing (see below).

## Accessibility gaps that are not bugs

- Tabs have no arrow-key roving and all six stay in the tab order (`:434`). WAI-ARIA expects
  Left/Right to move between tabs with a single tab stop. Tab + Enter does work, so this is a
  polish item, not a blocker.
- The Overview minimap is a pointer-only `<canvas role="img">` (`Overview.tsx:96-110`). Keyboard
  users are not stranded because the `Timeline position` range input (`:348`) sets the same
  `offset`, but `role="img"` on an interactive element is the wrong semantic; `role="slider"` with
  `aria-valuenow` would be honest.

## Test effectiveness — three judgements

1. **`web/test/editor-transcript.test.tsx:123-136` (search filter) — gap.** It asserts only that
   filtering leaves one `.tx-seg` and four `[data-unit]` spans. It never checks that the units keep
   their *global* index. Break the implementation by replacing `offsets.get(segment.id)` at
   `EditorTranscript.tsx:134` with a counter that restarts over `filtered`: all 7 tests stay green,
   yet with a search active every word gets the wrong mark and clicking "um" would select 0-0.5 s
   instead of 3-3.4 s. Add: with `query = "second"`, click the first visible word and assert
   `onSelect` receives `{start: 3.8, end: 4.6}`.
2. **`web/test/review-queue.test.tsx:201-205` ("accepts every disabled auto-tier item in one step")
   — weak.** The fixture has exactly one `auto` decision, so the assertion `onAcceptMany(["filler-1"])`
   cannot distinguish "all pending auto ids" from "the first row's id". Break it with
   `.slice(0, 1)` on `pendingAuto` (`ReviewQueue.tsx:92`) — still green. The same test also pins
   nothing about skipped rows, which is why M1 shipped. Add a second auto-tier decision plus a
   skipped one and assert the exact array.
3. **`web/test/qc-panel.test.tsx:117-156` (metric rendering + out-of-target) — effective.** It pins
   values, targets and verdicts for the in-target and the out-of-target report separately. Break
   `QCPanel.tsx:58` by dropping the `+ 0.1` tolerance or flipping `<=` to `>=` and the in-target
   case at `:117` fails immediately. The `null → muted` case (`:137`) and the three-way freshness
   matrix (`:183-211`) are likewise real behavioural assertions, and `:85` ("never fetches on
   mount") pins the spec's no-auto-fetch rule.

Fourth, not counted: `web/test/overview.test.tsx` covers only the two pure functions plus the
canvas's accessible name. Nothing exercises `moveTo` (`Overview.tsx:90-95`), so swapping
`event.clientX` for `clientY`, or dropping `rect.left`, passes all 4 tests and the e2e (which never
drags the minimap). Worth one jsdom test with a stubbed `getBoundingClientRect`.

## E2E: do the new scenarios verify behaviour?

Mostly yes. `editor.e2e.ts:341-342` proves the parsed-confidence fallback renders *before* any run;
`:322` asserts the exact POST body; `:344-346` proves tier regrouping and the consensus badge;
`:349-355` proves Accept/Accept-all mutate only the draft (`saves === 0`, status "Unsaved", two
checkboxes in the Edits list); `:356-357` proves one Undo step; `:360-366` proves the disabled export
check, the mocked metric values and span→selection; `:368` proves no horizontal scroll at 390 px.
The word-drag test (`:153-158`) genuinely drags across six words and asserts `0 → 3.2`.

Gaps: no coverage of **Skip** or its `sessionStorage` key; none of `[`, `]`, `Shift+A`, `Shift+B`;
no reverse or cross-segment drag at the e2e level; no keyboard tab navigation; and the `expect()`
inside the route handler at `:322` will surface as an unhandled rejection rather than a clean test
failure if the body ever changes.

## Docs vs the shipped UI

Consistent: layout order, tab names and order, `sessionStorage` keys (`autopilot.editor.tab`,
`autopilot.queue.skipped:<episode>:<part>`), the transcript class names (`.tx-cut`, `.tx-proposal`,
`.tx-protect`), the 3-second scroll grace, the shortcut list (`[`, `]`, `Shift+A`, `Shift+B`) which
now matches both `AudioEditorPage.tsx:246-252` and the `editor.shortcuts` string in all six
catalogs — prior audit **M5 is fixed**. The selection-row labels really are "Audition Cut [A]" and
"Audition Original [B]" (`messages.ts:99-100`), so the doc's bracketed names are accurate.

Inconsistent: the splice-preview request body (M4 above, still wrong); "Check export … stays
disabled until one exists" (M3); and the Queue section's silence about `plan.json` being replaced
server-side (H1).

## Visual notes (from `queue-desktop.png`, `queue-mobile.png`, `editor-desktop.png`)

The dark charcoal panels, 1 px borders and tabular mono numerals do read as Desk Dense, and the
transcript's red strikethrough for cut words is the single most professional thing on the page.
What breaks the illusion is the browser's default `<audio>` widget parked in the transport with its
three-dot menu, immediately followed by a second, redundant clock — no editor ships two clocks. The
queue rows do not align column-wise: `ACCEPTED` on one row sits where `Accept` sits on the next, the
`FILLER` kind label floats mid-row far from its text, and the 60 px confidence bar reads as a stray
hairline rather than a gauge. Every row then spends a full-width line on "Reason for this tier:
confidence 0.91 >= 0.85" and disputed rows add an uppercase full-width `REVIEW DISPUTED — LISTEN
BEFORE ACCEPTING` band, so two decisions consume the height a professional tool would give to ten.
Finally the desktop view leaves the transcript pane and the inspector column two-thirds empty while
the shortcut hint sprawls across two mono lines mid-page — density is claimed but not delivered.
