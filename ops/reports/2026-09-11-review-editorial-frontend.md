# Adversarial review — Part A editorial pass, frontend

Date: 2026-09-11. Reviewer: fresh context, read-only. Target: uncommitted working tree vs HEAD `62b7ffd`.
Contract: `docs/SPLICE-EDITORIAL-SPEC.md` Part A → "Frontend (Part A)".
Scope: `web/**` and `docs/AUDIO-EDITOR.md`. Backend files (`src/**`, `docs/API.md`) not reviewed.

Verdict: **fix_first**. One high-severity layout break, two medium trust/usability gaps that must go
before commit. The logic, the trust boundary and the copy are otherwise sound and honest.

---

## Findings

### HIGH

**1 · Editorial badge breaks the queue row grid.**
`web/src/editor/ReviewQueue.tsx:279-287`, `web/src/editor/inspector.css:49`.
`.editor-queue .queue-row` is `display: grid` with exactly six tracks
(`112px 44px minmax(0,1fr) 124px 80px 184px`) and the row has exactly six children. The badge and
the severity ticks are inserted as a 7th and 8th child, so auto-placement shifts everything one or
two tracks right: reason lands in the 124px track, confidence in 80px, consensus in 184px, and
`.queue-actions` falls into an **implicit second row** in the 112px and 44px tracks — the A / O /
Accept buttons (52px each, `inspector.css:126`) are clipped in a 44px cell. This contradicts the
invariant the file states in its own comment at `inspector.css:47-48` ("every row must put Accept
under Accept"), and because only badged rows are affected the whole tier list goes ragged.
Only above 760px; below it `inspector.css:313` switches the row to `flex-wrap` and it is fine.
*Fix:* wrap badge + ticks in one `<span class="queue-kind-extra">` and give the grid a seventh
track (rendered always, empty when there is no badge), or place them inside the existing
`.queue-kind` cell.
*Repro:* viewport ≥ 900px → Queue tab → any row whose decision has `origin: "editorial"` →
its Accept/audition buttons sit on a second line, its reason is truncated to 124px.
Not caught by tests because jsdom computes no layout (see effectiveness note c).

### MEDIUM

**2 · "Use as chapters" cannot work on the documented deployment.**
`web/src/editor/AudioEditorPage.tsx:255`. `navigator.clipboard.writeText` is the *only* delivery
path for the chapter JSON. `docs/DASHBOARD.md:16` documents the dashboard as LAN-served over plain
HTTP on port 8765 with no authentication; `navigator.clipboard` is undefined in a non-secure
context, so the call throws, the catch fires, and the user sees `chaptersCopyFailed` every time
with no way to reach the JSON at all. The team already knows about this constraint — see the
comment at `AudioEditorPage.tsx:264` ("getRandomValues also works on the dashboard's plain-HTTP LAN
URL"). This is the codebase's first use of `navigator.clipboard`.
*Fix:* when `navigator.clipboard` is absent or throws, render the JSON into a selectable
`<pre>`/`<textarea>` in the chapter group instead of only reporting failure.
*Repro:* open `http://<lan-ip>:8765/episodes/<id>/editor` → Queue → Use as chapters → failure notice.

**3 · The candidates the pass just produced are invisible until autopilot is run again.**
`web/src/editor/EditorialBlock.tsx:78`. A successful run is written to the query cache, but
`result.candidates` is never read (`EditorialRun.candidates`, `editorialApi.ts:48`, is dead — grep
finds no consumer) and no query is invalidated. Queue rows come from plan items plus the last
autopilot record, so newly derived cut/tighten proposals appear nowhere; the human reads a summary
and concludes the pass found no cuts. The spec says cut/tighten candidates "flow into the existing
tiers with a kind badge".
*Fix:* after a run, print a one-line count of `result.candidates` and
`queryClient.invalidateQueries({ queryKey: ["autopilot", id, part] })`, or say in copy that
Run autopilot tiers them.
*Repro:* analyze a part whose run returns non-empty `candidates` → tiers unchanged, no hint.

**4 · The consent gate fails open.**
`web/src/editor/EditorialBlock.tsx:73`:
`if (typeof window.confirm === "function" && !window.confirm(lines.join("\n"))) return;`
When `window.confirm` is missing or stubbed away, the condition is false and the run proceeds — the
whole transcript is sent to the configured CLI with no dialog. A consent check on an action that
exfiltrates the full transcript to an external process should fail closed.
*Fix:* `if (typeof window.confirm !== "function" || !window.confirm(...)) return;` and let the
tests keep mocking `confirm` (they already do, at `editorial-block.test.tsx:86`).
*Repro:* `delete window.confirm` in the console, click Analyze episode → POST fires, no dialog.

### LOW

**5 · Protect's error path can escape its own try/catch.**
`web/src/editor/AudioEditorPage.tsx:240-251`. `protectSelection` runs *inside* the `setHistory`
updater, so its `range` / `overlap` throw only reaches the surrounding `catch` while React takes the
eager-state path; with an update already queued on the fiber the updater runs during render and the
throw escapes, tearing down the editor instead of showing `editor.overlapError`. The sibling manual
protect at `:486-490` computes `protectSelection(history.present, …)` eagerly outside `setHistory`,
which is the safe form. No test covers the Protect button's overlap path at all.
*Fix:* compute the next items before calling `setHistory`, as `:488` does.
*Repro:* not deterministic from the UI — that is the hazard; the message mapping at `:246-248` is
otherwise correct and does reuse `editor.overlapError` / `rangeError` / `protectedError`.

**6 · "1 marks dropped by validation".**
`web/src/editor/inspectorMessages.ts` (`editor.editorial.dropped`, all five locales) has no singular
form; the single-drop case is the common one, and `web/e2e/editor.e2e.ts:480` pins the broken string.
*Fix:* separate singular key, or reword to "dropped by validation: {{count}}".

**7 · Unknown mark kinds are silently dropped, against the comment that says they are not.**
`web/src/editor/editorialApi.ts:7-9` claims "Unknown kinds are kept as text rather than dropped, so a
newer backend never hides work from the human", but `marksOfKind` (`:129`) is only ever called with
the five known kinds, so a mark of any other kind renders in no group and is not listed under
dropped either. *Fix:* render a residual group, or delete the claim.
*Repro:* a run carrying `{kind: "music", …}` → nothing on screen, no count anywhere.

**8 · The chapters notice never clears.**
`web/src/editor/AudioEditorPage.tsx:120` / `:256`. `chaptersNotice` has no reset, so
"N chapter points copied…" stays under the header for the rest of the session, through tab switches
and later edits. *Fix:* clear it on the next draft change, or on a timeout.

**9 · Severity ticks may not be announced.**
`web/src/editor/EditorialBlock.tsx:31`. `aria-label` on a bare `<span>` with no role is not reliably
exposed. `title` is also set, so sighted hover works. *Fix:* `role="img"`.

**10 · Self-reported test counts are wrong.**
`editorial-block.test.tsx` has **15** tests, not 17; `editorial-api.test.ts` has **8**, not 7.
Totals are right (355 overall; transcript +4 → 16; queue +4 → 33).

---

## Areas with no findings, and how they were checked

| Area | Method | Result |
|---|---|---|
| Types | `npx.cmd tsc -b` in `web\` | exit 0 |
| Unit tests | `npx.cmd vitest run` (full) | 29 files, **355 passed**; the four target files alone: 72 passed |
| Confirm honesty | Read `editor.editorial.confirm` / `confirmDirty` in all 5 locales; read the POST body | Body is exactly `{revision, profile, style}` (`editorialApi.ts:110`) — no draft, no audio. Copy says the whole transcript for this part is sent, that nothing is applied, and (when dirty) that the unsaved draft is neither sent nor touched. All true. |
| Protect goes through `change()` | `AudioEditorPage.tsx:243` → `change(current, protectSelection(...))`; e2e asserts items +1 then `saves === 0` | Undoable, reuses the existing conflict messages (but see #5) |
| "Use as chapters" writes nothing | `chaptersJson` (`editorialApi.ts:154`) → clipboard only; no PUT/POST anywhere in the path; `chaptersHint` says the manifest is not written; `editorial-block.test.tsx:176` pins exactly one action button in the chapter group | Correct (but see #2) |
| Seek behaviour | Structure and flag rows call `props.onSelect` → `focusRange` (`AudioEditorPage.tsx:232`): sets the selection, releases the pinned item, moves the window to `start - 1`, seeks without follow | Matches `docs/AUDIO-EDITOR.md:299-300` |
| Dropped marks | `<details class="editorial-dropped">`, closed by default, shows time + kind + reason | Matches spec; test asserts `details.open === false` |
| Empty / loading / error states | `EditorialBlock.tsx:122-125`: run-error alert, `role="status"` loading, `editorial.empty` when the part has never been analysed (404 → `null`, not an error) | All three present; a failed run keeps the previous run on screen (`:196-204`) |
| Existing cut/proposal rules unchanged | `coversUnit` now delegates to `coversSpan` with byte-identical arithmetic (`EditorTranscript.tsx:47-55`); keep classes are **appended** to the existing class string (`:230`), never substituted; the 12 pre-existing transcript tests still pass | No regression |
| Five-locale keys | `type InspectorMessages = { [K in keyof typeof inspectorEn]: string }` (`inspectorMessages.ts:145`) makes tsc the gate; all four non-English blocks carry the 28 new keys; `review.aiSuggest` de-emojified in all five | Complete |
| 390px, no horizontal scroll | Read CSS: `.queue-row` becomes `flex-wrap` under 760px (`inspector.css:313`); `.editorial-head` wraps; `.editorial-text` has `min-width: 0; overflow-wrap: anywhere`; `.editor-range` is the only `nowrap` element (~90px); nothing carries a min-width wider than the viewport | No overflow. Not rendered at 390px — CSS read only. |
| Model output as untrusted data | Every model string (`summary`, `reason`, `title`, `kind`, `dropped.reason`) is a React text child; no `dangerouslySetInnerHTML`, no model-derived `href` / `src` / style value anywhere in the new code | Safe |
| Desk Dense | Rows on `--row-height` with `--border-subtle` separators, `label-caps` 11px headers, tabular-nums mono times, `--semantic-green/amber/blue` only, no cards, no shadows, no icons, no emoji (grepped the emoji ranges over the new and changed files) | Consistent with the stated family |
| E2E asserts behaviour, not markup | `editor.e2e.ts:468-489`: 404 until the first run, dialog text checked for "claude" **and** "transcript", `editorialRuns === 1`, POST body equality, summary text, structure row count, flag text, dropped summary, `.tx-keep-open` count in the transcript, Protect → items +1, `.tx-protect` visible, `saves === 0` | Real behaviour, not snapshots |
| Docs ↔ UI | `docs/AUDIO-EDITOR.md:280-327` read line by line against the component | Matches item for item; `## API` (`:379`) untouched |

Not run, per the review brief: `npm run build`, Playwright, `npx impeccable detect`. Those three
gates are unverified by this review.

---

## Test effectiveness — three spot checks

**a. `web/test/editorial-block.test.tsx:103` — "names the provider and the transcript in the
confirm, and runs nothing when refused". Half effective.** The i18n mock returns keys, so the
assertion pins only `editor.editorial.confirm[provider=claude]`. Deleting "The whole transcript for
this part is sent to it." from `inspectorEn` leaves the test green — the test name overclaims. The
other half is real: `runEditorial` is asserted not to have been called after a refusal, and the
provider-fallback sibling at `:112` kills a mutation of the `||` default. The transcript claim *is*
covered, but by `editor.e2e.ts:471` (`expect(dialog.message()).toContain("transcript")`), not here.

**b. `web/test/review-queue.test.tsx:408` — "badges a candidate from the editorial pass and draws
its severity as ticks". Effective for logic, blind to layout.** It kills mutations to the label key,
`data-kind`, the filled-tick count and the title's interpolated level, and the companion at `:434`
kills a badge that leaks onto non-editorial rows. It cannot see finding #1: jsdom computes no grid,
so the row can be structurally broken with the suite fully green. That is exactly the gap that let
the highest-severity defect through.

**c. `web/test/editorial-api.test.ts:53` — "reads keeps, flags and chapters from the per-kind lists
when marks holds none". Effective.** `toEqual` pins the injected `kind: "keep"` and the whole object,
and the `both` case pins the `direct.length > 0` guard: removing the guard so the fallback always
concatenates yields two marks and fails. A mutation dropping the `.sort` would survive here, but
`editorial-api.test.ts:77` covers ordering for `sectionsOf` separately.

---

## Must fix before commit

1. Finding **1** — queue row grid (high).
2. Finding **2** — clipboard fallback for "Use as chapters" (medium).
3. Finding **4** — make the Analyze confirm fail closed (medium, one line).

Strongly recommended in the same pass: **3** (surface the candidates or invalidate autopilot) and
**5** (compute `protectSelection` outside the `setHistory` updater).
