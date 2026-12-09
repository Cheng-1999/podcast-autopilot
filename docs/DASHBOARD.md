# Dashboard Documentation: Localization & Onboarding Guide

For precise waveform selection, undo/redo and rendered listening, see the
[Audio Editor guide](AUDIO-EDITOR.md). Open **Audio Editor** from an episode's detail page.

This document provides a comprehensive guide to the **podcast-autopilot** web dashboard, covering supported locales, locale resolution precedence, the interactive onboarding guide tour, translation contribution rules, and the complete user workflow.

---

## 1. Overview & Architecture

The podcast-autopilot dashboard provides a modern web interface for automated podcast editing, replacing the previous Streamlit prototype as the recommended day-to-day interface.

- **Backend**: FastAPI (`src/podcast_autopilot/server/`) serving all API routes under `/api/*`.
- **Frontend**: Vite 6 + React 19 + TypeScript single-page application (`web/`) styled with the `desk-dense` design token family and IBM Plex Sans/Mono and Noto Sans TC typography.
- **Serving**: `dashboard.ps1` compiles the frontend (if needed) and serves both the backend API and the compiled static assets (`web/dist/`) together via `uvicorn` on a single port (default `8765`, LAN-accessible, no authentication).

---

## 2. Localization (i18n)

The dashboard frontend includes a fully typed internationalization subsystem located under [`web/src/i18n/`](../web/src/i18n/).

### Supported Locales

The dashboard currently supports five locales:

| Locale Code | Language Name | Display Label | Catalog File | Status |
| :--- | :--- | :--- | :--- | :--- |
| `zh-TW` | Traditional Chinese (正體中文) | 繁體中文 | [`web/src/i18n/messages/zh-TW.ts`](../web/src/i18n/messages/zh-TW.ts) | Default / Complete |
| `zh-CN` | Simplified Chinese (简体中文) | 简体中文 | [`web/src/i18n/messages/zh-CN.ts`](../web/src/i18n/messages/zh-CN.ts) | Complete |
| `en` | English | English | [`web/src/i18n/messages/en.ts`](../web/src/i18n/messages/en.ts) | Base Catalog / Source of Truth |
| `ja` | Japanese (日本語) | 日本語 | [`web/src/i18n/messages/ja.ts`](../web/src/i18n/messages/ja.ts) | Complete |
| `ko` | Korean (한국어) | 한국어 | [`web/src/i18n/messages/ko.ts`](../web/src/i18n/messages/ko.ts) | Complete |

### Locale Resolution Precedence

When a user visits the dashboard, the active locale is resolved following this exact hierarchy (see [`web/src/i18n/storage.ts`](../web/src/i18n/storage.ts)):

```
1. Explicit User Preference (localStorage["autopilot.locale"])
                       ↓ (if not set)
2. Browser Language Preference (navigator.languages)
                       ↓ (if no match)
3. Default Application Locale ("zh-TW")
```

1. **Explicit User Selection (`localStorage`)**:
   - If the user has explicitly chosen a language via the status bar dropdown (`#language-select`), the selection is stored in `window.localStorage` under key `autopilot.locale`.
   - On subsequent visits or page reloads, this stored value takes top priority.
2. **Browser Language Matching (`navigator.languages`)**:
   - If no valid stored locale exists, the system inspects `navigator.languages` (or `navigator.language`):
     - Tags starting with `zh` containing `hans` or ending with `-cn` / `-sg` map to `zh-CN`.
     - All other Chinese tags (`zh-TW`, `zh-HK`, `zh-MO`, or bare `zh`) map to `zh-TW`.
     - Tags starting with `en` map to `en`.
     - Tags starting with `ja` map to `ja`.
     - Tags starting with `ko` map to `ko`.
3. **Default Fallback**:
   - If none of the user's preferred browser languages match a supported locale, `zh-TW` is used.
4. **Key-Level Fallback (Forward Compatibility)**:
   - If an individual message key is missing in a specific language catalog, [`resolveMessage()`](../web/src/i18n/messages/index.ts) falls back to the English (`en`) catalog string.

### Document Language & Formatting

- Setting or switching a locale automatically updates `<html lang="...">` on the root document element.
- All numbers, percentages, durations, and counts use the locale-aware formatting utilities in [`web/src/lib/format.ts`](../web/src/lib/format.ts):
  - `formatDecimal(value, locale, digits)`: Decimal formatting via `Intl.NumberFormat`.
  - `formatCount(value, locale)`: Integer counts with grouping separators.
  - `formatMinutesSeconds(seconds, locale)`: Formats timestamps as `MM:SS` or `H:MM:SS`.

