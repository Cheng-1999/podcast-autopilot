# Splice engine and editorial pass: implementation contract

Status: contract for concurrent implementation. Date: 2026-09-11. Owner: lead session.
Builds on `docs/AUTOPILOT-SPEC.md`; read that first. HEAD at writing: daf8b36.
Baseline: pytest 674, vitest 283, Playwright 7/7, tsc/build/impeccable clean. Keep or raise.

Two parts, built in sequence. Part B first (every existing proposal benefits), then Part A.

---

## Part B — Splice engine: approved cuts must sound right

### Problem

`apply.py` removes exactly the approved span and joins with one fixed crossfade
(`render.crossfade_ms`, default 20 ms; 15 ms for carved fillers). Whisper word times
lead the audible onset by 0.2–0.4 s, humans drag boundaries roughly, and a butt-join of
two phrases with no pause sounds rushed. Professional editors snap to silence and zero
crossings, keep exactly one breath at the join, leave a natural gap, and pick the
crossfade per join.

### Design

New module `src/podcast_autopilot/splice.py`. Pure analysis over decoded PCM plus the
transcript; deterministic; never edits the plan. `apply_plan` calls it at render time;
the receipt records what it did; the editor can preview the same decisions per join.
Human intent (the plan) stays the source of truth; refinement is a render-time policy
with per-item overrides.

```python
@dataclass
class Join:
    cut_id: str | None          # plan item id, or None for the join after a carved filler/repeat
    kind: str                   # "cut" | "filler" | "repeat"
    requested: tuple[float, float]   # span the human approved (after filler padding)
    refined: tuple[float, float]     # span actually removed after snapping/breath/gap
    gap_ms: float               # room tone left/inserted between the two sides at the join
    gap_source: str             # "natural" (existing silence kept) | "room_tone" (inserted) | "none"
    crossfade_ms: float
    curve: str
    breath: str                 # "kept_left" | "kept_right" | "none_found" | "ignored"
    rules: list[str]            # human-readable reasons, e.g. "start snapped -32 ms to zero crossing"
    score: float | None         # measured on the rendered output, 0..1, None before render
    flags: list[str]            # "level_jump", "click", "gap_too_short", "speech_at_boundary"

def analyze_joins(plan: EditPlan, audio_path: Path, transcript: dict | None, config: AppConfig) -> list[Join]
def refine_segments(segments: list[_RenderSegment], joins: list[Join]) -> list[_RenderSegment]  # what apply renders
def measure_joins(rendered_wav: Path, joins: list[Join], config: AppConfig) -> list[Join]     # fills score/flags
def room_tone_window(audio_path: Path, config: AppConfig) -> tuple[float, float]              # lowest-RMS 300 ms window
```

Use `ffmpeg.decode_pcm_s16le_mono(path, config, start=, duration=)` for PCM windows and
numpy for RMS/zero crossings; do not add a new WAV reader. Analyse only ±2 s around each
join, never the whole file, so a 60-minute part with 200 cuts stays under a few seconds.

### Config (profile `splice:` block → `config.SpliceConfig`, `AppConfig.splice`)

```yaml
splice:
  enabled: true
  snap_window_ms: 60        # how far a boundary may move to find silence/zero crossing
  zero_cross_ms: 5          # search radius for a zero crossing at the final boundary
  silence_db: "-20LU"       # RMS below this (10 ms frames) counts as silence; see below
  breath: keep_one          # keep_one | keep_left | keep_right | ignore
  breath_max_ms: 500        # a low-level burst longer than this is speech, not breath
  gap_target_ms: 200        # natural pause to leave at a sentence-level join
  gap_min_ms: 60
  gap_max_ms: 400
  gap_filler_ms: 90         # target when the removed span is a filler word inside a phrase
  crossfade_silence_ms: 5   # both sides silent at the join
  crossfade_speech_ms: 25   # at least one side has speech energy at the join
  level_jump_db: 6          # QC: RMS 50 ms before vs after the join; larger flags level_jump
  room_tone: auto           # auto | off ; off = never insert tone, only keep natural silence
```

`silence_db` is the one threshold that is not a fixed number. `"<n>LU"` is relative to the
file's integrated loudness -- `"-20LU"` is -36.5 dBFS on a cleaned -16.5 LUFS part and
-55 dBFS on a raw -35 LUFS one -- and a plain number or `"-45dB"` stays absolute dBFS. Same
grammar as `pauses.noise`. It matters: after `clean`, denoised room tone sits above -45 dBFS,
so the old fixed default read it as a long sub-speech run, called it content, and reported
"no silence within the window" at most joins on exactly the audio this engine exists for.
The default is calibrated, not guessed: on a real 66-minute cleaned part (-16.5 LUFS) it
takes join sides with no usable silence from 10/28 to 4/28 and tighten marks dropped for
"no silence" from 60/67 to 36/67, while total boundary extension stays at 2.3 s over 14
joins. A looser -15LU doubles that extension and starts hitting the word guard; -30LU
(-46.5 dBFS) is *stricter* than the old fixed -45 and fixes nothing. The offset is
resolved once per `analyze_joins` call, against `probe_audio(...)["input_i"]` measured at
most once per file; a file whose loudness cannot be measured falls back to -45 dBFS absolute
and every join records that in `rules`. The breath band follows the resolved value, so it is
always `silence_db .. silence_db + 18 dB`.

