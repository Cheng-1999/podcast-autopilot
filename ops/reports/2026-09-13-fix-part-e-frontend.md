# Fix round — Part E frontend (review 2026-09-13-review-part-e-frontend.md)

Lane: `web/**` + `docs/AUDIO-EDITOR.md` (Edit-only, `## API` untouched). No `git commit/stash/checkout` run
(binding reporting contract overrides the goal text's "commit when done"). Backend files read only, never
written; the other lane's `src/**`, `tests/**`, `docs/API.md` edits were present in the tree and left alone.

## Must-fix, one by one

### H1 — a cut over a filler/repeat proposal produced an unsavable plan
`web/src/editor/draft.ts` — the `if (annotation && item.enabled && ...) return [{ ...item, enabled: false }]`
branch is gone. Annotations now fall through to the carve, which returns `[]` when no piece survives, and the
id is recorded in a new `AbsorbResult.dropped` (`draft.ts:146`), mirroring `plan.CarveResult.dropped_proposals`.

Parity verified against the real backend, not by reading:

```
>>> absorb_for_cut([keep(0,60), filler("filler-1",12,12.3)], 10, 20)
dropped: ['filler-1'] | items: [('keep-a','keep',0.0,10), ('keep-b','keep',20,60.0)]
```

The frontend now produces the same two keeps and no filler. Test inverted as the review demanded:
`editor-draft.test.ts` "drops the filler and repeat proposals whose audio the new removal covers" — asserts
the drop, asserts `result.dropped`, asserts every surviving filler/repeat still lies inside a keep (the audit's
own rule), and adds a half-overlapping repeat that keeps its outside piece.

### H2 — `SplitPoint.episode` is optional on the wire
`web/src/api/types.ts:183` is now `episode?: number | null` with a comment naming `plan.py`'s `int | None`.
Resolution happens once, in `numberedSplits(splits, baseEpisode)` (`draft.ts:352`): source order, `previous + 1`
where the number is absent, an explicit number wins and the run continues from it. Consumers:

- `episodesOf` (`draft.ts:390`) and `nextEpisodeNumber` (`draft.ts:364`) read resolved numbers, so the Episodes
  tab never renders `undefined` and the next split is never `NaN`.
- `AudioEditorPage.tsx:80` memoises `drawnSplits` and hands it to `Overview`, `Timeline` and `EditorTranscript`
  — every read-only view. `EpisodesPanel` keeps the raw list on purpose: it *edits* the splits and must not
  write back a number the human never chose.
- `splitRules` now takes `NumberedSplit[]` (`splitRules.ts:11`), as do the three components' `splits` props, so
  `tsc` refuses a future caller that passes unresolved splits into a label.
- `recovery.ts:48` accepts an absent/null `episode` as valid, so one CLI-made split no longer discards the whole
  restored split list.

Tests: `editor-draft.test.ts` "numbers a split the plan left unnumbered as one past the episode before it";
`episodes-panel.test.tsx` "shows the resolved number for a split the plan left unnumbered" (field reads `10`,
next split is `11`, and the unnumbered split is written back unchanged); `editor-recovery.test.ts` round-trips
a `{id, at, title}` split and an explicit `episode: null`.

### M1 — the 10 ms epsilon
`draft.ts:132-133` lost `- 1e-9` on both lines. Frontend side moved, not the backend, because the backend's
bare `head < MIN_CUT_REMNANT_S` is the version the audit and the receipt already agree with. Backend check:

```
>>> absorb_for_cut([keep(0,60), cut("pause-1",9.99,12)], 10, 20)
absorbed: ['pause-1'] | cuts: []
```

The old "exactly 10 ms is kept" assertion was a passing certificate for the divergence; it is replaced by
"compares the 10 ms remainder the way the backend does, with no epsilon" (asserts `10 - 9.99 < 0.01` explicitly,
then asserts absorption), and the keep-the-remainder case moved to a remainder of 20 ms, which is genuinely
longer than the threshold in binary floating point.

### M2 — split at a cut's first sample
`draft.ts:333` `inside` is now `item.start <= at && item.end > at`, matching `audit.py:88`'s
`it.start <= at < it.end`. Unit assertions added for both a cut's start and a protect's start, plus the
end boundary which stays legal. Pinned end-to-end as well (below).

### M3 — `addSplit` thrown from inside a `setHistory` updater
`AudioEditorPage.tsx:317` computes `addSplit(...)` in render scope and passes the result into the updater,
exactly as `protectRange` does eleven lines above, with the same comment explaining why.

This one is **not** latent: verified by reverting the fix, rebuilding and re-running the e2e — the Playwright
run fails, because in the production build the throw escapes the handler's `try` (React's eager-state path
bails out once the update queue is non-empty, so the updater runs during render). Verified again after
restoring the fix. The same negative check was run for M2 alone: also fails without it. Both pins are real.