---

## 3. Interactive Onboarding Guide (Tour)

The dashboard features a route-aware interactive onboarding guide implemented in [`web/src/tour/`](../web/src/tour/).

### Behavior & Auto-Start

- **First-Time Visitors**: The tour automatically starts on initial page load when no status is recorded in `localStorage` (`autopilot.tour.status === null`).
- **Completion & Dismissal**:
  - Advancing through all steps marks the tour as `completed`.
  - Skipping or escaping the tour marks the tour as `dismissed`.
  - In both cases, the status is persisted to `localStorage` under `autopilot.tour.status` so it will not auto-start again on subsequent visits.

### How to Replay the Tour

Users can restart the onboarding guide at any time:
- **Status Bar Replay Button**: Click the `?` button located on the right side of the top status bar ([`StatusBar.tsx`](../web/src/components/StatusBar.tsx)). It triggers `tour.replay()` and launches the guide from step 1 on the current view.
- **Resetting First-Time Auto-Start**: To restore the first-time visitor experience, clear the persisted storage key in browser developer tools:
  ```javascript
  localStorage.removeItem("autopilot.tour.status");
  ```
  Then reload the page.

### Navigation & Accessibility

- **Spotlight & Positioning**: [`TourOverlay.tsx`](../web/src/tour/TourOverlay.tsx) computes target bounding boxes dynamically (`data-tour="<anchor>"`) and places the dialog with collision-avoiding viewport clamping.
- **Cross-Route Navigation**: When a tour step targets another route, [`TourContext`](../web/src/tour/context.tsx) automatically navigates the router to the target path.
- **Keyboard Navigation**:
  - `Escape`: Instantly skips and dismisses the tour.
  - `Tab` / `Shift+Tab`: Focus-trapped within the tour dialog buttons (Skip, Back, Next/Finish) with cyclic wrapping.
- **Context-Aware Scoping**: If launched from the episodes list without an episode ID selected, the tour automatically filters out episode-specific steps and guides through global features and episode creation. When launched inside an episode (`/episodes/:id`), all 16 steps are accessible.

---

## 4. Complete User Workflow (16 Guide Steps)

The guide covers the complete end-to-end podcast post-production workflow across 16 declarative steps:

| Step # | Step ID | Anchor Target | Route Scope | Description |
| :---: | :--- | :--- | :--- | :--- |
| **1** | `status-bar` | `status-bar` | Global (`any`) | **Global Status & Health**: Displays active pipeline jobs, FFmpeg/ffprobe readiness, cached Whisper models, disk space, LAN IP, language selector, and tour replay button. |
| **2** | `episodes-list` | `episodes-list` | `/episodes` | **Episodes Catalog**: Table showing all discovered podcast episodes, IDs, status tags, duration, part counts, and navigation shortcuts. |
| **3** | `episodes-new` | `episodes-new` | `/episodes` | **New Episode Action**: Primary button to open the episode registration wizard. |
| **4** | `wizard-steps` | `wizard-steps` | `/episodes/new` | **Wizard Stages**: 3-step structured creation workflow covering metadata, audio tracks, and background music / assets. |
| **5** | `wizard-upload` | `wizard-upload` | `/episodes/new` | **Audio Sources Intake**: Register existing audio files on local disk (zero-copy) or upload recordings through the browser. |
| **6** | `run-controls` | `run-controls` | `/episodes/:id` | **Pipeline Execution Controls**: Select profile, choose Whisper transcription model (`small`, `medium`, or `large-v3`), specify stages to skip, and trigger pipeline execution. |
| **7** | `stage-grid` | `stage-grid` | `/episodes/:id` | **Live Stage Progress Grid**: Real-time SSE visualization of all processing stages (`probe`, `clean`, `plan-pauses`, `transcribe`, `plan-fillers`, `plan-repeats`, `audit`, `apply`, `assemble`) across each part. |
| **8** | `log-panel` | `log-panel` | `/episodes/:id` | **Real-Time Log Tail**: Live console output streaming stdout/stderr from backend FFmpeg and Whisper subprocesses. |
| **9** | `item-list` | `item-list` | `/episodes/:id/review` | **Edit Plan Items**: Table of pause tightening, filler word, and repeat/redundancy proposals with interactive toggle checkboxes, reason codes, and inline audit validation. |
| **10** | `waveform` | `waveform` | `/episodes/:id/review` | **Interactive Waveform**: High-performance audio waveform display synchronized with plan items (cuts, fillers, and repeat proposals) and audio playback preview. |
| **11** | `review-reapply` | `review-reapply` | `/episodes/:id/review` | **Save & Reapply**: Saves modified edit plans and triggers an intelligent cached re-render where only modified segments are recomputed. |
| **12** | `clips-generate` | `clips-generate` | `/episodes/:id/clips` | **Social Clips Generator**: Automatic candidate extraction from transcripts using sentence boundaries, pause detection, keyword scoring, and optional Claude ranking. |
| **13** | `clips-play` | `clips-play` | `/episodes/:id/clips` | **Clip Preview Player**: In-browser audio player with synchronized sentence-level subtitle display. |
| **14** | `clips-download` | `clips-download` | `/episodes/:id/clips` | **Clip Exports**: Download individual rendered social clip MP3s and time-aligned SRT subtitle files. |
| **15** | `deliverables-download` | `deliverables-download` | `/episodes/:id/deliverables` | **Master Deliverables**: Play and download the final assembled episode MP3 with integrated loudness compliance (-16 LUFS / -1.5 dBTP) and chapter markers. |
| **16** | `deliverables-report` | `deliverables-report` | `/episodes/:id/deliverables` | **Run Report & Audit**: Detailed execution report (`RUN_REPORT.md`) containing per-stage processing timings, seconds removed, and reproducible CLI commands. |

