# Fix: transcript / timeline sync (EP5) — 2026-09-11

Branch `feat/dashboard`. Frontend only; no `src/**` or Python test touched. No git commit run.

## Root cause 1 — playhead and window never moved together

`seek()` set `audio.currentTime` and `time` but never `offset`; `onTimeUpdate` only
`setTime`. In a 10 s window, clicking a word at 03:15 left the waveform on 00:00–00:10.

Fix (`web/src/editor/AudioEditorPage.tsx`):
- `:126-127` `span` / `maxOffset` / `windowStart` derived once.
- `:198-215` `moveView()` (records `movedViewAt` + bumps `viewMoveId`) and
  `seek(value, follow = true)`, which centres the window when the target is outside it.
- `:399-406` `onTimeUpdate` page-scrolls (`offset = currentTime`) when the playhead
  leaves the window, only while playing and only if no manual window move in the last 3 s.
- `moveView` now backs the minimap (`:439`), Previous/Next window (`:417-418`),
  Timeline position slider (`:441`) and Zoom to selection (`:419`); `focusRange` keeps
  `offset = start - 1` and calls `seek(start, false)`.
- `EditorTranscript` gets `viewStart` / `viewMoveId` and scrolls to the first word of the
  new window on a manual move, reusing the existing 3 s user-scroll suppression
  (`web/src/editor/EditorTranscript.tsx:131-142`).

Evidence: e2e `the transcript, the window and the marks all follow the same timeline`
— clicking a word at 40 s moves Timeline position 0 → 35; in a 2 s window, playing past
the edge advances it beyond 40.

## Root cause 2 — spaces inserted between every word

`EditorTranscript` appended `" "` to every unit, so Chinese read `有 些 可 能` and English
split (`S ales`). Whisper keeps the separator inside the token and Chinese has none.

Fix: `EditorTranscript.tsx:202` renders `{unit.text}` verbatim;
`web/src/editor/editor.css:59-61` `.tx-seg { white-space: pre-wrap; }`.

Evidence: vitest `prints every word exactly as transcribed, adding no separators of its own`
(zh + en fixtures, DOM concat === `segment.text`); e2e asserts the same on two segments.

## Root cause 3 — whole sentence struck through by a silence cut

`markFor` marked on any overlap. EP5's leading pause cut `[0.30, 1.595]` overlaps the first
word `大家好,` `[1.23, 1.79]`, so the word turned red although only silence was removed.

Fix (`EditorTranscript.tsx:44-70`): exported `coversUnit()` — an edit marks a word only when
it covers ≥ 50 % of it (midpoint rule); `decorates()` skips any cut whose `reason` starts with
`pause ` (`autopilot.PAUSE_REASON_PREFIX`), since `plan-pauses` only shortens silence.

Evidence: vitest `leaves the words alone for a pause cut, which only shortens silence` and
`marks a word only when the edit covers at least half of it` (40 % → no mark, 60 % → `.tx-cut`,
same rule for `protect` and for disabled proposals); e2e asserts the pause-overlapped Chinese
word has no `.tx-cut` while the 60 %-covered word does.

## Files changed

`web/src/editor/AudioEditorPage.tsx`, `web/src/editor/EditorTranscript.tsx`,
`web/src/editor/editor.css`, `web/test/editor-transcript.test.tsx`,
`web/e2e/editor.e2e.ts`, `docs/AUDIO-EDITOR.md` (Transcript-driven editing bullets only).

Also, per coordinator: audition Pre-roll / Post-roll inputs `max 10 step 0.5` → `max 5 step 0.1`
(default 1.5 unchanged), `AudioEditorPage.tsx:456-457`.

## Numbers

| check | baseline | after |
|---|---|---|
| `tsc -b` | 0 | 0 |
| `vitest run` | 280 | 283 |
| `eslint .` | 0 errors | 0 errors (12 warnings, all pre-existing `react-refresh` rule) |
| `npm run build` | 0 | 0 |
| `playwright --config editor.playwright.config.ts` | 6 passed | 7 passed |
| `npx impeccable detect` | — | clean |

Real-data check (read-only, `GET /api/episodes/ep5-ep09/parts/EP5/transcript`): the first 3
segments' `words` concatenate exactly to `text`. The EP5 plan holds 28 items, 11 of the 12
cuts are `pause ` cuts — those 11 false full-word strikes are gone; the 12th (`Abandoned …`)
still marks.

## Leftovers

- Test fixture `cut-1` in `editor-transcript.test.tsx` widened 0.4 → 0.2 s so it still covers
  half of the first word under the new rule.
- The e2e transcript mocks now carry Whisper-style leading spaces (`" we"`), so their words
  concatenate to the segment text. Word timings unchanged; existing assertions untouched.
- The window-follow arithmetic lives inline in `AudioEditorPage` and is covered only by e2e;
  extracting it would need a non-component export (react-refresh warning) or a new module.
- `npm run build` refreshed `web/dist`, which the dashboard on port 8766 serves live.
