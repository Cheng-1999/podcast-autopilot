# Autopilot and professional workspace: implementation contract

Status: contract for concurrent implementation. Date: 2026-09-10. Owner: lead session.
Read this before touching any file named below. Names, shapes and file boundaries
here are binding; deviations must be reported, not improvised.

## Goal

"Auto edit for the most part, human curates the rest": one policy engine turns the
existing proposals (pause cuts, filler/repeat proposals, multi-CLI reviewed AI cuts)
into tiered decisions — `auto` (enabled), `review` (human queue), `rejected` — under
hard safety gates (audit, protected regions, removal budget). The editor becomes one
compact workspace: transport + waveform + transcript-driven editing on the left,
a tabbed inspector (Queue / Edits / AI / Versions / QC / Preview) on the right.

Baseline before this work: backend `pytest` 513 passed; frontend `vitest` 219 passed;
`tsc -b` clean; Playwright `editor.e2e.ts` 5/5. Every deliverable must keep or raise
those numbers.

## Design family

UI stays in the **Desk Dense** family (`C:\Users\a8878\OneDrive\桌面\Style\library\desk-dense\entry.md`):
dark charcoal panels one shade apart, 1px borders at 10% white, 2px radius max,
IBM Plex Sans + IBM Plex Mono tabular numerals, 11px uppercase muted labels, semantic
colors only (green ok, red cut/fail, amber proposal/warning, blue selection). No
cards with shadows, no gradients, no decorative icons, no emojis in UI copy (the
existing "✨ AI suggest cuts" label is grandfathered because the e2e test asserts it).
Tokens live in `web/src/styles/tokens.css`; reuse them, do not invent colors.

---

## Part A — backend policy engine (`src/podcast_autopilot/autopilot.py`)

### Config (profile YAML `autopilot:` block → `config.AutopilotConfig`, attached as `AppConfig.autopilot`)

```yaml
autopilot:
  mode: review                 # off | review | assist | full   (default review)
  filler_min_probability: 0.85 # filler proposal auto-enabled at/above this word probability
  repeat_min_similarity: 0.85  # repeat proposal auto-enabled at/above this similarity
  ai_max_cut_s: 20.0           # AI cut longer than this never auto-enables
  ai_require_unanimous: true   # requires approved consensus AND three distinct approving reviewer votes
```

Validation (raise `config.AISuggestConfigError`-style `AutopilotConfigError(ValueError)`):
mode must be one of the four strings; probabilities/similarities in [0, 1]; `ai_max_cut_s`
positive finite. A missing block means defaults (mode `review`). Document the block in
`profiles/default.example.yaml` (commented) and `profiles/spotify.example.yaml` untouched.

### Modes

| mode | filler/repeat proposals | AI cuts (from archived or fresh suggestions) | writes `autopilot.json` |
|---|---|---|---|
| off | untouched | not added | no (endpoint 400, run stage `skipped`) |
| review | tiered, nothing enabled | added as disabled `cut` items, tiered | yes |
| assist | tier `auto` enabled | added as disabled `cut` items (tier ≤ review) | yes |
| full | tier `auto` enabled | tier `auto` enabled when unanimous + valid + ≤ `ai_max_cut_s` | yes |

### Rules (evaluate in this order per candidate; first rejecting rule wins)

1. `protected`: overlaps an enabled `protect` item → `rejected`.
   **1b.** `protected: filler padding`: a `filler` candidate whose span **plus** the profile's
   `filler_carve_padding_start_s`/`_end_s` (clamped to `[0, duration]`) reaches an enabled `protect`
   item → `rejected`. The padding is what `apply._carve_filler_cuts` actually removes, so the
   unpadded span clearing the region is not enough. A filler that is *already* `enabled: true` in
   this state cannot be demoted (rule 3), and rendering it would raise later, so `AutopilotError`
   is raised instead: the run fails visibly rather than saving a plan that cannot render.
   `repeat` candidates are not padded and are not subject to this rule.
2. `invalid`: enabling this item alone (with current enabled set) fails `audit_plan` → `rejected`
   (rule text carries the first audit error).
   **2b.** `declined by human`: the candidate's key is in the run's `declined` set → `review`, in every
   mode. Never `auto`, whatever the confidence: a pipeline rerun must not undo a refusal. The item
   is not disabled either, so a decline the human later contradicted by enabling the item stands.
3. `human-decided`: item already `enabled: true` in the incoming plan → decision recorded as
   `auto` with rule `already enabled by human or earlier run`; never disabled by autopilot.