### 4.1 Edit Proposals: Filler Words & Redundancy / Repeat Detection

The dashboard separates destructive cut actions into conservative automatic detections and unapplied proposals:
- **Filler Word Proposals (`plan-fillers`)**: Detects hesitation sounds (e.g. `嗯`, `呃`, `那個`, `就是說`, `然後`) bounded by silence pauses exceeding `filler_pause_threshold_s` and probability exceeding `filler_min_probability`.
- **Redundancy / Repeat Proposals (`plan-repeats`)**: Detects retakes and duplicated spoken sentences close together in time.

#### Redundancy Detection Signal & Mechanics
- **Signal**: Character 4-gram (character n-gram) Jaccard similarity across transcript segments within a sliding time window. It does **not** rely on slow or opaque LLM embeddings, nor does it require word-for-word exact matches.
- **Clustering**: Matching segment pairs are grouped transitively (if A matches B and B matches C, A, B, and C form a cluster). For each multi-segment cluster, the **last chronological segment** is retained as the keeper, and all prior duplicates are emitted as candidate repeat proposals.
- **Fail-Closed Default**: All generated repeat items are created with `kind: "repeat"` and `enabled: false`. They do **not** affect rendered audio unless explicitly reviewed and enabled by the user.

#### Configuration Keys & Tradeoffs (`repeats:` block in profile YAML)
1. `repeat_min_similarity` (default: `0.6`):
   - Jaccard similarity threshold for calling two segments a retake.
   - *Tradeoff*: Lowering catches subtle variations in wording during a retake, but risks flagging distinct sentences that share similar framing phrasing; raising only catches near-verbatim duplicate sentences.
2. `repeat_window_s` (default: `120.0`):
   - Compares segments whose start times fall within this time window (in seconds).
   - *Tradeoff*: Increasing catches retakes separated by long pauses or intervening comments, but increases comparison overhead and risks false positive matches across distinct topic sections; decreasing restricts detection to immediate retakes.
3. `repeat_min_chars` (default: `6`):
   - Minimum character length of a stripped segment to be evaluated.
   - *Tradeoff*: Prevents intentional short emphasis repetitions (e.g. `對對對`, `是的是的`, `好、好`) from being flagged as cuts.

#### False-Positive Risk & Human Review Obligation
> [!IMPORTANT]
> **Deliberate Emphasis vs. Retakes**:
> A podcaster who deliberately repeats a short phrase for rhetorical emphasis will not be flagged if it is short (`repeat_min_chars`) or far apart in time (`repeat_window_s`). However, a **long, deliberate repeated phrase spoken close together in time WILL be flagged** by the character n-gram similarity detector.
> 
> Repeat proposals are purely advisory recommendations. Users **must review repeat proposals in the `/episodes/:id/review` page** before toggling them on, exactly like filler word proposals.

