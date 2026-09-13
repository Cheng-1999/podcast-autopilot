# Adversarial review — Part E frontend (E1 absorb + E2 episode splits)

Reviewer: fresh-context Claude session. Date: 2026-09-13. Target: uncommitted working tree vs HEAD fa7843c.
Contract: `docs/PART-E-SPEC.md`. Scope: `web/**` and `docs/AUDIO-EDITOR.md`. Strictly read-only; no repo file
was modified. Backend files were read only as the contract the frontend has to agree with.

Verification run: `npx.cmd tsc -b` → clean. `npx.cmd vitest run` over `editor-draft`, `episodes-panel`,
`overview`, `editor-api`, `editor-recovery`, `editor-transcript`, `editorial-block`, `deliverables-page`
→ 8 files, 124 tests, all pass. Playwright and build not run (out of scope per the brief).

**Verdict: fix_first.** Two high findings; both make the browser produce a plan the server refuses or
mis-renders. Everything else is medium or cosmetic.

---

## High

### H1 — A cut over a filler/repeat proposal produces a plan that will not save

`web/src/editor/draft.ts:138`

```ts
if (annotation && item.enabled && item.start >= start && item.end <= end) return [{ ...item, enabled: false }];
```

The proposal is left where it is, switched off. But the same call carves the enclosing `keep` out of
`[start, end)`, so the proposal is now inside no keep span, and `audit.py:265` applies the containment
check to **every** filler/repeat item, `enabled` or not:

```py
for item in kind_items:
    if not any(ks <= item.start and item.end <= ke for ks, ke in keep_spans):
        errors.append(f"{kind} item {item.id}: [{item.start}, {item.end}] is not inside any keep span")
```

`_effective_keep_spans` does not rescue it: with explicit keeps present it returns only the keeps, and on a
cut-only plan it returns the complement of all cuts — which excludes the new removal either way.