4. Confidence:
   - filler: `item.confidence` if present else parse `p=(\d+(?:\.\d+)?)` from `reason`; missing → 0.0.
   - repeat: `item.confidence` if present else parse `repeat:(\d+(?:\.\d+)?)`; missing → 0.0.
     Whole numbers (`p=1`, `repeat:1`) are accepted; the `confidence` field always wins over the reason.
   - AI cut: `1.0` if `consensus == "approved"`, `0.5` if `disputed`/`incomplete`/missing.
   - pause cuts (`kind == "cut"` and reason starts with `pause `) are NOT candidates: they are
     already deterministic enabled cuts from `plan-pauses`. Do not list them in decisions.
5. Threshold: below the kind's threshold → `review` with rule `confidence X < threshold Y`.
   AI: strict mode requires approved consensus plus distinct Claude, Codex and
   Antigravity approvals with nonempty reasons. Relaxed mode still requires an
   approved/incomplete consensus and at least one approval; failed, unconfigured,
   rejecting, duplicate, unknown or malformed reviewer entries force `review`.
   Missing votes cannot be replaced by a cached `approved` label. Provider labels
   remain configuration claims, not independently verified vendor identities.
   duration > `ai_max_cut_s` → `review`.
6. Mode gate: mode `review` → everything that survived is `review` (rule `mode review`).
   AI candidates in `assist` → `review` (rule `mode assist keeps AI cuts for human review`).