#### Review Page UI Interaction
- **Item List**: Repeat proposals appear with kind `repeat` (localized label `review.repeat`), start/end timecodes, and reason code `repeat:<similarity>`.
- **Waveform**: Outlined in amber (`rgba(245, 165, 36, 0.7)` dashed line when disabled, solid filled band when enabled).
- **Summary Bar**: Displays the count of enabled repeat proposals (`review.repeatSummary`) alongside filler count and projected duration reduction.
- **Audit & Apply**: Toggling repeat proposals (`e` hotkey or checkbox) updates local state. Clicking Save (`s`) calls `PUT /api/episodes/:id/parts/:part/plan`, which runs `audit_plan` to verify keep-span containment and maximum removal limits. Re-applying (`review-reapply`) carves out enabled repeats without extra padding using 15ms crossfades.

---

### 4.2 Configure AI Cut Suggestions (Local CLI)

AI suggestions are opt-in. The server sends the part's transcript to the configured
CLI; with Claude, inference uses your configured Claude provider/account. A successful
request returns suggestions for review, including an empty array when nothing needs
cutting. Requesting suggestions does not write `plan.json`; accepting a suggestion
uses the separate `plan/cuts` endpoint.

#### Setup (PowerShell, from the repository root)

1. Verify the installed executable with `Get-Command claude` and `claude --help`.
   The invocation below was verified with Claude Code **2.1.263**.
2. Run `claude auth status --text` as the same Windows user that runs the dashboard.
   If login is missing or expired, run `claude auth login`, complete browser sign-in,
   then repeat the inference check below. For Anthropic Console billing, use
   `claude auth login --console`. Keep credentials in the CLI's authentication
   store or its supported environment configuration, never in a profile or Git.
3. Create the local profile only if it is absent:

   ```powershell
   if (!(Test-Path profiles/default.yaml)) {
       Copy-Item profiles/default.example.yaml profiles/default.yaml
   }
   ```

   Add the following block to `profiles/default.yaml`, or edit its existing
   `ai_suggest` block. Preserve all other audio settings; do not create duplicate keys.

   ```yaml
   ai_suggest:
     command: ["claude", "-p", "--output-format", "text", "--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"]
     timeout_s: 120
   ```

   `command` is an argument array executed directly, without a shell. Keep the empty
   string after `--tools`: it disables built-in tools. The other flags disable
   configured MCP servers, skills, and saved sessions. `--output-format text` exposes
   the model's JSON answer rather than a CLI metadata envelope. Do not use `--bare`
   for subscription login: this installed version skips OAuth credentials in bare mode.
   If the dashboard cannot resolve `claude`, replace only the first array element
   with the absolute path from `Get-Command claude` in your ignored local profile
   (use forward slashes in YAML double-quoted paths). Restart the dashboard after
   changing its PATH or authentication environment; profile files are read per request.
4. Verify actual inference, since executable discovery and authentication status
   alone do not prove the account can make a model request:

   ```powershell
   @'
   Review this synthetic 20-second podcast transcript for redundant retakes or corrections.
   Reply ONLY with a JSON array of {"start": seconds, "end": seconds, "reason": "short reason"}.
   Reply [] if no cuts are needed.
   [0.00-5.00] Welcome to this episode about growing basil.
   [5.00-12.00] Give the plant sunlight and water when the soil feels dry.
   [12.00-20.00] Harvest a few leaves at a time so the plant keeps growing.
   '@ | & claude -p --output-format text --tools '' --strict-mcp-config --disable-slash-commands --no-session-persistence
   ```

   Use PowerShell 7.3+ so the native command receives the empty argument correctly;
   the server's Python argument array preserves it independently of PowerShell.
   Expected output is a JSON array (`[]` is valid), with exit code 0. If inference
   reports authentication failure, repeat step 2 under the dashboard user. If it
   reports quota, billing, or provider errors, resolve that reported account issue
   and rerun this check before treating setup as complete.

#### Profile precedence and endpoint verification

`POST /api/episodes/{episode_id}/parts/{part_id}/plan/ai-suggest` selects the profile
from its JSON body, e.g. `{"profile":"default"}`; `{}` selects `default`. It does not
infer the profile from the saved plan or the episode's previous pipeline run.
Resolution, relative to the server's working directory, is:

1. `profiles/<name>.yaml`
2. `profiles/<name>.example.yaml` if the local file is absent
3. Built-in defaults if neither file exists (AI disabled)

These are alternatives, not merged layers. Missing keys in the selected file use
built-in defaults. Configuring `default.yaml` does not enable another named profile.
The tracked example keeps the command commented out, so fresh installations remain
disabled. Local `profiles/*.yaml` files are Git-ignored except `*.example.yaml`.

The part must already have `plan.json`, `transcript.json`, and `<part_id>.clean.wav`.
For a prepared part, the endpoint check is:

