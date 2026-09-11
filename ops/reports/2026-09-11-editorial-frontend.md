# Part A frontend: Editorial pass in the Queue tab

Date: 2026-09-11. Lane: frontend (`web/**`, `docs/AUDIO-EDITOR.md` outside `## API`).
Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\SPLICE-EDITORIAL-SPEC.md` Part A.
Design family: Desk Dense (`C:\Users\a8878\OneDrive\桌面\Style\library\desk-dense\entry.md`).

## What was built

**New API module** `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\editorialApi.ts`
- `runEditorial(episode, part, revision, profile, style)` POSTs `{revision, profile, style}`.
- `fetchEditorial(episode, part, profile?)` GETs the latest run, `null` on 404. The optional third
  argument is an addition to the brief: the landed backend reads `?profile=` on that route
  (`docs/API.md` `GET .../editor/editorial`), and a run belongs to one profile.
- `editorialQueryKey(episode, part, profile)` is the single react-query key shared by the Queue block
  and the transcript, so one fetch feeds both and a fresh run repaints both with no second request.
- Helpers: `marksOfKind`, `sectionsOf`, `chaptersOf`, `chaptersJson`, `completedAt`, `severityOf`,
  `editorialBadge`.
- Shape tolerance: the spec puts every mark in `marks`; the landed backend also publishes
  `chapters`, `flags` and `protect` as per-kind arrays. `marks` wins; the per-kind arrays are read
  only when `marks` carries nothing of that kind, so either shape renders.

**Editorial block** `web\src\editor\EditorialBlock.tsx`, mounted as the first child of the Queue
panel (`web\src\editor\ReviewQueue.tsx:203`).
- Style select (minimal / natural / tight) and **Analyze episode**. The confirm names the provider
  from the profile's ai-suggest status (`the configured AI CLI` when the server names none) and says
  the transcript is sent; while the draft is dirty a second line says the saved plan and the draft
  are untouched by the analysis, which is true: the pass writes only a run record.
- Rows, not cards: summary paragraph, structure (click to seek), keeps (seek, severity ticks,
  **Protect**), flags (seek, ticks), chapter points with one **Use as chapters** button and copy that
  says the manifest is not written, dropped marks in a `<details>`.
- Errors go to `role="alert"` and the previous run stays on screen; the empty state explains what the
  button would do.

**Actions are the parent's** (`web\src\editor\AudioEditorPage.tsx`)
- `onProtect` -> `protectRange` (`:240`) runs `protectSelection` through `change()`: one undo step,
  and `overlap` / `protected` / `range` map to the existing messages.
- `onUseChapters` -> `copyChapters` (`:253`) writes `chaptersJson` to the clipboard and sets the
  `role="status"` notice (`:399`). A browser that refuses the clipboard (plain-HTTP LAN URL) gets the
  failure message; nothing is written either way.

**Transcript marks** (`web\src\editor\EditorTranscript.tsx`)
- `keepMarks` (`:62`) gives every covered word `tx-keep` and the first word of each run
  `tx-keep-open` (the faint green left border). `coversUnit` is unchanged behaviourally; it now
  delegates to the exported `coversSpan` so a keep mark uses the same half-word coverage rule.
- `structureBoundaries` (`:75`) groups boundaries onto the first segment that has not ended before
  them; each renders as `p.tx-structure` with the section title above that segment (`:218`).
- Cut, proposal and protect decoration rules are untouched.

**Queue rows** carry `CUT` / `TIGHTEN` badges (`ReviewQueue.tsx:280`) from
`decision.origin ?? item.origin` and the reason prefix, plus severity as one to three ticks (`:285`).
`origin`/`severity` were added as optional fields to `AISuggestedCut`, `PlanItem` (web types) and
`AutopilotDecision`; `provider` was added to `AISuggestStatus`.

**Relabel**: `review.aiSuggest` is now "Quick cut suggestions" in all five locales (it also loses the
emoji the Desk Dense guardrails forbid). Component untouched; the e2e selector followed the label.

**i18n**: 31 new keys in `web\src\editor\inspectorMessages.ts`, all five locales, typed by
`InspectorMessages` so a missing locale is a compile error.

## Verification

| Gate | Before | After |
| --- | --- | --- |
| `npx.cmd tsc -b` | 0 | 0 |
| `npx.cmd vitest run` | 324 passed | 355 passed (29 files) |
| `npx.cmd eslint .` | 0 errors | 0 errors (15 pre-existing react-refresh warnings) |
| `npm.cmd run build` | ok | ok |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 7 passed | 7 passed |
| `npx impeccable detect` | clean | clean (exit 0, no findings) |

New tests
- `web\test\editorial-block.test.tsx` (17): empty state; confirm names the provider and blocks the
  run when refused; generic provider fallback; the dirty line only while dirty; style/revision/profile
  sent and the run painted; summary/structure/keep/flag/chapter rendering; Protect calls `onProtect`
  with the mark range; structure and flag rows seek; one chapters button with the "writes nothing"
  copy; dropped marks folded with reasons; failed run alerts and keeps the previous run; controls
  disabled under the edit lock; plus the helper tests (ordering, severity clamp, chapter titles,
  badge rules).
- `web\test\editorial-api.test.ts` (7): endpoint and body; 404 as null; 409/502 statuses; query key
  per profile; profile query parameter; per-kind fallback arrays; `completedAt`.
- `web\test\review-queue.test.tsx` (+4): CUT badge with three ticks, TIGHTEN from the reason,
  unbadged ordinary rows, the block mounted above the tiers.
- `web\test\editor-transcript.test.tsx` (+4): keep run open/continue classes, keep beside edit marks,
  boundary grouping (including one past the last word), the rendered titled rule.
- `web\e2e\editor.e2e.ts` queue scenario: mocked `POST`/`GET .../editor/editorial` (404 until the
  first run), confirm accepted with the provider and "transcript" in the message, summary visible,
  structure/flag/dropped rendered, `tx-keep-open` and `tx-structure` in the transcript, **Protect**
  raises the item count by one and `saves === 0`.

## Open issues

1. The backend's `GET .../editor/editorial` takes `?profile=`; the brief's signature was
   `fetchEditorial(episode, part)`. The parameter is optional, so the documented call still works.
2. Reviewer votes on editorial candidates render through the existing consensus badge; no editorial
   run-history UI was built (`/editor/editorial/runs` is unused). It is out of the brief's Part A
   frontend scope but is the obvious next piece.
3. The badge reads `origin` from the autopilot decision or the plan item. If the backend's autopilot
   record does not carry `origin` through to decisions, an editorial `cut` row will fall back to no
   badge (a `tighten` row still self-identifies from its reason). Worth one integration check on EP5.
4. `dist/` was rebuilt for the Playwright run (`vite preview` serves it); no source consequence.
