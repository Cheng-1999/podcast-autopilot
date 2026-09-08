# Audio Editor

Open an episode, then choose **Audio Editor** (音訊編輯器). Run the episode
first: the editor uses its cleaned WAV, existing plan, waveform peaks and transcript.
The old **Review waveform** entry is merged into this workspace; `/review` links
redirect to `/editor`. AI setup, suggestions, transcript and manual editing share
one draft. Accepting an AI suggestion is undoable and does not save automatically.
AI suggestions and dismissals are now backed up in browser `localStorage`, keyed
by episode, part, profile and source SHA-256. They survive page reloads, tab closure
and server restarts on the same browser/origin (including the same port). Changing
audio does not reuse stale suggestions. Accepted proposals remain archived and
are hidden while a matching enabled cut exists, so Undo or losing an unsaved
draft does not permanently lose the proposal. Storage failures show a warning
and Retry. This is browser-local, not a project-side archive: clearing site data,
private browsing cleanup or changing browsers/host/port can remove or hide it.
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
3. **Render edited preview** renders the entire part with the production renderer,
   including its crossfades and profile settings. The separate preview player uses
   edited time; the waveform and transcript always use source time. Changing the
   draft makes the old preview unavailable until rendered again.
4. **Save** validates and atomically replaces the plan. **Save & apply** also queues
   the existing pipeline to update the episode export. **Download edited WAV**
   downloads the current part preview; it is not the assembled episode MP3.

Shortcuts: Space plays/pauses the source; Ctrl/Cmd+Z undoes; Ctrl/Cmd+Shift+Z
redoes; Delete cuts the selection. Text/number fields keep their normal keyboard behavior.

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
`PUT` at the same URL accepts `{revision, items}` and returns the saved snapshot.
`POST .../editor/preview` accepts the same draft and returns a WAV without saving it.
The server retains canonical source/profile/render settings; clients submit only items.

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
Independent cross-vendor review is pending (the session's agentboard consult
budget was already exhausted).

## Remaining work from the project scan (2026-09-08)

Priority order:

1. Provide a saved-version browser and recovery after closing a tab. Unsaved draft
   recovery now covers reload and Back/Forward in the same tab; full undo history
   remains session-local, and browser Back/Forward is not intercepted by the router.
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