```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:8765/api/episodes/<episode_id>/parts/<part_id>/plan/ai-suggest" -ContentType 'application/json' -Body '{"profile":"default"}'
```

Expect HTTP 200 with `{"ok":true,"suggestions":[...]}`. Record a hash of that part's
`plan.json` before and after the request (`Get-FileHash`); it must stay unchanged.
An unconfigured profile currently returns 400 before invoking any CLI; CLI execution
or output parsing failures return 502. An empty suggestions list is a successful
response, not a configuration failure.

Local acceptance verification on 2026-09-08 used isolated synthetic audio, transcript,
and plan fixtures with the real configured CLI through FastAPI TestClient: the clean
transcript returned HTTP 200 with `[]`; an immediate correction returned HTTP 200
with a valid cut at 0–2 seconds. Both requests preserved `plan.json` byte for byte.

#### Checking setup before sending a transcript

`GET /api/ai-suggest/status?profile=default` reports whether a profile is ready without
invoking the CLI or a transcript ever leaving the machine: whether a `profiles/<name>.yaml`
or `.example.yaml` file was found (relative to the server's project root -- an unknown
profile name is reported as such, not silently treated as if it were `default`),
whether `ai_suggest.command` is set and well-formed, and whether that command's
executable can be located on `PATH`. A malformed `command` (e.g. a bare string instead
of an argv array -- the historical `list("claude -p")` bug that silently split it into
one-character arguments) is reported in `reasons` rather than raised as a 500, and the
same profile config is what `run` and `plan/ai-suggest` now reject with 400 if it fails
validation. `executable_available: true` is a presence check only: it does not confirm
the CLI is authenticated or that inference will succeed, and the response never includes
the full configured command or anything about credentials.
No real episode audio or plans were changed by that check.

## 5. Translation Contribution Rules

When contributing new user-facing features or modifying copy, follow these strict contribution standards:

### File Structure

All translations live in [`web/src/i18n/messages/`](../web/src/i18n/messages/):
- `en.ts`: Canonical English message catalog. The TypeScript type `MessageKey` is defined directly as `keyof typeof en`.
- `zh-TW.ts`: Traditional Chinese translations.
- `zh-CN.ts`: Simplified Chinese translations.
- `ja.ts`: Japanese translations.
- `ko.ts`: Korean translations.
- `index.ts`: Catalog exports and message resolver.

### Contribution Rules

1. **English is the Source of Truth**:
   - Every new string MUST first be added to [`en.ts`](../web/src/i18n/messages/en.ts).
   - The key name should follow existing namespace dot-notation (e.g. `nav.*`, `status.*`, `tour.step.*`, `review.*`, `clips.*`).
2. **Synchronize All Five Catalogs**:
   - A pull request or change must provide translations in **all five files** (`en.ts`, `zh-TW.ts`, `zh-CN.ts`, `ja.ts`, `ko.ts`).
   - Partial keys or missing translations in non-English catalogs are forbidden by automated tests.
3. **Parameter Interpolation**:
   - Use double curly braces for dynamic variables, e.g. `"tour.progress": "{{current}} / {{total}}"`.
   - Call via `t("tour.progress", { current: 1, total: 5 })`.
4. **Formatting Utilities**:
   - NEVER use raw `.toFixed()` or manual string concatenation for numbers or times in components.
   - Always import and use `formatDecimal()`, `formatCount()`, or `formatMinutesSeconds()` from `web/src/lib/format.ts`.
5. **Desk-Dense Aesthetic Compliance**:
   - Keep labels concise and high-information-density in keeping with the `desk-dense` design system.
   - Avoid verbose explanations where concise tabular labels suffice.
6. **Automated Verification**:
   - Run the test suite before committing:
     ```bash
     npm test
     npm run lint
     npm run build
     ```
   - [`web/test/i18n.test.ts`](../web/test/i18n.test.ts) asserts catalog integrity and fallback mechanics.
   - [`web/test/i18n-rendering.test.ts`](../web/test/i18n-rendering.test.ts) performs server rendering across all 5 locales to verify there are 0 missing keys, 0 unreplaced `{{placeholder}}` strings, and 0 leftover hardcoded strings.

---

## 6. Testing & Quality Verification

To verify the dashboard and all localization/tour capabilities:

```powershell
# 1. Frontend unit & integration tests (vitest)
npm test

# 2. Frontend lint check (ESLint)
npm run lint

# 3. TypeScript & production asset build
npm run build

# 4. Playwright End-to-End smoke suite
npm run e2e

# 5. Backend Python suite (pytest)
.\.venv\Scripts\python.exe -m pytest
```