### M4 — two episodes with one number
`EpisodesPanel.tsx:58-66`: `commit` resolves the numbers, then refuses a number already carried by another
split or by `baseEpisode` with a new `editor.episodes.duplicate` message (en / zh-TW / zh-CN / ja / ko / es).
`DeliverablesPage.tsx:159` keys the row on `${entry.episode}-${index}` so a server that still lists a
collision shows both rows instead of collapsing them behind one React key.
Tests: `episodes-panel.test.tsx` "refuses an episode number another episode already carries" (another split,
then the manifest's own, then a free number that commits); `deliverables-page.test.tsx` "lists both rows when a
run produced two episodes under one number" (two rows, and no React duplicate-key `console.error`).

## Low findings

- **L3 fixed** — `deliverables.durationLabel` added to all five locale files; the column header no longer
  renders "Duration:" with a dangling colon (`DeliverablesPage.tsx:151`).
- **L4 fixed** — the dead `deliverables.episodesHint` key removed from all five locale files.
- **L5 fixed** — `editor.absorbedOne` added in all six editor locales; the status line picks it at count 1
  (`AudioEditorPage.tsx:346`). The e2e's "Cut absorbs 2 smaller cuts" path is unchanged.
- **L1 not fixed** — `nextEpisodeNumber` is still highest + 1 regardless of insert position. Renumbering by
  source order on insert is a behaviour change beyond the review's must-fix list, the spec says only "the next
  episode number", and `episodes-panel.test.tsx:85` and the split e2e both lock the current rule. M4 removes the
  harm it could do: a number that collides is now refused where it is typed.
- **L2 not fixed** — carved-piece ids still diverge (frontend `${item.id}-${id}-a`, backend `${item.id}-a`).
  Adopting the backend scheme would make the frontend collision-prone in a way the backend is not: the browser
  can carve the same keep repeatedly in one session with no round trip, and two carves of `keep` would both
  produce `keep-b`. The backend carves once per request. The audit does not read ids, so the divergence is
  cosmetic; making them identical safely needs an id-uniqueness pass on both sides, which is a separate task.
- **L6 not fixed** — the appended-onto-one-long-line locale keys. Rewrapping those five files touches every
  locale line again and would collide with the next locale diff rather than help it; the two keys this round
  touched (`durationLabel` added, `episodesHint` removed) went in on the same lines they already lived on.

## Acceptance

| gate | result |
|---|---|
| `npx.cmd tsc -b` | clean |
| `npx.cmd vitest run` | 34 files, 486 tests, all pass (481 before) |
| `npx.cmd eslint .` | 0 errors, 25 warnings (all pre-existing `react-refresh/only-export-components`) |
| `npm.cmd run build` | built, 0 errors |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 10 passed |
| `npx.cmd impeccable detect` (changed files, `--json`) | `[]` |

Note on the e2e: `editor.playwright.config.ts` serves `vite preview` over `dist`, so **every** Playwright run
must be preceded by `npm.cmd run build` or it silently tests the previous bundle. The first negative checks in
this session were invalid for exactly that reason and were re-run after a rebuild.

## Changed files

- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\draft.ts` — H1 (:111-146), M1 (:132-133),
  M2 (:333), H2 (:346-364, :390)
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\api\types.ts:183` — H2
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\AudioEditorPage.tsx:80,:317,:346` — H2, M3, L5
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\EpisodesPanel.tsx:58-66` — M4
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\splitRules.ts:11` — H2
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\Overview.tsx:32`,
  `Timeline.tsx:15`, `EditorTranscript.tsx:92,:205` — H2 (`NumberedSplit` props)
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\recovery.ts:48` — H2
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\messages.ts` — `editor.episodes.duplicate`,
  `editor.absorbedOne` in six locales
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\pages\DeliverablesPage.tsx:151,:159` — L3, M4
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\i18n\messages\{en,zh-TW,zh-CN,ja,ko}.ts` — L3, L4
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\editor-draft.test.ts`,
  `episodes-panel.test.tsx`, `editor-recovery.test.ts`, `deliverables-page.test.tsx`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\e2e\editor.e2e.ts` — M2 + M3 pin inside
  "autopilot queue tiers proposals…"
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\AUDIO-EDITOR.md` — the false parity claim replaced
  (proposals are dropped, not disabled), the unnumbered-split rule and the duplicate-number refusal documented,
  and the start-inclusive split boundary stated

## Open

- Not committed, per the reporting contract. HEAD is still `c9dc2e0` + the two lanes' working tree.
- `acceptSuggestion` has M3's shape and is pre-existing at HEAD; the review put it out of scope and it is
  untouched here. Worth its own task.
- The parity claim in `docs/AUDIO-EDITOR.md` is now true for absorption, the 10 ms rule and split placement,
  and false only for carved-piece ids (L2). The doc does not claim id equality.
