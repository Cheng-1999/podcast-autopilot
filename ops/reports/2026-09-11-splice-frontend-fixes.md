# Part B frontend — fixes for the 2026-09-11 adversarial review

Repo: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot`, branch `feat/dashboard`, no commit made.
Source review: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\ops\reports\2026-09-11-review-splice-frontend.md`.
Ownership respected: only `web/**` and `docs/AUDIO-EDITOR.md` (outside its `## API` section) were touched.

## Findings addressed

| # | Finding | Where | Pinned by |
|---|---|---|---|
| 中-1 (frontend half) | preview scheduled while the edit lock is held | `web/src/editor/JoinStrip.tsx:81,86,105` | `join-strip.test.tsx` "never previews while the editor holds the edit lock, and previews when it clears" |
| 中-2 | failed preview indistinguishable from a good one | `web/src/editor/JoinStrip.tsx:150`, `web/src/editor/editor.css:74-76` | "announces a failed preview and paints it red, never as muted body text" |
| 低-3 | audition of a join whose cut left the draft | `web/src/editor/QCPanel.tsx:15,33,268`, `web/src/editor/AudioEditorPage.tsx:582` | `qc-panel.test.tsx` "never auditions a join whose cut has left the draft" |
| 低-4 | gap/crossfade blank on every unrelated edit | `web/src/editor/JoinStrip.tsx:27,39-43,81,100,110` | "keeps the gap and crossfade on screen while the next preview is in flight" |
| 低-5 | flagged-but-unscored join got a muted dot | `web/src/editor/QCPanel.tsx:259` | "marks a flagged join amber even when the receipt scored nothing" |
| 低-6 | no client clamp on the overrides | `web/src/editor/JoinStrip.tsx:29-56,117` | "clamps a typed override to the range the server audit accepts" |
| 低-7 | doc gaps + scores hint on an unscored list | `docs/AUDIO-EDITOR.md:135-152,296-303`, `web/src/editor/QCPanel.tsx:250` | doc prose; the hint by the 低-5 test's second assertion |

### 中-1, in detail

`POST /editor/joins` is still `@exclusive_edit`. The frontend now:

- never schedules the debounced POST while `disabled` (`busy || backupPending`), so a save,
  render, audition or project backup no longer races the strip for the episode lock;
- lists `disabled` in the effect deps (`JoinStrip.tsx:105`), so the preview runs by itself the
  moment the lock clears — a 409 that did land can no longer sit on screen until the next edit;
- keeps showing `editor.join.loading` while it waits, and the last join's numbers stay visible.

### 低-4, in detail

`Strip` carries the join on `loading` and `failed` as well as `ready` (`JoinStrip.tsx:24-28`).
`kept(strip, targetId)` (`:39-43`) only returns a join whose own `cut_id` still matches the
selected item, so a retained join can never describe the previous cut — asserted in
"cancels the request in flight when the selection moves to another cut" (`gap` reads `""`).

### 低-6, in detail

`BOUNDS` (`JoinStrip.tsx:33-36`) mirrors the `min`/`max` on the two number inputs (gap 0-2000 ms,
crossfade 0-500 ms) and `clamp()` (`:45-56`) applies it in `write()`, inside the bounds
`audit.py:147-152` enforces, so a typed `9999` or `-50` never reaches `item.splice`.

## Deliberately not fixed

- **`@exclusive_edit` on `POST /editor/joins`** (`src/podcast_autopilot/server/editor.py:157-159`).
  The one-line backend removal belongs to the other lane (`src/**`), which is editing the same
  checkout concurrently; the task's ownership rule forbids touching it. The frontend gate above
  removes the collision the review reproduced, but the endpoint still serializes against any
  other editor request that arrives inside the same window, so the backend line is still wanted.
- **e2e assertion that the QC audition actually fires** (review's "weak spot" note, not on any
  must-fix list). `editor.e2e.ts` is shared with the other lane's scenario edits this pass;
  the behaviour is covered by the two `qc-panel.test.tsx` audition tests instead.

## Verification (all from `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web`)

| Gate | Result |
|---|---|
| `npx.cmd tsc -b` | exit 0, no output |
| `npx.cmd vitest run` | 27 files, **324 passed** (baseline before this pass: 318) |
| `npx.cmd eslint .` | 0 errors, 12 pre-existing `react-refresh` warnings |
| `npm.cmd run build` | built in 2.35s, exit 0 |
| `npx.cmd playwright test --config editor.playwright.config.ts` | 7 passed |
| `npx.cmd impeccable detect` | clean (repo root and `web\`), exit 0 |

## Mutation checks (each fix reverted in place, suite re-run, then restored)

- `if (disabled) return;` removed → "never previews while the editor holds the edit lock" fails.
- `.join-line[data-join-status="failed"]` rule deleted → "announces a failed preview…" fails.
- `auditionable(...)` guard removed → "never auditions a join whose cut has left the draft" fails.
- retention (`kept(previous, targetId)` → `null`) removed → "keeps the gap and crossfade…" fails.
- `clamp(patch)` → `patch` → "clamps a typed override…" fails.
- dot order reverted → "marks a flagged join amber even when the receipt scored nothing" fails.

Six mutations, six distinct failures; no other test moved.

## Files changed

- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\JoinStrip.tsx`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\QCPanel.tsx`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\AudioEditorPage.tsx`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\src\editor\editor.css`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\join-strip.test.tsx`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\web\test\qc-panel.test.tsx`
- `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\AUDIO-EDITOR.md`

No locale key was added or removed, so the five-locale parity the review verified is unchanged.
