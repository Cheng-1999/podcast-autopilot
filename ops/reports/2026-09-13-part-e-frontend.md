# Part E frontend (E1 absorption, E2 episode splitting)

Date: 2026-09-13. Lane: frontend (`web/**`, `docs/AUDIO-EDITOR.md` outside `## API`).
Base: HEAD fa7843c. Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\PART-E-SPEC.md`.

## History representation (the choice the spec asked to record)

`History` became generic in its snapshot: `History<S = DraftState>` with
`DraftState = { items: PlanItem[]; splits: SplitPoint[] }`. **One stack carries both
halves**, so `change` / `undo` / `redo` keep their exact semantics and the dirty rule,
the tab draft, the project backup and the navigation guard cover splits with the logic
they already had. `changeItems` and `changeSplits` are the two short call-site helpers.

The *persisted* stack stays item-only. The server validates a draft backup's `history`
as `list[list[PlanItem]]` (`src/podcast_autopilot/server/editor.py:86` `DraftHistory`),
so a snapshot in any other shape would be refused. `storedHistoryOf(history)` drops the
splits on the way out; the draft's current `splits` ride beside the stack (a top-level
field in both the sessionStorage draft and the `PUT .../draft-backups` body, which
Pydantic ignores on an older server); `liftStored(stored, splits)` re-attaches them to
every restored snapshot on the way back. Consequence, by design: undo across a reload
walks the items exactly as it did before splits existed and never resurrects a
per-step split list that was never stored.

Generic `change`/`undo`/`redo`/`restoreHistory`/`boundHistory` also meant the existing
`editor-draft.test.ts` cases kept compiling against `History<PlanItem[]>` unchanged.

## E1 absorption

`absorbCut(items, range, id, reason, mode)` in `web/src/editor/draft.ts:114`, wrapped by
`cutSelection` (items only) and `cutSelectionResult` (items plus the absorbed ids).
Rule, exactly as specified: enabled `protect` overlap still throws `protected`; any
`fade` overlap still throws `overlap`; a `mute` new item throws `overlap` on any enabled
cut; enabled cuts wholly inside are dropped and their ids land in the new row's reason
as `<reason> absorbs: <id> <id>`; a partly overlapping enabled cut is trimmed (one
remainder keeps the row's own id, a punched-out middle becomes `-a`/`-b`); a remainder
under 10 ms is absorbed instead (float epsilon `1e-9`, so exactly 10 ms is kept);
enabled filler/repeat inside the range are kept but disabled; disabled cuts inside are
removed by the existing carve.

Open parity question for the backend lane: the reason suffix is spelled
`"manual absorbs: pause-1 pause-2"` (single space between ids). If `plan.carve_for_cut`
picks a different separator the endpoint-parity test will catch it; the frontend format
is one string literal in `absorbCut` and is trivial to change.

## E2 splitting

- `SplitPoint`, `PlanResponse.splits?`, `DeliverableEpisode`, `DeliverablesResponse.episodes?`
  in `web/src/api/types.ts`.
- Domain in `draft.ts`: `checkSplit` (bounds, 30 s spacing, not inside an enabled
  cut/filler/repeat or a protected region, the colliding item's id attached to the
  error), `addSplit`, `updateSplit`, `removeSplit`, `nextEpisodeNumber`, `episodesOf`,
  `editedDuration`, `isSplitError`.
- **Deviation from the spec, deliberate**: the Episodes tab shows the edited length
  computed from the draft (`editedDuration`) instead of from the last receipt's segment
  map. The draft answer is correct for what is on screen, needs no new API, and does not
  depend on a render having happened. If the receipt segment map is wanted later it can
  be layered on as a second column.
- `EpisodesPanel.tsx`: rows, Add split at playhead, inline number/title committed on
  blur or Enter (so typing a title is one undo step, not one per keystroke), Remove,
  Seek, and a `role=alert` line naming the refusal.
- Canvas rules: `splitRules(splits, from, to, pixels)` in `splitRules.ts` is the shared
  geometry; `Overview` passes the whole recording, `Timeline` passes its window (and
  drops what falls outside it). Both draw a white dashed 1 px rule with a mono episode
  number. Transcript: `splitBoundaries` + `.tx-split` reusing `.tx-structure`.
- `EditorialBlock` structure rows gained **Split here**, threaded through `ReviewQueue`.
- `DeliverablesPage` lists one row per episode (number, title, duration, MP3, chapters,
  receipt), inside an `overflow-x: auto` wrapper for phone width.
- Message keys added to all six editor catalogs (en, zh-TW, zh-CN, ja, ko, es) and the
  five app catalogs for the deliverables keys.

## Verification

| gate | before | after |
|---|---|---|
| `npx.cmd tsc -b` | 0 | 0 |
| `npx.cmd vitest run` | 444 | 481 (+37) |
| `npx.cmd eslint .` | 0 errors | 0 errors (25 pre-existing warnings) |
| `npm.cmd run build` | ok | ok |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 8 | 10 |
| `npx.cmd impeccable detect` | clean | clean (exit 0) |

Note for whoever runs the e2e next: `editor.playwright.config.ts` serves `dist/` through
`vite preview`, so `npm.cmd run build` has to run after every source change or the suite
tests a stale bundle. Two of my first failures were exactly that.

## Existing assertions that had to move (and why)

- `editor-draft.test.ts` "rejects invalid ranges and overlaps with active cuts or fades"
  became "…overlaps with a fade": a cut over an enabled cut is no longer a refusal, and
  the case now asserts the trim instead. The fade refusal is unchanged.
- `editor-api.test.ts` `backupProjectDraft` gained the `splits` argument.
- `editorial-block.test.tsx` / `review-queue.test.tsx` harnesses gained `onSplit`.
- The e2e "cut over a protected region" expectation is untouched and still passes.

## Unresolved

1. Reason-suffix separator parity with `plan.carve_for_cut` (see above).
2. Edited duration comes from the draft, not the receipt segment map (see above).
3. Splits are not yet per-step in the persisted undo stack; a reload restores the
   items' stack with the draft's current splits attached. Changing this needs the
   server's `DraftHistory` model to accept `{items, splits}` snapshots, which is the
   backend lane's file.
4. The split-inside-protected-region rule refuses on the frontend; the exact 422 text
   the server returns is only exercised through a mocked response
   (`test/editor-api.test.ts` "sends the splits with the items and surfaces a 422 that
   names one"), not against the real endpoint.
