# Audio Editor

## Source-channel audition

Stereo recordings offer **Source monitor only · exports unchanged**: Stereo,
Left → both ears, or Right → both ears. Solo duplicates one source channel to
the two monitoring outputs without summing in the other channel or boosting its
amplitude. Mono recordings do not show an unavailable second-channel control.
This affects only source playback; edited previews, exports, and saved plans are
unchanged. The choice resets when leaving the part.

Architecture decision: use a browser-only splitter/gain/merger routing matrix,
not rendered temporary solo files or edits to the plan. This permits immediate
audition and keeps monitoring separate from production processing. Mode changes
use a short gain transition; context creation/resume follows user interaction.
The [Web Audio specification](https://www.w3.org/TR/webaudio-1.0/) defines the
channel-routing primitives. Chromium tests execute the production routing code
with known channel samples and verify each output sample in all three modes.
Hardware listening and other-browser qualification remain pending.

## Editing and recovery

Unsaved edits are backed up to the project after 1.5 seconds without another
edit, in addition to immediate tab-local recovery. Wait for **Draft backed up to
project** before closing; offline/failed requests keep the local draft and show
Retry. New edits return the indicator to pending. Backups are not Save/Apply.
Open **Saved versions → Project draft backups** to recover after closing a tab,
changing browser, or restarting the server. Loading is undoable and does not
overwrite the saved plan. Drafts exceeding editorial removal limits are retained
for repair but cannot bypass normal Save/Preview audits.

Architecture decision: immutable, content-addressed snapshots in
`out/<episode>/parts/<part>/editor-drafts`, not a shared latest-draft file.
Concurrent tabs retain different snapshots; identical content deduplicates.
Writes are revision-checked and atomically replaced after flushing to disk.
Limits are 4 MB per snapshot and 1000 snapshots/256 MB per part; nothing is
automatically deleted. Limit failures require archiving old backup files.
Full undo stacks, in-flight edits before backup confirmation, and server-crash
termination of active jobs are not covered by this recovery mechanism.

Open an episode, then choose **Audio Editor** (音訊編輯器). Run the episode
first: the editor uses its cleaned WAV, existing plan, waveform peaks and transcript.
The old **Review waveform** entry is merged into this workspace; `/review` links
redirect to `/editor`. AI setup, suggestions, transcript and manual editing share
one draft. Accepting an AI suggestion is undoable and does not save automatically.
Every cut now has a **Cut audio (uncheck to restore)** toggle, including cuts
loaded from a saved plan. Restoration and re-enabling participate in Undo/Redo
and require Save. Restoring the last cut also restores its gap in explicit-keep
plans; contiguous source ranges are joined without an artificial crossfade.
After restoring a cut, select a smaller range and choose **Cut selection** to
revise it. Unselected portions stay restored; Undo recovers the original decision.
Active cuts and fades still block overlapping cuts. A plan configured with
`render.crossfade_ms: 0` now renders hard splices without a forced 1 ms overlap.

**Saved versions** lists archived edit decisions (20 per page), with archive time,
short revision hash, and enabled-cut count. **Load into draft** is read-only on
the server: preview the result, Undo it, or explicitly Save to make it current.
Unsaved work prompts for confirmation before loading another version. Restore
checks archive integrity, the current revision, source audio, and edit validity.
Different-source and damaged versions cannot be loaded. Saving a restored draft
archives the previous current plan, so restoration does not erase that version.

Architecture decision: restore item decisions into the current source/profile/
render settings, rather than blindly replacing the complete historical plan.
This preserves current processing configuration and passes normal save/audit
gates; reproducing historical DSP settings requires a future full project-version
workflow. Archive times indicate when versions were archived, not original edit
creation times. History currently covers saves made through this editor, not
every legacy pipeline write; browser-only drafts are not server history.
AI suggestions and dismissals are now backed up in browser `localStorage`, keyed
by episode, part, profile and source SHA-256. They survive page reloads, tab closure
and server restarts on the same browser/origin (including the same port). Changing
audio does not reuse stale suggestions. Accepted proposals remain archived and
are hidden while a matching enabled cut exists, so Undo or losing an unsaved
draft does not permanently lose the proposal. Storage failures show a warning
and Retry. New AI responses are also saved atomically in
`out/<episode>/parts/<part>/ai-suggestions/<fingerprint>.json` before returning
to the browser. The fingerprint includes source SHA-256, profile and transcript.
When there is no browser backup, the editor retrieves this project-side copy,
including after a server restart or changing browser/port. Browser dismissals
take precedence locally; they are not synchronized between browsers.
Only suggestions generated after this update can be backed up; previously lost
in-memory suggestions cannot be recovered. Accepted edits still require Save.

Recordings longer than ten seconds open at a 10-second detail view. **Time window**
offers 2, 5, 10, 15, 30 and 60 seconds or the complete recording. **Previous/Next
window** moves by one visible interval; **Zoom to selection** focuses on a cut.
Detail views show each WAV channel independently (Left/Right for stereo, Mono for
one channel), at the same amplitude scale. Selection, playback and cuts remain
linked across channels; this is not independent per-channel editing. The full
recording overview above 120 seconds remains explicitly labelled combined.

Update (2026-09-09): new cleanup renders preserve mono/stereo through all three
denoising paths, with channel counts and sample rate recorded in the receipt.
Existing cached cleaned EP5 audio remains mono and correctly displays one lane.
Cleanup caches were deliberately not invalidated: source fingerprints anchor
saved human edits. Do not force reprocess a curated episode without a backup;
an explicit versioned reprocess/migration workflow remains required. Inputs
with more than two channels are rejected rather than silently downmixed.
Windows of at most 120 seconds read actual PCM WAV samples through HTTP byte
ranges instead of stretching the 2,000-bucket overview. Dark peaks retain
transients; the lighter RMS layer shows average energy. Stereo channels are
not summed, so opposite-phase material does not disappear. Amplitude stays fixed-scale:
dense/loud passages can genuinely look filled; the editor does not invent gaps.

1. Drag across the waveform to select a range. Drag either green edge to refine it,
   or enter exact start/end seconds. Number inputs support 0.01-second steps.
2. **Listen to selection** auditions the cleaned source. **Cut selection** changes
   only the draft. Undo/redo includes manual cuts and filler/repeat decisions.
3. **Splice-only A/B auditioning**: Audition a localized window around any cut or selection
   without rendering the full recording. **Audition Cut [A]** previews the splice with cut
   removed and crossfade applied. **Audition Original [B]** previews the uncut original audio
   over the exact same window. Configurable pre-roll and post-roll durations (0.1s to 5.0s,
   default 1.5s) allow precise verification of splice transparency.
4. **Clip gain and crossfade curves**: Select any cut or segment to adjust individual
   **Clip Gain** (-12 dB to +12 dB), **Fade In** (0.00s to 5.00s), and **Fade Out**
   (0.00s to 5.00s) in the contextual item inspector. The global **Crossfade curve** dropdown
   supports `tri` (linear/triangular), `qsin` (quarter-sine), `esin` (exponential), `log`
   (logarithmic), and `hsin` (half-sine) with immediate rendering into FFmpeg acrossfade filter graphs.
5. **Render edited preview** renders the entire part with the production renderer,
   including its crossfades and profile settings. The separate preview player uses
   edited time; the waveform and transcript always use source time. Changing the
   draft makes the old preview unavailable until rendered again.
6. **Save** validates and atomically replaces the plan. **Save & apply** also queues
   the existing pipeline to update the episode export. **Download edited WAV**
   downloads the current part preview; it is not the assembled episode MP3.

Shortcuts: Space plays/pauses the source; Ctrl/Cmd+Z undoes; Ctrl/Cmd+Shift+Z
redoes; Delete cuts the selection; 'A' auditions cut splice; 'B' auditions original uncut audio.
Text/number fields keep their normal keyboard behavior.

## Data and concurrency

- Original audio is never overwritten by the editor.
- Each save requires the SHA-256 revision returned when loading the plan. A stale
  revision returns HTTP 409 and leaves the draft visible. Reloading requires
  confirmation when there are unsaved changes.
- Previous saved plans are retained in `out/<episode>/parts/<part>/editor-history/`.
  Undo history is currently limited to 100 in-memory changes per editor session.
- Unsaved items are backed up in this browser tab's session storage. Reloading or
  navigating away and returning offers Restore, Download JSON, and Discard.
  Restoration requires the original plan revision and audio hash to match. A
  changed plan/audio keeps the backup available for download but blocks restoration.
  Saving clears the backup. Closing the tab can remove it; use Save for permanent
  storage. Other tabs keep independent drafts. Storage failures show a warning
  and retry action. Unreadable/unsupported backups are preserved for raw JSON
  download until explicitly discarded; they are never automatically overwritten.
- Server-side editing reservations exclude background jobs, deletion and writes
  from legacy plan endpoints. Separate CLI processes do not share this lock;
  avoid running the CLI against an episode while editing it in the dashboard.
- Existing audit rules still apply, including the profile's removal limit.
- Preview files are temporary and removed after the response is sent. The browser
  holds the preview as a blob until replaced or the editor closes.

## API

`GET /api/episodes/{episode}/parts/{part}/editor` returns `{plan, revision}`.
`PUT` at the same URL accepts `{revision, items, render}` and returns the saved snapshot.
`POST .../editor/preview` accepts the same draft and returns a WAV without saving it.
`POST .../editor/splice-preview` accepts `{draft, cut_id, cut_start_s, cut_end_s, pre_roll_s, post_roll_s, mode: "cut"|"original", render}` and returns localized audition WAV audio.
`GET .../plan/ai-suggest/runs` lists historical multi-CLI proposal and review runs with provenance.
`GET .../plan/ai-suggest/runs/{run_id}` retrieves detailed candidate decisions and reviewer votes.
`GET .../parts/{part}/qc` evaluates EBU R128 loudness, true peak, clipping, DC offset, and silence spans.
The server retains canonical source/profile settings; clients submit items and optional render overrides.

## Verification

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_editor.py -q
cd web
npm.cmd run build
npx.cmd playwright test --config editor.playwright.config.ts
```

The browser test uses mocked episode APIs and synthetic WAV data on port 8789.
Backend tests separately exercise actual FFmpeg rendering, stale/invalid writes,
saved-plan undo, preview cleanup and exclusion of legacy writes.

Deployment note (2026-09-08): the running service on port 8766 still ignores the
new `/peaks` window parameters. The editor now uses its existing media Range
endpoint directly, verified with real EP5 audio; no backend restart is required.
Reads are limited to a 64 KiB header and a maximum 64 MiB/120-second interval;
16/24/32-bit PCM and 32-bit float RIFF WAV are supported. Unsupported headers,
incomplete responses, and failed requests show Retry, never stretched overview
blocks. RF64 and unusually large metadata headers are not currently supported.
Independent cross-vendor review is pending. The configured agentboard path
currently points to a missing temporary smoke-test directory; earlier consult
quota exhaustion is a historical observation, not current worker status.

## Protected source regions

Select a range and choose **Protect selection from cuts**. Amber regions are
no-cut annotations, not extra audio tracks. Protection is undoable and can be
disabled in the edit list. Save commits it to the project; draft backups also
retain it. Restore overlapping cuts before protecting their audio.

The design stores protection alongside edit decisions so server validation,
manual/AI acceptance and rendering share the same constraint. A display-only
lock would not protect CLI renders. Enabled cuts, fillers and repeats may not
overlap protected audio; rendering also rejects filler padding that reaches it.
Same-source automated replanning carries protection forward and disables
conflicting automatic cuts. Reprocessing clean audio is blocked while enabled
protections exist; explicitly review/disable them first. Disabled protections
are discarded when the source changes because their coordinates are obsolete.

Protection prevents removal, not EQ, loudness processing or crossfade mixing.
Loading an older version is an explicit replacement of draft decisions and can
replace protections too; review it before saving. Older application versions
reject the new `protect` item kind—do not downgrade a protected project.

## Remaining work (updated 2026-09-10)

Priority order:

1. Persist full undo history and add backup retention/management controls.
   Project draft snapshots and saved-version browsing are implemented, but
   browser Back/Forward is not intercepted by the router.
2. Make previews asynchronous, cancellable and limited to the selected splice.
   Current whole-part rendering and browser blob downloads can be expensive for
   long recordings; they use an HTTP request rather than the job-progress UI.
3. Remove unused legacy Review implementation after migrating its remaining unit
   coverage. It is no longer a reachable application screen.
4. Add per-region gain/fades and processing bypass/A–B controls. The existing
   denoise, compressor and loudness engine is currently mostly profile-driven.
5. Move rendering/transcription jobs into stoppable processes with persistent
   job state. Heartbeats and progress are now present, but the worker remains
   thread-based, with abandoned work protected rather than forcibly terminated.

These are open engineering items, not promises of completed functionality.