Validation: positive finite numbers, `silence_db` an absolute dBFS value at or below 0 or an
`LU` offset at or below 0, `gap_min_ms <= gap_target_ms <= gap_max_ms`, breath in
the enum. Missing block = defaults with `enabled: true`. Per-item override on `PlanItem`:
optional `splice: {snap: bool, gap_ms: float, crossfade_ms: float, breath: str}` (strip when
None in `plan_document`; audit validates ranges). `render.crossfade_ms` remains the fallback
when `splice.enabled` is false.

### Rules (per approved span [s, e]; kept audio is L = ..s and R = e..)

1. **Word guard**: with a transcript, s may only move earlier within the silence between the
   previous kept word's end and s; e may only move later within the silence before the next
   kept word's start. Never move a boundary into a kept word. Without a transcript, use the
   silence detector alone with the same window limit.
2. **Snap to silence**: within `snap_window_ms`, move s to the start of the silent run that
   precedes the removed speech (so the removed span starts where speech stopped) and e to the
   end of the silent run that follows it; then snap each to the nearest zero crossing within
   `zero_cross_ms`. Record each move in `rules` with the signed delta.
3. **Breath**: a burst between `silence_db` and `silence_db + 18 dB` lasting 80–`breath_max_ms`
   ms immediately before speech on R, or immediately after speech on L, is a breath.
   `keep_one`: if both L trails a breath and R leads with one, extend the cut to remove the L
   trailing breath (keep R's, it belongs to the next phrase). `keep_left`/`keep_right` force
   the side; `ignore` does nothing. Never remove a breath that sits inside a protected region.
4. **Gap**: measure natural silence remaining at the join (L trailing + R leading after
   snapping). Target = `gap_filler_ms` for `kind == filler` inside a phrase, else
   `gap_target_ms`; clamp to [`gap_min_ms`, `gap_max_ms`]. If natural silence exceeds the
   target, trim the excess from the side that had more (extend the cut); if it is short and
   `room_tone: auto`, insert room tone from `room_tone_window` to reach the target
   (`gap_source: room_tone`); if `off`, leave it and flag `gap_too_short`.
5. **Crossfade**: `crossfade_silence_ms` when both sides are silent at the final boundary,
   else `crossfade_speech_ms`; curve `tri` for silence joins, `qsin` (equal power) for speech
   joins; a per-item `crossfade_ms` override wins; never longer than half the shorter segment.
6. **Protected regions and the removal budget**: refinement may extend a cut only into
   silence/breath, never into a protected region and never so that the audit's removal limit
   would be crossed; if either would happen, keep the requested boundary and add a rule.
7. **Determinism**: same inputs → identical joins; record `splice` config hash in the receipt.
8. **Measurement** (after render): for each join compute RMS 50 ms before/after in the output,
   peak of the first-difference at the join sample (click), speech energy inside the final
   10 ms on either side (`speech_at_boundary`); `score = 1 - penalties`, clamp to [0, 1].
   Joins with `score < 0.6` or any flag are listed as "listen" in the receipt and the API.

### Render integration (`apply.py`)

- After `_carve_filler_cuts`, when `config.splice.enabled`, compute joins and
  `refine_segments`; the filtergraph gains optional room-tone segments
  (`[0:a]atrim=start=t0:end=t0+gap,asetpts=PTS-STARTPTS[gapN]`) concatenated with the join's
  crossfade on both sides. Segments shorter than 2·crossfade fall back to a 1 ms crossfade.
- `apply_plan` returns the output path as before; add `apply_plan_with_joins(...) -> (Path, list[Join])`
  and make `apply_plan` a thin wrapper, so run.py/cli.py/editor.py can record joins.
- `receipts.write_receipt` gains `joins: list[dict]` and `splice: {config_hash, enabled}`;
  `measure_joins` runs on the rendered file inside the apply stage and the receipt stores
  scores/flags. Receipt schema id stays; new keys are additive.
- `POST .../editor/splice-preview` (`mode: cut`) must render the join through the same
  refinement (call `analyze_joins` for that one item and use its refined span, gap and
  crossfade), so A/B audition equals export. Response headers add `X-Splice-Gap-Ms`,
  `X-Splice-Crossfade-Ms`, `X-Splice-Refined-Start/End`.
- New `POST .../editor/joins` body `{revision, items, render?}` → `{joins: [Join…]}` without
  rendering (scores null). Same audit gate as preview. `GET .../parts/{part}/joins` returns the
  joins recorded in the last receipt (with scores) or 404.

### CLI and pipeline

- `apply` stage records joins in the receipt; `RUN_REPORT.md` adds a "Joins" line per part:
  count, mean score, number flagged.
- `python -m podcast_autopilot joins <episode.yaml> [--part]` prints the last receipt's joins
  table (cut id, requested → refined, gap, crossfade, score, flags).

### Frontend (Part B)

- Inspector row for a selected cut: after the gain/fade fields, a compact read-only strip
  "Join: −32 ms / +18 ms · gap 200 ms (room tone) · xfade 25 ms qsin" from `POST .../editor/joins`
  for the current draft (debounced 500 ms, only for the selected item), plus editable
  overrides gap (ms) and crossfade (ms) and a `Snap` checkbox that write `item.splice`.
- QC tab: a "Joins" section listing the last receipt's joins with score bar, flags, and a
  click that selects the cut and auditions it (A); "listen" joins first. Source: `GET .../joins`.
- Queue rows: if the last receipt has a score for the row's cut id, show it as a small
  mono number after the confidence bar (muted); flags render an amber dot with a title.
- Labels in all five locales; no new e2e dependency on real ffmpeg (mock `/joins`).

### Tests (Part B)

`tests/test_splice.py` with synthetic PCM built in-test (tone bursts = speech, low noise =
room, short low bursts = breaths): word guard never enters a word; snap lands on a zero
crossing within the window; breath keep_one removes exactly one; gap trims excess and inserts
room tone when short; crossfade choice by silence/speech; protected region blocks extension;
budget blocks extension; determinism; `measure_joins` flags a −20 dB step and a click;
real ffmpeg render of a two-cut plan produces the predicted output duration within 2 ms and
the receipt carries joins with scores. Endpoint tests for `/joins` (422 on audit failure,
revision 409), splice-preview headers, CLI `joins`. Frontend: unit tests for the strip and
QC Joins section with mocked API; Playwright extends the queue scenario with a mocked
`/joins` response.

---

## Part A — Editorial pass: AI reads the episode and marks what to keep, cut, tighten

### Problem

`ai_suggest.build_prompt` only asks for retakes/tangents/self-corrections and returns bare
spans. An editor's first pass also names the structure, the moments worth protecting, the
pauses to tighten, chapter points and claims to verify — and explains why before anyone clicks.

### Contract (`src/podcast_autopilot/ai_editorial.py`)

Prompt input (stdin, same bounded executor and adapters as reviews):
`{"episode": {"title", "part", "duration_s", "language"}, "style": "natural"|"tight"|"minimal",
 "transcript": [{"id", "start", "end", "text"}], "constraints": {"max_removed_fraction", "protected": [[s,e]…]}}`.
Style: `minimal` = only clear mistakes and retakes; `natural` (default) = also tangents,
long pauses, redundant restatements; `tight` = aggressive trimming for a shorter show.

Required reply (JSON object, no prose):
```json
{"summary": "2-4 sentences on what the episode is and how it flows",
 "structure": [{"start": 0.0, "end": 312.5, "title": "Intro and guest"}],
 "marks": [
   {"kind": "cut",     "start": 1302.15, "end": 1308.01, "reason": "abandoned sentence, restarted at 1308", "severity": 2, "quote": "…"},
   {"kind": "tighten", "start": 2210.0,  "end": 2214.8,  "reason": "4.8 s pause after the question", "severity": 1, "target_ms": 600},
   {"kind": "keep",    "start": 1800.2,  "end": 1846.0,  "reason": "the strongest story; do not trim", "severity": 3},
   {"kind": "chapter", "start": 312.5,   "end": 312.5,   "reason": "topic changes to careers", "title": "Careers in S&T"},
   {"kind": "flag",    "start": 2400.0,  "end": 2406.0,  "reason": "claims 40% figure; verify", "severity": 1}
 ]}
```
Validation (fail closed, drop the mark and record why): finite times inside the duration,
`end >= start`, kinds in the set, severity 1–3, `target_ms` positive for tighten, ≤ 200
marks, each string ≤ 500 chars. Snap every mark boundary to the nearest transcript word
edge within 0.5 s (start to a word start, end to a word end); a mark that cannot snap keeps
its times and gets rule `unsnapped`.

Conversion to plan proposals (never applied automatically; same trust boundary as today):
- `cut` → AI candidate exactly like `ai_suggest` (audit-validated, then the three-reviewer
  pass, then `autopilot` tiers it).
- `tighten` → the silent runs inside the span (silence detector at `splice.silence_db`,
  resolved through the same `splice.silence_threshold` the splice engine uses, so the two
  never disagree about what silence is) longer than `target_ms` become `cut` candidates that
  remove only the excess beyond `target_ms`, reason `tighten: 4.8s -> 0.6s`; no silence found
  → mark dropped with a reason naming the threshold that looked, e.g. `no silence below
  -36.5 dBFS longer than 500 ms inside the span`.
- `keep` → a disabled `protect` proposal (the Queue offers "Protect" to enable it); autopilot
  ignores protect proposals (they are human-only).
- `chapter` → stored in `editorial.json` `chapters` and offered by the deliverables page as
  "Use editorial chapters" (writes the episode manifest chapters through the existing
  episode update path; nothing automatic).
- `flag` and `structure` and `summary` → stored, displayed, never turned into edits.

Storage: immutable, content-addressed, like `suggestion_runs`:
`out/<ep>/parts/<part>/editorial/runs/<input-fingerprint>/<sha>.json` plus a `latest`
pointer; provenance fields identical to the ai-run record (provider label, mode, model
unverified, started/completed, plan revision, transcript fingerprint). The derived cut
candidates are also published through the existing `save_result` archive so the Queue,
autopilot and review history see them with `origin: "editorial"` and the mark's `severity`.

Proposer selection: `ai_suggest.proposer: builtin claude|codex|antigravity` or the existing
`command` list (`command` wins when both are set). Builtin uses `ai_adapters.run_adapter`
with the editorial prompt. `ai-check <provider> --editorial` sends a synthetic transcript
through the editorial contract (no podcast data).

### HTTP, CLI, pipeline (Part A)

- `POST .../editor/editorial` body `{revision, profile, style}` under the edit lock:
  runs the pass, validates, converts, reviews cut candidates with the configured reviewers,
  saves the run, returns `{run_id, summary, structure, marks, candidates, dropped: [{mark, reason}]}`.
  502 on provider failure, 409 on fingerprint/revision change, 400 when no proposer configured.
- `GET .../editor/editorial` → latest run or 404; `GET .../editor/editorial/runs[?offset]` and
  `/runs/{id}` mirror the ai-suggest history API.
- CLI `editorial <episode.yaml> [--part] [--style] [--profile]`.
- Autopilot: `run_autopilot` accepts candidates from the editorial archive exactly as from
  ai-suggest (they are the same shape); `full` mode rules unchanged. No new pipeline stage;
  the editorial pass is on-demand (it costs inference).

### Frontend (Part A)

- Queue tab gains an "Editorial" header block above the tiers: style select
  (minimal/natural/tight), `Analyze episode` button (confirm dialog names the provider and
  says it sends the transcript), then the summary, a structure list (click → seek), keep
  marks with `Protect` buttons, flags with `Seek`, chapter marks with `Use as chapters` (one
  action, confirms), and dropped marks in a `<details>`. Cut/tighten candidates flow into the
  existing tiers with a kind badge `CUT`/`TIGHTEN` and the mark's severity as three small
  ticks; reviewer votes as today.
- Transcript pane: `keep` marks render as a faint green left border on the words;
  `structure` boundaries as a thin rule with the title.
- AI tab keeps the raw ai-suggest button for the old prompt (label it "Quick cut suggestions").

### Tests (Part A)

Fake providers (Python fixtures printing JSON) for valid, malformed, oversize and
out-of-range replies; word-edge snapping; tighten conversion on synthetic silence; keep →
disabled protect proposal; chapters persisted and offered, never auto-written; immutable run
history and hash verification; 502/409/400 paths leave plan.json bytes unchanged; autopilot
consumes editorial candidates identically; `ai-check --editorial` synthetic round trip
against a fake CLI. Frontend unit tests for the Editorial block and the transcript marks;
Playwright: analyze → summary shown → Protect a keep mark → no save; chapters action confirms.

---

## Sequencing and reporting

1. Part B backend ∥ Part B frontend (frontend mocks the API from this spec) → adversarial
   review (fresh context) → fix → full verification → lead checks on EP5 → commit.
2. Part A backend ∥ Part A frontend → review → fix → verification → EP5 check → commit.

Reporting contract as in `docs/AUTOPILOT-SPEC.md`: ≤ 25 lines, evidence per acceptance item,
`path:line`, test counts before/after, unresolved issues; long output in `ops/reports/`.
Quote every Windows path; interpreter `.\.venv\Scripts\python.exe`; frontend from `web\` with
`npm.cmd`/`npx.cmd`; never `git commit`. File ownership per part: backend agents own
`src/**`, `tests/**` (Python), `docs/API.md`, `docs/AUDIO-QC.md`, `profiles/*.example.yaml`;
frontend agents own `web/**` and the matching `docs/AUDIO-EDITOR.md` sections. Neither edits
the other's files; API shapes come from this document.