The backend lane read the spec's operative clause ("if a proposal would end up outside every keep span,
drop it with a rule in the result") and drops them: `plan.absorb_for_cut` returns them in
`dropped_proposals` with the rule `"<kind> <id> dropped: its audio is inside the new removal"`. So this is
also the parity break the spec's "identical on both sides" and the endpoint-parity test forbid, and it
falsifies the claim now written into `docs/AUDIO-EDITOR.md` ("a cut made in the browser and the same cut
made through the API produce the same plan").

- **Fix:** drop the branch; let an annotation fully inside the range fall through to the carve, which
  already returns `[]` when no pieces survive. Optionally surface a count the way `absorbed` is surfaced.
- **Repro:** editor with `keep [0,60]` and an enabled `filler [12, 12.3]`. Select 10–20 → **Cut selection**
  → **Save** → 422 `filler item filler-1: [12, 12.3] is not inside any keep span`.
- Note: `web/test/editor-draft.test.ts` "disables the filler and repeat proposals it covers instead of
  dropping them" asserts the wrong contract and must be inverted with the fix. See T2 below.

### H2 — `SplitPoint.episode` is typed as required, but the backend makes it optional

`web/src/api/types.ts:179` declares `episode: number`. `plan.py:118` declares `episode: int | None = None`
("None means one more than the episode before it"), `cli.py:842` defaults `--episode` to `None`, and
`plan.py:201` pops the key entirely when it is None. So a plan written by
`python -m podcast_autopilot splits ep.yaml --part voice --at 33:00 --title "X"` reaches the editor with no
`episode` key at all, and every consumer reads `undefined`:

- `EpisodesPanel.tsx` → `value={String(episode)}` puts `"undefined"` into an `<input type="number">`.
- `draft.ts:337` `nextEpisodeNumber` → `Math.max(n, undefined)` → `NaN` → the next added split carries
  `episode: NaN`, which `JSON.stringify` sends as `null`. Silent numbering corruption.
- `Overview.tsx:99` / `Timeline.tsx:104` paint the literal string `undefined` beside the rule.
- `recovery.ts:46` `parseSplits` requires `Number.isInteger(split.episode)`, so a session draft holding such
  a split fails validation and the **entire** split list is discarded on restore.

- **Fix:** type it `episode: number | null` and resolve it once on read — `episodesOf` already walks the
  splits in order and can assign `previous + 1` where the number is absent, the same rule the backend
  documents.
- **Repro:** `python -m podcast_autopilot splits <ep>.yaml --part voice --at 33:00 --title "Second half"`,
  then open the editor's Episodes tab.

---

## Medium

### M1 — 10 ms remainder rule differs by one epsilon from the backend

`web/src/editor/draft.ts:129-130` uses `>= MIN_CUT_REMAINDER - 1e-9`; `plan.py:342` uses a bare
`head < MIN_CUT_REMNANT_S` with no epsilon. For cut `[9.99, 12]` and a new cut `[10, 20]`, the float head is
`0.00999999999999979`: the frontend keeps the `[9.99, 10]` remnant, the backend absorbs the whole row. Same
input, different items — exactly what the spec's parity test is meant to catch.

- **Fix:** delete `- 1e-9` from both lines (and let the "exactly 10 ms" test assert absorption), or add the
  same epsilon backend-side. One lane has to move; they cannot both be right.
- **Repro:** `absorbCut([keep, cut(9.99, 12)], {start:10,end:20}, "m")` vs
  `plan.absorb_for_cut([keep, cut(9.99,12)], 10, 20)`.

### M2 — A split at exactly a cut's start passes in the browser and 422s on save

`web/src/editor/draft.ts:327` — `item.start < at && item.end > at` (start exclusive).
`audit.py:88` — `it.start <= at < it.end` (start inclusive). A split placed on a cut's first sample is legal
locally and illegal server-side.

This is reachable, not theoretical: clicking a cut row in the Edits tab calls `focusRange`, which seeks the
playhead to exactly `item.start`; **Add split at playhead** then lands on that boundary.

- **Fix:** make `inside` `item.start <= at && item.end > at`, matching the audit. Note the existing test
  "A boundary of the cut is not inside it" checks only the `end` boundary, so it will not catch this.
- **Repro:** enabled cut `[100, 120]`; select that row in Edits; Episodes tab → Add split at playhead →
  accepted; Save → 422 `split ...: at 100s is inside removed item cut-1`.

### M3 — `splitAt` throws inside a `setHistory` updater, the hazard the file next to it documents

`web/src/editor/AudioEditorPage.tsx:309`

```ts
setHistory(current => changeSplits(current, addSplit(current.present.splits, ...)));
```

`protectRange` eleven lines above carries the explicit warning: *"Computed here, not inside the updater: an
updater can run during render, where an overlap throw escapes this catch and tears down the editor."*
`addSplit` throws on every refusal, so **Split here** on a structure boundary that sits inside a cut can
escape the surrounding `try` instead of showing the message. (`acceptSuggestion` has the same shape, but it
is pre-existing at HEAD — out of scope for this diff, worth a separate task.)

- **Fix:** compute `addSplit(splits, items, ...)` from the render-scope `splits`/`items` before calling
  `setHistory`, as `protectRange` does.
- **Repro:** enabled cut spanning a structure boundary → Queue tab → **Split here** on that row.

### M4 — Two episodes may take the same number, silently

`EpisodesPanel.tsx:58` accepts any `episode >= 1`; `audit.py:78` only rejects negatives. Two splits numbered
10 both assemble to `out/<ep>/ep10/ep10.mp3` — one overwrites the other with no warning anywhere.
`DeliverablesPage.tsx` compounds it with `key={entry.episode}` (duplicate React key).

- **Fix:** in `commit`, refuse a number already used by another split or by `baseEpisode`, with a message;
  key the deliverables row on `episode` + index.
- **Repro:** two splits; set the second's number field to match the first's; Save; run assemble.

---

## Low

- **L1** `draft.ts:337` `nextEpisodeNumber` is `max + 1` regardless of position, so a split inserted *before*
  the existing ones gets the *highest* number. `episodes-panel.test.tsx:85` locks this in
  (`[[900, 11, ""], [1800, 10, ...]]`). Either renumber by source order on insert, or say so in the hint.
- **L2** Carved-piece ids diverge: frontend `${item.id}-${id}-a/-b` (draft.ts:135, :143), backend `item.id`
  for the head and `${item.id}-b` for the tail (plan.py:347-354). Harmless to the audit, but the same edit
  made on the two sides yields different ids.
- **L3** `DeliverablesPage.tsx` column header is `t("deliverables.duration", { duration: "" })`, whose string
  is `"Duration: {{duration}}"` — the header renders with a dangling colon. Add a bare label key.
- **L4** `deliverables.episodesHint` was added to all five locale files and is never rendered. Dead key.
- **L5** `editor.absorbed` is `"Cut absorbs {{count}} smaller cuts"` — reads "1 smaller cuts" at count 1
  (en and es; the CJK/KO strings are fine).
- **L6** The five new `deliverables.*` keys were appended onto the tail of an existing long line in each of
  `web/src/i18n/messages/{en,zh-TW,zh-CN,ja,ko}.ts`, so the diff shows a whole-line rewrite. Cosmetic, but it
  makes the next locale diff unreadable.

---

## Areas with no findings, and how each was checked

- **Type and test health.** `npx.cmd tsc -b` clean. 124 tests across the eight touched vitest files pass.
- **History representation covers every consumer.** Read each call site of `history.present`: `change`/`undo`/
  `redo` are generic over the snapshot (`draft.ts:63-73`); `changeItems`/`changeSplits` keep the other half by
  reference; `isDirty` (`draft.ts:289`) compares `state.splits` against `snapshot.plan.splits ?? []`; the
  navigation guard and `beforeunload` read that same `dirty`; `backupIdentity` (`AudioEditorPage.tsx:160`)
  and the sessionStorage draft (`:218`) both include the splits; `storedHistoryOf`/`liftStored` keep the
  persisted stack item-only because `editor.DraftHistory` validates it as `list[list[PlanItem]]`, and the
  restore paths at `:509` and `:772` re-attach the restored draft's own splits. Sound.
- **Rule-offset arithmetic.** `splitRules` is `(at - from) / (to - from) * pixels`; `Overview.tsx:68` uses
  `seconds / duration * width` with `splitRules(splits, 0, duration, width)`, and `Timeline.tsx:59` uses
  `(seconds - start) / span * width` with `splitRules(splits, start, start + span, width)`. Both pass the same
  `width` the rest of their canvas is drawn with, and both scale by `dpr` after. Consistent.
- **Existing protect expectations.** `web/e2e/editor.e2e.ts:171` still expects
  `"conflicts with protected audio"` after a cut over a protected range; `absorbCut` keeps the `protected`
  throw as its first branch, so that path is unchanged. Verified by reading, not by running Playwright.
- **e2e asserts behaviour, not markup.** Both new specs drive real controls and check outcomes: item counts
  before/after absorb, the status text, `data-undo-depth`, undo→redo round trip, the PUT body's actual
  `splits` payload, and two `tr[data-episode]` rows with the right href on the deliverables page.
- **Desk Dense.** `inspector.css:491-533` uses the existing tokens (`--row-height`, `--border-subtle`,
  `--font-size-xs`, `label-caps`, `mono tabular-nums`), hairline row separators, no rounded-card-with-shadow
  container, no new colour. `.tx-split` reuses `.tx-structure` with a dashed rule, as the spec asked.
- **390 px.** Read the CSS rather than a browser: `.episode-row` is `flex-wrap: wrap` with
  `.episode-title { flex: 1 1 120px; min-width: 0 }`, and the deliverables table is inside an
  `overflow-x: auto` div. No fixed width exceeds the viewport. Not visually confirmed.
- **Five languages.** All new `editor.*` keys exist in en/zh-TW/zh-CN/ja/ko **and** es in
  `editor/messages.ts`; `editorial.splitHere`/`splitHint` exist in all five locales of
  `inspectorMessages.ts` (that file has no `es` block at HEAD either, so no regression); the five
  `deliverables.*` keys exist in all five `i18n/messages/*.ts` files. `tsc` would have caught a gap, since
  each locale is a `Record<MessageKey, string>`.
- **docs/AUDIO-EDITOR.md.** Matches the shipped UI control-for-control (tab position, button labels, commit-
  on-blur-or-Enter, the refusal list, the undo semantics, the deliverables row). The one false sentence is
  the parity claim, which H1/M1/L2 falsify.

---

## Test-validity spot checks (3)

1. **`editor-draft.test.ts` — "absorbs a cut whose remainder would be shorter than 10 ms": valid, but it
   certifies a threshold the backend does not share.** It exercises both sides of the boundary with distinct
   expectations (5 ms → absorbed; exactly 10 ms → kept), so it would fail on a changed constant or a flipped
   comparison — a real test. Its problem is M1: the "exactly 10 ms is kept" case is the one the backend
   absorbs, so the test is a passing certificate for a divergence.
2. **`editor-draft.test.ts` — "disables the filler and repeat proposals it covers instead of dropping them":
   well-formed but encodes the wrong contract.** It asserts precise post-state
   (`[[12, 12.3, false]]`, `[[14, 15, false]]`) and would catch a regression in the behaviour it describes.
   But that behaviour is H1: the test will keep passing while the plan it blesses is refused by the audit.
   It must be inverted along with the fix, not kept.
3. **`overview.test.tsx` — "split rule offsets": valid, with a coverage gap around it.** Exact pixel
   expectations (`x: 400`, `x: 800`) on unsorted input, plus the out-of-window and degenerate-span cases; any
   off-by-one or lost sort fails it. It tests `splitRules` in isolation, though — nothing asserts that
   `Overview` and `Timeline` hand it the same window they draw the rest of the canvas with. I verified that
   by reading both `x()` definitions; it is not defended by a test, and a future change to either window
   calculation would go unnoticed until someone looked at a screenshot.

---

## Must-fix before commit

1. **H1** — drop filler/repeat proposals left with no audio instead of disabling them
   (`draft.ts:138`), and invert `editor-draft.test.ts` "disables the filler and repeat proposals…".
2. **H2** — make `SplitPoint.episode` nullable in `web/src/api/types.ts:179` and resolve the number on read,
   so a CLI-made split does not paint `undefined` or poison `nextEpisodeNumber` with `NaN`.
3. **M1** — remove the `- 1e-9` epsilon at `draft.ts:129-130` (or push the same epsilon into `plan.py:342`);
   update the "exactly 10 ms" assertion to whichever side wins.
4. **M2** — `draft.ts:327` `inside` must use `item.start <= at`, matching `audit.py:88`.
5. **M3** — compute `addSplit(...)` outside the `setHistory` updater in `AudioEditorPage.tsx:309`.
6. **M4** — refuse a duplicate episode number in `EpisodesPanel.commit`, and stop keying the deliverables
   row on `entry.episode` alone.

The low findings (L1–L6) are fine to fold into a follow-up.