7. Removal budget: iterate surviving `auto` candidates by confidence desc then start asc;
   enable greedily; if enabling would make `total_cut / duration >= profile.max_removed_fraction`
   (the audit's rule, strict), demote to `review` with rule `removal budget`.
8. Final: run `audit_plan` on the resulting plan; if it fails, raise `AutopilotError` — never
   return or save an invalid plan.

Add `confidence: float | None = None` to `plan.PlanItem` (strip when None in `save_plan` and
`server/editor._dump_items/_dump_plan`, exactly like `gain_db`). Set it in
`transcribe.filler_plan_items`/`merge_filler_items` (probability) and
`redundancy` repeat item creation (similarity). Cached plans without it still work via parsing.
Both writers share one shaper, `plan.plan_document`, which also omits `render.crossfade_curve`
while it equals the default `"tri"`: a plan written before that field existed must round-trip
byte-identically, or every project on disk silently changes its editor revision, its `apply`
cache key and its export-freshness verdict on the next save.

### AI candidates → plan items

Input suggestions are the archived `ai-suggestions/<fingerprint>.json` `suggestions` list
(shape in `web/src/api/types.ts` `AISuggestedCut`, with optional `consensus`/`reviews`).
Skip `valid: false`. Skip any whose `[start,end]` matches an existing `cut` item within 1 ms.
New items: `id = f"ai-{index:04d}"` numbered after the highest existing `ai-` index,
`kind = "cut"`, `reason = suggestion.reason`, `enabled` per tier, carved into keeps with the
same carving used by `routes._carve_manual_cut`. Decisions for these carry
`consensus` and `reviews` verbatim.

A suggestion that is dropped rather than added -- it overlaps an existing cut or fade, or an
enabled `protect` region -- still gets a decision row, with `item_id: null`, `tier: "rejected"`,
`confidence: 0.5` and the rule `overlaps an existing cut or fade` / `protected`. The plan is not
touched for these (adding the item would carve real proposals out of protected audio); the row
exists so the queue can show the human what the reviewers proposed and why it was refused. Such a
row is identified by its `start`/`end` range, and its decline key is `ai:<start>-<end>` with three
decimals.

### Public API

```python
@dataclass
class AutopilotResult:
    plan: EditPlan            # new plan object (input plan is not mutated)
    record: dict              # the autopilot.json document below
def run_autopilot(plan: EditPlan, audio_path: Path, config: AppConfig,
                  ai_suggestions: list[dict] | None = None, *, created: str | None = None,
                  declined: set[str] | None = None) -> AutopilotResult
class AutopilotError(RuntimeError)
```

Idempotent: running twice on the output with the same inputs yields identical items and
identical decisions (ids/tiers), so the run stage can be cached and rerun safely.

### Record: `out/<episode>/parts/<part>/autopilot.json` (latest only, atomic write)

```json
{
  "schema": "podcast-autopilot.autopilot/v1",
  "created": "2026-09-10T12:00:00+00:00",
  "mode": "assist",
  "source_sha256": "...",
  "policy": {"mode": "assist", "filler_min_probability": 0.85, "repeat_min_similarity": 0.85, "ai_max_cut_s": 20.0, "ai_require_unanimous": true},
  "decisions": [
    {"item_id": "filler-0003", "kind": "filler", "start": 12.31, "end": 12.62, "reason": "filler:嗯 p=0.91",
     "confidence": 0.91, "tier": "auto", "rules": ["confidence 0.91 >= 0.85"], "consensus": null, "reviews": []}
  ],
  "declined": ["filler-0007", "ai:12.310-12.620"],
  "summary": {"auto": 0, "review": 0, "rejected": 0, "seconds_auto": 0.0, "seconds_review": 0.0,
              "removed_fraction": 0.0, "limit_fraction": 0.25}
}
```

`decisions` sorted by tier (auto, review, rejected) then confidence desc then start.

`declined` is the durable set of candidates the human skipped in the queue: plan item ids, or
`ai:<start>-<end>` range keys (three decimals) for decisions with `item_id: null`. Unique and
sorted; at most 20000 entries; a record written before the field existed reads as `[]`. Every
caller (endpoint, CLI, run stage) loads it from the previous record and passes it back into
`run_autopilot`, which carries it into the new record -- a rerun never clears it.

### HTTP (in `server/editor.py`, same router prefix `/api/episodes/{e}/parts/{p}/editor`)

- `POST .../editor/autopilot` body `{"revision": "<sha>", "profile": "default", "run_ai": false}`,
  decorated `@exclusive_edit`. 409 on stale revision. 400 when mode `off` or config invalid.
  When `run_ai` is true and `ai_suggest.command` is configured, run the proposer + reviewers
  exactly as `routes.ai_suggest_cuts` does (factor its body into a reusable helper
  `routes.generate_ai_suggestions(part_dir, profile, config, plan_path, transcript_path, clean_wav)`
  that returns the saved result dict; `ai_suggest_cuts` must keep its behavior and tests).
  When `run_ai` is false, use the archived latest suggestions for the current fingerprint if any.
  Then `run_autopilot`, save the plan through the same archive-then-atomic-replace path as
  `save_editor` (factor a helper `_write_plan(path, previous_revision, plan) -> (data, revision)`),
  write `autopilot.json`, return `{"plan": ..., "revision": ..., "autopilot": <record>}`.
  502 for AI failures (same as ai_suggest_cuts), 422 for audit failure.
- `GET .../editor/autopilot` → latest record or 404. **Not** `@exclusive_edit`: it is a read-only
  record fetch that the Queue tab makes on mount, and taking the episode edit lock would 409 for
  the whole duration of any running job.
- `PATCH .../editor/autopilot/declined` body `{"revision": "<sha>", "declined": ["filler-0007", ...]}`,
  decorated `@exclusive_edit`. 409 on stale revision; 422 on an entry that is neither a plan item id
  nor an `ai:<float>-<float>` range, or on more than 20000 entries. Writes only `autopilot.json`
  (atomically); `plan.json` is never touched, so a skip is safe with an unsaved draft open. Creates a
  minimal zeroed record when none exists yet. Returns the full record.

### CLI and pipeline

- `python -m podcast_autopilot autopilot <episode.yaml> [--profile NAME] [--part STEM] [--ai]`
  runs the engine for one or all parts of the episode, prints one JSON summary per part,
  exit 1 if any part fails. `--ai` requests fresh suggestions when configured.
- `run.py`: new stage `"autopilot"` in `STAGE_ORDER` after `plan-repeats`, before `audit`,
  `STAGE_VERSIONS["autopilot"] = 1`. Skipped (status `skipped`) when mode `off`. Reruns
  whenever `plan-fillers`/`plan-repeats` reran or cache misses; the cache key is
  `sha256(f"{_hash_files(clean_wav, transcript_path)}:{profile_name}:{archive_digest}")`, where
  `archive_digest` is the digest of the AI suggestion archive for the current fingerprint
  (`missing` when there is none, `unreadable` when `plan.json` cannot be parsed). The archive is in
  the key on purpose: the first run after an `ai-suggest` re-run must re-tier rather than report
  `cached`. The profile name is in the key because it selects which archive is read. Changing this
  formula invalidates every existing `stage_cache.json` entry for the stage once, which is safe --
  the engine never disables anything. Uses archived AI suggestions only; never invokes AI CLIs
  inside the pipeline. Loads the previous `autopilot.json`'s `declined` list and passes it in.
  Carries protections forward by construction (rule 1). Existing tests that enumerate `STAGE_ORDER`/`ALL_STAGES` must
  be updated, not weakened.

### Tests (`tests/test_autopilot.py`, plus additions to `tests/test_editor.py`, `tests/test_run.py`, `tests/test_cli.py`)

Cover: each mode; each rule (protected, invalid, human-decided, threshold, budget demotion order,
AI unanimity, ai_max_cut_s, dedupe against existing cut, id numbering); idempotence; audit gate
raising; config validation errors; endpoint 409/400/422/200 and that `plan.json` bytes are
unchanged on every failure path; GET 404/200; run stage cached/ran/skipped; CLI exit codes.
Use synthetic WAV + plans like `tests/test_editor.py`'s fixture; never invoke real AI CLIs.

---

## Part B — frontend

### B2: standalone inspector components (new files only)

Files owned by B2 (created as compile-safe stubs by the lead; B2 replaces their bodies):

- `web/src/editor/autopilotApi.ts` — `fetchAutopilot`, `runAutopilot`, types (`AutopilotDecision`, `AutopilotRecord`, `AutopilotRunResult`).
- `web/src/editor/qcApi.ts` — `fetchQc(episode, part, variant)` → `QcReport` (shape = `qc.AudioQCReport.to_dict()` + `analyzed_audio` + optional `render_receipt`, see `docs/AUDIO-QC.md`).
- `web/src/editor/ReviewQueue.tsx` — props in the stub. Renders: a header row with `Run autopilot`
  button (+ `Run with fresh AI review` checkbox when AI configured — pass `aiReady` prop), mode/summary
  line, then decision rows grouped `auto` / `review` / `rejected`. A row = time range (mono), kind
  badge, reason, confidence as a 60px flat bar + number, consensus badge (approved/disputed/incomplete),
  `A`/`B` audition buttons, `Accept` (enable, via `onToggle`) or `Skip` (local hidden set, persisted in
  `sessionStorage` under `autopilot.queue.skipped:<episode>:<part>`), and reviewer votes in a
  `<details>`. `Accept all auto` button enables every `auto`-tier item still disabled in one
  history step (`onAcceptMany(ids)`). Rows whose item is already enabled show `Accepted` state.
  Items in the plan with `enabled: false` and kind filler/repeat/cut-not-pause but with no decision
  record are listed under `review` with confidence parsed from reason (same rule as backend).
- `web/src/editor/QCPanel.tsx` — props in the stub. `Check source` / `Check export` buttons
  (export disabled when `editedAvailable` false); a two-column metric table (metric, value, target,
  status dot); silence spans list clickable via `onSelect`; warnings list; export freshness line
  (`current` green / `stale` amber with mismatch names / `unverified` muted). Never auto-fetches.
- `web/src/editor/inspectorMessages.ts` — `inspectorEn/ZhTW/ZhCN/Ja/Ko` catalogs with `editor.queue.*`
  and `editor.qc.*` keys; B2 also wires the five spreads into `web/src/i18n/messages/*.ts`
  (one-line import + spread each, next to the existing `editor*` spread). No other shared file.
- Tests: `web/test/review-queue.test.tsx`, `web/test/qc-panel.test.tsx` in the style of
  `web/test/ai-review-history.test.tsx` (jsdom, mocked `../src/i18n`, mocked api modules).

### B1: workspace layout and transcript-driven editing

Files owned by B1: `web/src/editor/AudioEditorPage.tsx`, `web/src/editor/editor.css`,
`web/src/editor/Timeline.tsx`, new `web/src/editor/Overview.tsx` (minimap),
new `web/src/editor/EditorTranscript.tsx`, `web/src/editor/messages.ts`,
`web/src/editor/draft.ts` (additive helpers only), `web/e2e/editor.e2e.ts`,
`web/test/editor-draft.test.ts` (additive), new `web/test/editor-transcript.test.tsx`.
B1 must not edit any B2-owned file; it mounts `ReviewQueue` and `QCPanel` through the stub props.

Layout (desktop ≥ 1100px; stacks to one column below 760px, no horizontal scroll at 390px):

```
header   : ← Back · Audio Editor · <title> · [part select] · Undo Redo · status · Save · Save & apply · Reload
transport: ▶/❚❚ · 00:00.0 / 66:12.4 (mono) · Listen selection · Time window · ◀ ▶ · Zoom to selection · Source monitor (stereo only)
overview : 44px minimap of whole recording (existing 2000-bucket peaks), red cut ticks, amber protect ticks, viewport box; click/drag moves the window
timeline : existing detail canvas (unchanged behaviour, tests and labels)
selection: Start · End · Cut selection · Protect selection from cuts · Audition Cut [A] · Audition Original [B] · pre/post-roll · Crossfade curve
inspector row (only when an item is matched): kind/reason · Clip gain · Fade in · Fade out · A · B
main grid: left = EditorTranscript ; right = tabs [Queue | Edits | AI | Versions | QC | Preview]
```

Tabs are `role="tablist"`/`role="tab"` buttons with `aria-selected`; the active tab persists in
`sessionStorage` (`autopilot.editor.tab`). Default tab: `Queue`. The `AI` tab holds the existing
`AISuggestions` and `AIReviewHistory` (unchanged components). `Versions` holds `SavedVersions`.
`Preview` holds the render/download block. `Edits` holds the existing `.editor-items` list.
All text in the existing `messages.ts` catalogs stays; add new keys to all five locales.

`EditorTranscript` (replaces `TranscriptPane` inside the editor only; `TranscriptPane` stays for
other pages): segments with word spans when `words` present, otherwise segment-level.
Click a word → seek; drag or shift-click across words → `onSelect({start: firstWord.start, end: lastWord.end})`.
Words inside enabled `cut`/`filler`/`repeat` render red strikethrough (`.tx-cut`); words inside
disabled proposals render amber dotted underline (`.tx-proposal`); words inside enabled
`protect` render amber background (`.tx-protect`). Clicking a marked span selects that item
(`onSelectItem(id)`), which drives the inspector row. Active word (currentTime) is highlighted
and kept scrolled into view unless the user scrolled within the last 3 s. Search box retained.
Keyboard: `Delete` still cuts the selection; `[`/`]` set selection start/end to the playhead;
`Shift+A`/`Shift+B` audition (avoid clobbering `A`/`B` typing in inputs — inputs are already
excluded by the existing handler).

Playwright `editor.e2e.ts` must keep every existing assertion (it may add tab clicks before
assertions that now live inside a tab) and add: tab switching, transcript word-drag producing a
selection, Queue `Accept` enabling an item without a save, QC panel rendering a mocked report.
Run `npx impeccable detect` in `web/` and leave it clean.

### Shared props contract (stubs written by the lead, do not change signatures without reporting)

```ts
// ReviewQueue
{ id: string; part: string; profile: string; revision: string; items: PlanItem[];
  disabled: boolean; dirty: boolean; aiReady: boolean;
  onRun: (result: AutopilotRunResult) => void;          // parent replaces snapshot + history
  onSelect: (range: { start: number; end: number }, itemId?: string) => void;
  onToggle: (itemId: string) => void;                    // undoable enable/disable
  onAcceptMany: (itemIds: string[]) => void;              // one history step
  onAudition: (mode: "cut" | "original", itemId: string) => void }
// QCPanel
{ id: string; part: string; disabled: boolean; editedAvailable: boolean;
  onSelect: (range: { start: number; end: number }) => void }
```

---

## Part R — reference research (`ops/reports/2026-09-10-pro-editor-references.md`)

Survey, with URLs and access dates: Descript (text-based editing, filler removal, studio sound),
Hindenburg (auto-level, clipboard, voice profiler), Adobe Podcast Enhance, Auphonic (loudness,
leveler, noise, multitrack), Reaper/Ardour ripple editing, `auto-editor` (WyattBlue) and other OSS
silence/filler cutters, Riverside/Podcastle magic edit. For each: which automatic edits they make,
what they leave to the human, how confidence/undo/audition are surfaced, loudness targets they
publish. End with a gap table against this repo's features and 10 prioritized recommendations.
First-hand sources only; mark anything unverified.

---

## Reporting contract for every agent

≤ 25 lines: checklist with evidence per acceptance item; changed files as `path:line`; test counts
before/after (`pytest -q` tail, `vitest run` tail, `tsc -b`); unresolved issues. Long output goes to
`ops/reports/<date>-<task>.md` and the report links it. Failure is also a report.
Windows: quote every path; the repo interpreter is `.\.venv\Scripts\python.exe`; frontend commands
run from `web\` with `npm.cmd`/`npx.cmd`. Do not run `git commit`; the lead commits.
