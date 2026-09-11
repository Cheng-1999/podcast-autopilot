# Adversarial review — Part B frontend (splice joins)

Date: 2026-09-11. Reviewer: fresh-context Claude session, read-only.
Target: uncommitted working tree vs HEAD `daf8b36`, `web/**` + `docs/AUDIO-EDITOR.md`.
Contract: `docs/SPLICE-EDITORIAL-SPEC.md` "Frontend (Part B)" (lines 142-152, 162-164).

Verification run (repo untouched):
- `npx.cmd tsc -b` in `web\` — clean, no output.
- `npx.cmd vitest run` — **318 passed / 27 files** (baseline 283; +35 = 13 join-strip,
  12 splices-api, 7 QC joins, 3 queue).
- Playwright and `npm run build` deliberately not run (another lane).
- Mutation testing done on a throw-away copy under the session scratchpad with a
  junction to `web\node_modules`; the junction was removed afterwards and
  `web\node_modules` verified intact (179 entries). No repo file was modified.

## Findings

### 中-1 — the debounced join preview takes the episode edit lock, so it fights every other editor write
`web/src/editor/JoinStrip.tsx:52-62` (and `:66`, deps).
The strip fires `POST .../editor/joins` on every 500 ms pause. That endpoint is
`@exclusive_edit` (`src/podcast_autopilot/server/editor.py:157-159`), and
`jobs._episode_busy_locked` counts `self._editing` as busy
(`src/podcast_autopilot/server/jobs.py:368-374`), so two concurrent editor requests
never queue — the loser gets an immediate 409 "Episode is busy".

Repro A (inside the new feature): QC tab → click a flagged join row. The click calls
`onAudition("cut", id)` → `POST .../editor/splice-preview`, which is also
`@exclusive_edit` and runs ffmpeg (`editor.py:450-452`). The same click moves the
selection, so 500 ms later the strip posts `/editor/joins`; while the audition render
still holds the lock the strip reads "Join preview unavailable. Episode is busy…".
Its effect deps are `[id, part, revision, targetId, itemsKey, renderKey]`, so nothing
retries: the error stays until the user touches the draft again.

Repro B (worse direction): with a cut selected, edit any item and click Save inside the
next second. The joins analysis (spec budgets "a few seconds" for a 200-cut part) holds
the lock and the user's own `POST .../editor` returns 409; same for the 1500 ms project
backup at `AudioEditorPage.tsx:129-140`, which then shows "failed".

Fix (one line, backend lane): drop `@exclusive_edit` from `POST /editor/joins` — it
writes nothing, exactly the reason `get_part_joins` and `get_part_qc` carry none
(`routes.py:932-940`). Frontend belt-and-braces: don't schedule while `disabled`, and
add `disabled` to the effect deps so the preview runs when the job ends.

### 中-2 — a failed preview looks exactly like a normal one
`web/src/editor/JoinStrip.tsx:104`. `data-join-status` is written but no stylesheet
matches it (grep over `web/src`: the attribute appears only here), and the span is not
announced. A 409/422 therefore renders in `--text-muted` at `--font-size-xs`, visually
identical to the join line, on a strip the user is not looking at.
Fix: `.join-strip .join-line[data-join-status="failed"] { color: var(--semantic-red); }`
in `editor.css` and `role="status"` on the span.
Repro: stale revision (save in a second tab) → strip text changes, nothing else does.

### 低-3 — QC auditions a join whose plan item no longer exists
`web/src/editor/QCPanel.tsx:261`. Guard is `if (join.cut_id)`; the panel never sees the
draft items, and the joins come from the last receipt. The test named "never auditions
a join that belongs to no plan item" only covers `cut_id === null`.
Repro: export a part, delete (or disable) that cut, reopen QC, click the row →
`splice-preview` 422 lands in the editor's error banner.
Fix: pass `items` (or an `auditionable(id)` predicate) from `AudioEditorPage` and skip
`onAudition` when the id is not in the draft.

### 低-4 — the gap and crossfade boxes blank out on every unrelated draft edit
`web/src/editor/JoinStrip.tsx:111,122`. While `status === "loading"` the component has
no `join`, so with no override the value falls back to `""`. Any change anywhere in the
plan (accepting a queue proposal, another item's gain) re-arms the effect, so both boxes
empty for ≥500 ms and then repopulate.
Repro: select a cut, wait for the line, then toggle any other item — both numbers blink.
Fix: keep the last `join` in state while a new preview is in flight instead of
collapsing to `{ status: "loading" }`.

### 低-5 — a flagged-but-unscored join gets a muted status dot
`web/src/editor/QCPanel.tsx:251`. `listen` is computed on the line above and sorts the
row first, but the dot is `muted` whenever `score === null`, even with flags.
Fix: `const dot: Dot = listen ? "amber" : join.score === null ? "muted" : "green";`
Repro: a receipt join with `score: null, flags: ["click"]` — first row, grey dot.

### 低-6 — no client-side clamp on the overrides
`web/src/editor/JoinStrip.tsx:110,121`. `min`/`max` on a number input do not stop typed
values; `-50` or `9999` is written to `item.splice` and only rejected server-side
(`audit.py:147-152`, 0–5000 ms / 0–1000 ms), so the strip shows an inline 422 and the
next Save fails with the audit error.
Fix: clamp in `write()` to the same bounds as the input attributes.

### 低-7 — doc gaps
`docs/AUDIO-EDITOR.md:135-143` does not say that Snap is checked when there is no
override (checked = the profile's policy, unchecked writes `snap: false`), nor that
emptying a number field clears that one override. `editor.qc.joinsHint` ("Measured on
the last export") is shown even when every join is unscored.

## Areas checked and clean, with the method

- **Strip fetch discipline.** `JoinStrip.tsx:42-66`: no request until `item` is a
  `cut`/`filler`/`repeat` (`JOIN_KINDS`, `splicesApi.ts:93`); 500 ms timer; cleanup sets
  `cancelled` and calls `controller.abort()`, so a late answer for the previous cut can
  never paint. Verified by mutation (below) and by `web/test/join-strip.test.tsx:99-155`.
- **Five locales.** All 22 new keys exist in `inspectorEn/ZhTW/ZhCN/Ja/Ko`
  (`inspectorMessages.ts:93-113, 209-229, 323-343, 437-457, 551-571`); parity is enforced
  by the `InspectorMessages` mapped type, `tsc -b` is clean, and `i18n.test.ts` +
  `i18n-rendering.test.ts` (74 tests) pass.
- **Undo / dirty / backup / guard.** `AudioEditorPage.tsx:497-503` writes through
  `change(history, updateItem(...))`, so an override is one undo step and `setSaved(false)`
  runs. `isDirty` (`draft.ts:281`) is a JSON compare, and clearing writes
  `splice: undefined`, which `JSON.stringify` drops — a cleared override returns the draft
  to not-dirty and saves byte-identically (`plan.strip_optional_item_fields`).
  `recovery.parseDraft` passes items through untouched, so a restored session keeps
  overrides. Inputs are disabled on `busy || backupPending`.
- **Queue badge ↔ cut id.** `ReviewQueue.tsx:89,250` keys the receipt joins by `cut_id`
  (`joinsByCutId` drops unattached ones) and looks up `item.id`, not `row.key`; rows
  without a plan item get nothing. Mutation-checked.
- **API shapes.** `splicesApi.Join` matches `splice.Join.to_dict` field for field; URLs
  match `routes.py:931` (`GET .../parts/{part}/joins`) and `editor.py:157`
  (`POST .../editor/joins`); the body `{revision, items, render?}` matches `Draft`
  (`editor.py:35-38`), and extra keys in `render` are ignored by pydantic. 404 → `null`
  is the "never exported" path on both sides.
- **Desk Dense.** No cards, shadows, icons or emoji in the new markup; flat 60 px score
  bar (`inspector.css:283-293`), `label-caps` section head, mono tabular numerals,
  semantic dots reused. No em-dash in any of the five locales' new strings (grepped).
- **390 px.** `.join-strip` is `flex: 1 1 100%` inside `.editor-toolbar`
  (`editor.css:2`, wrapping); the line has `min-width: 0; overflow-wrap: anywhere`; inputs
  are 72 px and win on source order over the 88 px toolbar rule. The queue grid track that
  grew (86→124 px, `inspector.css:49`) only applies above 760 px; below it the row is
  `flex-wrap` (`inspector.css:313-316`). `editor.e2e.ts:468-469` asserts
  `scrollWidth <= innerWidth` at 390 px *after* the strip is on screen.
- **e2e is real, not decorative.** `editor.e2e.ts:418-469` asserts the exact strip text,
  the rules title, that the request carries the browser's revision, that an override lands
  in the *next* request's `items`, the listen-first order, the flag titles and both queue
  numbers. Weak spot: it mocks `/editor/splice-preview` but never asserts the audition
  actually fired.

## Test-effectiveness spot checks (mutations on a scratchpad copy)

1. `JOIN_DEBOUNCE_MS 500 → 0` → 2 failures ("debounces the preview by 500 ms",
   "re-previews after the draft changes, once per pause"). **Effective.**
2. Cleanup reduced to `clearTimeout` only (no `cancelled`, no `abort`) → "cancels the
   request in flight when the selection moves to another cut" fails. **Effective** — the
   test asserts both the abort signal and that the late answer never paints.
3. `listenFirst(joins)` → `joins` in `QCPanel.tsx:249` → "lists listen-first" fails.
   **Effective.**
4. (bonus) Queue join lookup made id-blind → "shows the last export's join score …only
   for rows that have one" fails. **Effective.**

## Verdict

**fix_first.** The feature is well built — genuine debounce+abort, real undo/dirty
integration, real assertions — but the strip fires a lock-taking request on a timer,
which is a cross-lane defect worth settling before this lands.

Must fix before commit:
1. 中-1 lock contention: remove `@exclusive_edit` from `POST /editor/joins`, and gate the
   effect on `!disabled` (+ `disabled` in deps) so a failed preview recovers.
2. 中-2 style and announce the failed strip state.
3. 低-3 do not audition a receipt join whose plan item is gone from the draft.

Recommended in the same pass (cheap): 低-4 keep the last join while loading, 低-6 clamp
the overrides, 低-5 dot colour, 低-7 doc lines.
