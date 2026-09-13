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
A project snapshot carries the undo stack too (up to 30 past and 10 future item
arrays), so it is roughly an order of magnitude larger than a snapshot of the
items alone and the per-part budget is spent that much faster. A backup whose
stack would break the 4 MB cap is retried without the stack: the items are
always saved, and only cross-session undo is given up.
In-flight edits before backup confirmation and server-crash termination of
active jobs are not covered by this recovery mechanism.

Update (2026-09-12): undo now survives the session. The in-memory undo stack
holds 200 steps instead of 100, and the newest 30 undo steps plus the newest 10
redo steps travel with the draft: into the tab-local recovery draft, and into
the project draft backup, inside the same content-addressed snapshot and the
same 4 MB cap. **Restore draft**, and **Load into draft** on a project draft
backup, bring that stack back, so Undo keeps working after a reload, a restarted
server, or a different browser. The first Undo after a restore always undoes the
restore itself; the steps behind it are the ones the earlier session took.
A saved plan version carries no stack, and loading one stays an ordinary
undoable edit. A draft that would exceed the size cap is stored without its
stack rather than not stored at all: the items on screen are what must not be
lost, and a stack that cannot be read is dropped the same way.

Each row in the **Edits** list has **Revert**: it restores that row's saved
state (enabled, removal mode, clip gain, fades, splice overrides) from the plan
on disk, as one undoable change. It never moves the span or rewrites the reason,
because those are decisions about audio rather than about the row. A row the
saved plan never had, such as a manual cut or an accepted AI suggestion, and a
row that already matches the saved plan, have nothing to revert to and the
button is disabled.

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

## Workspace layout (2026-09-10)

The editor is one compact workspace instead of a vertical stack of panels:

1. **Header**: one row. Back, Audio Editor, episode title, part selector, then
   Undo, Redo, save state, project-backup state, Save, Save & apply and Reload
   saved plan hard right. Below 760px it wraps into stacked groups.
2. **Transport**: a play/pause button (its accessible name is Play or Pause),
   one clock reading playhead over total length in tabular figures, a hairline
   seek bar, Listen to selection, Time window, Previous/Next window, Zoom to
   selection, and the stereo Source monitor when the part has two channels.
   There is one transport and one clock for the whole workspace; the `<audio>`
   element is still in the page but carries no native controls.
4. **Overview**: a 44px minimap of the entire recording drawn from the existing
   2,000-bucket peaks. Enabled cuts are red ticks along the top, enabled
   protections amber, the pale line is the playhead and the blue rectangle is
   the detail viewport. Click or drag anywhere on it to move the time window.
   Its colours are read from the design tokens, not written into the canvas.
   The thin **Timeline position** slider under it is the keyboard equivalent of
   that drag, and the only other way to move the window.
5. **Timeline**: the detail waveform, unchanged in behaviour and labels.
6. **Selection row**: Start, End, Cut selection, Protect selection from cuts,
   Audition Cut [A], Audition Original [B], pre-roll, post-roll, Crossfade curve.
7. **Item inspector row**: shown only while the selection matches an item. It
   carries the kind and reason, Clip gain (-12 to +12 dB), Fade in and Fade out
   (0.00 to 5.00 s). Auditioning lives in the selection row and in the Queue and
   Edits rows, not here. Moving the selection by any manual route (waveform
   drag, Start/End fields, a transcript word, `[` or `]`) releases the pinned
   item, so clip gain and fades always edit what is selected now.
   - **Join strip**: for a selected cut, filler or repeat only, one line under
     the fades reads `Join: -32 ms / +18 ms · gap 200 ms (room tone) · xfade
     25 ms qsin` with the splice engine's own rules in its title, and next to it
     Gap (ms), Crossfade (ms) and Snap write `item.splice` on that item. The
     line is a preview of the current draft, asked for 500 ms after the last
     edit and only for the selected item; moving to another cut cancels the
     request in flight. Nothing is asked for while a save, render or audition
     holds the episode edit lock: the strip waits and previews once the lock
     clears. A preview that failed reads in red and is announced, never as one
     more muted line. The numbers stay on screen while the next preview for the
     same cut is in flight, and clear the moment the selection moves.
     Snap is checked when the item has no override, which means "use the
     profile's policy"; unchecking it writes `snap: false`. Emptying Gap or
     Crossfade clears that one override and leaves the others; a typed value is
     held to the range the field advertises (gap 0-2000 ms, crossfade
     0-500 ms), the same range the server audit accepts. The three overrides are
     plan data like any other edit: undoable, and unsaved until Save.
8. **Shortcut chips**: one `kbd` chip per shortcut with its action, right
   aligned under the selection row.
9. **Main grid**: transcript on the left, tabbed inspector on the right.

The inspector tabs are **Queue** (autopilot decisions), **Edits** (the cut and
proposal list), **AI** (AI suggestions and AI review history), **Versions**
(saved versions and project draft backups), **QC** (audio measurement) and
**Preview** (render, play and download the edited WAV, and the cut list). They
are real ARIA tabs
with `aria-selected`; the active tab is remembered per browser tab in
`sessionStorage` under `autopilot.editor.tab` and defaults to Queue. Below
760px the grid stacks into one column and the tab strip wraps; there is no
horizontal scrolling at 390px.

## Transcript-driven editing

The transcript pane is an editing surface, not a read-only list. When the
transcript carries word timings each word is its own span; otherwise the whole
segment is one span and everything below still works at segment resolution.

- Click a word to move the playhead there and select that word.
- Drag across words, or shift-click a second word, to select from the first
  word's start to the last word's end. The waveform selection follows, so
  **Cut selection** and Delete remove exactly what you read.
- Words inside an enabled cut, filler or repeat are red and struck through
  (`.tx-cut`); words inside a disabled proposal are amber with a dotted
  underline (`.tx-proposal`); words inside enabled protection have an amber
  background (`.tx-protect`).
- A word is marked only when the edit covers at least half of it, because
  Whisper starts a word 0.2-0.4 s before the audible onset and an edit that
  clips that lead-in removes no speech.
- Pause cuts (`reason` starting `pause `) never mark words at all: `plan-pauses`
  only shortens silence between words, and its guard and minimum segment length
  keep speech out of the cut.
- Word text is rendered exactly as transcribed. Whisper carries the separator
  inside the token (`" career"`) and Chinese has none, so the pane inserts
  nothing of its own.
- Clicking a marked span selects that item, which opens the item inspector row;
  clicking an unmarked word releases it again.
- Words are keyboard reachable: Tab to a word, Enter or Space selects it, and
  Shift+Enter extends the selection from the anchor word.
- The word under the playhead is highlighted and scrolled into view, except for
  three seconds after you scroll the pane yourself.
- Playhead and window stay together: clicking a word outside the zoomed window
  centres the window on it, playback turns the page when the playhead reaches
  the window edge, and moving the window yourself (minimap, Previous/Next
  window, Timeline position, Zoom to selection) scrolls the transcript to the
  window start and stops playback from stealing the view for three seconds.
- The search box navigates, it does not filter: the whole transcript stays on
  screen, every occurrence is highlighted (`.tx-hit`, the current one
  `.tx-hit-current`), the counter reads `3 / 17`, and Next/Previous, Enter and
  Shift+Enter cycle through the hits, each jump scrolling the pane and moving
  the playhead, the window and the selection to that occurrence. A new query
  starts at the first hit after the playhead; Escape clears it. Nothing here
  changes the plan.

## Editing walkthrough

1. Select audio on the waveform, in the transcript, or by typing exact start and
   end seconds (0.01-second steps). Drag either green waveform edge to refine.
2. **Listen to selection** auditions the cleaned source. **Cut selection**
   changes only the draft. Undo/redo covers manual cuts, filler and repeat
   decisions, protections, clip gain and fades.
3. **Splice-only A/B auditioning** renders a localized window around any cut or
   selection instead of the whole recording. **Audition Cut [A]** plays the
   splice with the cut applied and the crossfade in place; **Audition Original
   [B]** plays the untouched audio over the same window. Pre-roll and post-roll
   are configurable from 0.1 s to 5.0 s (default 1.5 s).
4. The **Crossfade curve** applies to the whole part: `tri` (linear), `qsin`
   (equal power), `esin` (exponential), `log` (logarithmic), `hsin` (half sine).
   It is written into the FFmpeg acrossfade filter graph on render and export.
   Because it is exported audio, changing it counts as an unsaved change on its
   own: Save becomes available, the status reads Unsaved, the navigation and
   close guards warn, and the browser and project draft backups carry it. A
   draft written before render settings joined the draft identity restores with
   the saved plan's own curve.
5. **Preview tab, Render edited preview** renders the entire part with the
   production renderer, including its crossfades and profile settings, as a
   background job. The preview player uses edited time; the waveform and
   transcript always use source time. Changing the draft marks the preview out
   of date until you render again. **Download edited WAV** downloads that part
   preview, not the assembled episode. See Preview and export jobs below.
6. **Save** validates and atomically replaces the plan. **Save & apply** also
   queues the existing pipeline to update the episode export. **Export part**
   renders only this part's edited WAV and its receipt.

Shortcuts: Space plays/pauses the source; Ctrl/Cmd+Z undoes; Ctrl/Cmd+Shift+Z
redoes; Delete cuts the selection; `[` and `]` set the selection start and end
to the playhead; Shift+A and Shift+B audition the cut and the original splice.
Text, number and select fields keep their normal keyboard behaviour.

## Preview and export jobs

**Render edited preview** submits the draft with `Prefer: respond-async` and the
server answers with a job id; the browser follows that job over the existing
event stream and falls back to polling `GET /jobs/{id}` when the stream drops.
While it runs the Preview tab shows a thin progress bar, the percent in tabular
figures, and **Cancel render**, which ends the job and writes nothing. The same
render also gets its own row in the status bar — `Rendering <part> NN%` with a
**Stop render** button that ends the very same job — so a render stays visible
and stoppable from any page, not only from the Preview tab. A long part stem is
clipped there and kept in full in the row's tooltip. A finished
preview is loaded into the player from its own media URL, so nothing is held as
a blob in the browser and the file can be played with Range requests. A server
that does not understand the async header still answers with the WAV in the
response; that path is unchanged and the same button handles both.

**Export part** in the header renders `<part>.edited.wav` and its receipt from
the saved plan. It never sends the draft, so it is enabled only when a plan is
loaded and there is nothing unsaved; save first. It reports progress in the same
place as a preview, and it can be cancelled the same way. When it finishes, the
QC tab drops the measurement it had taken of the previous file and re-reads the
joins the export just wrote, the episode record is refreshed so **Check export**
becomes available, and a status line names the time the export finished and how
many joins were flagged. A failed or cancelled job is announced in the Preview
tab, never silently.

Cancelling is a real stop, not a hidden one: the job ends, the partial file is
removed by the server, and the editor returns to the state it was in. A cancel
the server refuses, and a job whose status reads keep failing, both end the wait
and say why instead of leaving the progress bar up: **Render edited preview**,
**Export part** and **Save & apply** come back without a page reload.

## Removal mode: cut or mute

Cuts, filler proposals and repeat proposals carry a removal mode. **Cut** removes
the span and joins what is left. **Mute** keeps the span's duration and replaces
its audio with room tone, so nothing downstream moves in time: chapter points,
clip timings and anything else measured against this part stay where they were.
Select a removable item and use the **Cut / Mute** toggle in the inspector row;
it is one undoable change and counts as unsaved like any other edit. A muted item
shows a `MUTE` badge in the Edits list and its words are grey and struck through
in the transcript rather than red. Queue rows carry the same choice as a compact
select beside **Accept**, defaulting to what the autopilot decision recorded, so
accepting a proposal as a mute is one click. **Accept all auto** sends each row's
mode with it, so a bulk accept is the same decision as accepting the rows one by
one, and one undo takes the whole batch back.

## A cut that absorbs the cuts it covers

On a real part almost every thirty-second span already contains a pause cut, so
a larger removal used to be impossible without first restoring every small cut
inside it. A new removal now supersedes them. Given the range you selected, the
enabled cuts wholly inside it are removed from the plan and their ids are
recorded in the new item's reason as an `absorbs:` suffix; an enabled cut that
only partly overlaps is trimmed to the part outside the range, and a remainder
shorter than 10 ms is absorbed rather than left as an unjoinable sliver. Filler
and repeat proposals are carved with the keeps around them, and one whose audio
lies entirely inside the range is dropped from the plan: the same removal carved
the keep out from under it, and the apply-stage audit refuses a filler or repeat
item that sits inside no keep span whether it is enabled or not. Disabled cuts
inside the range are dropped, since
their audio is covered anyway. The whole thing is one undoable change, so one
Undo brings the removal and every cut it swallowed back together, and the status
line under the header says how many smaller cuts it took with it.

Two refusals are unchanged. A range overlapping enabled protected audio is
refused with the protected-region message: protection is the human saying no. A
range overlapping a **fade** is refused as an overlap, because a fade is not a
removal and has nothing to absorb. A **mute** never absorbs anything either: it
keeps the timing of the span it covers, so overlapping an enabled cut is still
refused. The apply-stage audit remains the gate; the frontend and the manual-cut
endpoint apply the same rule, so a cut made in the browser and the same cut made
through the API produce the same plan.

## Episodes (Episodes tab)

One recording can become several episodes. Edit it once, then mark where each
episode begins: a split point is a source time, an episode number and a title.
The first episode always starts at 0 and takes the manifest's own number and
title; each split starts a new episode that runs to the next split or to the end
of the part.

The **Episodes** tab, between Edits and AI, lists one row per episode: the
number, the title, the source range and the length that range will have once the
enabled cuts inside it are gone. **Add split at playhead** inserts a split where
the playhead is, numbered one past the highest episode the recording currently
produces and with an empty title to fill in on the spot. A split the plan left
unnumbered -- what `podcast_autopilot splits ... --at 33:00` writes when
`--episode` is not given -- reads as one past the episode before it, the rule
the plan documents, so the browser never shows a blank or a broken number. The
number and the title of every split row are edited in place and are committed
when you leave the field or press Enter, so typing a title is one undo step
rather than one per keystroke. A number another episode already carries -- the
manifest's own included -- is refused with a message, because two episodes with
one number assemble to the same file and one would overwrite the other. **Remove split** takes a split back; the first row belongs to the
manifest and has neither control. Clicking a row's range moves the playhead and
the waveform window to that episode. The editorial pass offers the same thing
from the other end: every structure boundary it found carries a **Split here**
button.

A split is refused when it falls outside the recording, lands within 30 seconds
of another split, or sits inside audio that an enabled cut removes or that a
protected region covers; the message names the plan item it collided with. An
item's first sample counts as inside it and its last boundary does not, exactly
as the server reads the same rule -- so a split placed on a cut's start, which
is where clicking that cut row puts the playhead, is refused here rather than on
save. The
server validates the same rules on save and answers 422 naming the split.

Splits share the undo stack with the items, so Undo and Redo walk cuts and
splits together, an added or renamed split counts as an unsaved change, and the
splits travel with the tab draft and the project backup exactly as the items do.
Splits are drawn as a white dashed vertical rule with the episode number on the
minimap and the detail timeline, and as a titled rule in the transcript. The
Deliverables page lists one row per episode with its MP3, chapters and receipt
once the pipeline has assembled them; a run without splits still shows the one
row that `final_mp3` points at.

## Cut list export

The Preview tab offers **Download cut list (JSON)** and **Download cut list
(EDL)** beside the WAV download. Both are plain links to the server, which builds
the list from the saved plan, so what they contain is the saved decisions, not
the unsaved draft. JSON carries the requested and refined boundaries per removal;
the EDL is CMX3600 at 25 fps with the cut ids in its comments. Muted spans are
listed as mutes, never as removals. The links are always live and always
describe the last save: with an unsaved draft on screen they are one save behind
it, and nothing in the UI says so yet.

## Autopilot queue (Queue tab)

**Run autopilot** tiers the current proposals into auto, needs review and
rejected, writes `autopilot.json` for the part, and **writes a new `plan.json`
over the saved plan**: the run is a server-side save, not a draft-only
operation. The previous revision is moved into `editor-history/` and is
reachable from the Versions tab, and any other session holding the old revision
will get a 409 on its next save. Because of that the button always asks for
confirmation, whether or not the draft is dirty, and the prompt says what is
replaced. The returned plan becomes the draft as one undo step, so a single
**Undo** returns to the pre-run draft, and the browser recovery draft is left
in place. **Run with fresh AI review** is offered only when an AI suggest
command is configured and available.

Each row is a fixed six-column grid so a queue scans downward: time range,
kind, reason (one line, full text on hover), confidence as a flat bar and a
number, the review consensus badge when there is one, then A, B and **Accept**
or **Skip**. Tier rules, missing-decision notes and reviewer votes sit in the
collapsed block under the row; a tier with no rows is not rendered at all.
When the splice guard analysed the candidate, that block also carries the join
it predicts: the refined span, the gap it would need and where the gap comes
from, the crossfade, and any flags the guard expects. These are predictions made
before any render, not measurements, so they never carry a score; a decision
recorded before the guard existed, or a run with `autopilot.join_guard: false`,
simply has no such line.
Accept enables that item in the draft as one undoable step; **Accept all auto**
enables every still-disabled auto-tier item that has not been skipped, in a
single step.

**Skip** is a durable decline, not a per-tab hide. It PATCHes
`.../editor/autopilot/declined` with the current plan revision, and a later
autopilot run tiers a declined candidate no higher than needs review. A
declined row shows **Declined** and an **Undecline** button under *Show
skipped*. Declines recorded by another session arrive with the autopilot record.
When the PATCH fails, including a 409 from a stale revision, the skip stays in
this browser (`sessionStorage` key `autopilot.queue.skipped:<episode>:<part>`)
and an alert says it was not written to the project.

A decision can carry `item_id: null` when the tier engine rejected the candidate
before it reached the plan, because it overlapped protected audio, an existing
cut or a pause cut. Those are listed under rejected with their time, reason and
consensus, and with no Accept and no A/B: select the range from the row and use
the selection row's audition buttons instead.

Apart from the run itself, nothing in this tab writes to the plan until you
Save: accepting a decision leaves the editor Unsaved, and Undo restores the
previous decision.

Proposals with no autopilot decision yet are still listed under needs review,
with confidence read from the proposal reason using the same rule as the
backend, so the queue is useful before the first run.

### Editorial pass

The Queue tab opens with an **Editorial pass** block above the tiers: what the
AI makes of this episode, so the reading comes before the approving. It is
on-demand because it costs inference, and it is never part of a pipeline run.

**Analyze episode** sends, for this part only: the episode title, part, duration
and language, the chosen style (`minimal`, `natural` or `tight`), the whole
transcript with its word times, and the constraints the audit already enforces
(removal limit and protected ranges). It does not send audio, and it does not
send your unsaved draft. The button confirms first, naming the provider the
profile is configured to call (or "the configured AI CLI" when the server names
none) and saying that the transcript goes to it. While the draft is dirty the
confirm also says the saved plan is not touched by the analysis, because it is
not: the pass writes an immutable run record and nothing else.

Nothing in the block is automatic.

- The **summary** and the **structure** list are reading material. Clicking a
  structure row moves the selection and the playhead to that section.
- **Worth keeping** marks offer **Protect**, which adds a protected region to
  the draft as one undoable step. It is a draft edit like any other: Undo
  reverses it, Save writes it, and a conflict with an enabled cut reports the
  same overlap or protected-audio message a manual protect does.
- **Check before publishing** flags seek to the claim. They never become edits.
- **Chapter points** offer one action, **Use as chapters**, which copies the
  list to the clipboard as JSON. It does not write the episode manifest; a
  human pastes it in. The dashboard's own LAN address is plain HTTP, where a
  browser has no clipboard API at all, so when the copy cannot happen the same
  JSON is printed into a selectable read-only box under the header instead.
  Either way nothing is written. The notice and the box clear on the next
  draft change.
- Marks that failed validation are folded into a **dropped** block with the
  reason each one was dropped, so a thin result is legible rather than silent.
- A mark of a kind this build has no group for is listed under **Other marks**
  with its kind and reason, so a newer backend never hides work from you.

Cut and tighten marks do not appear in the block at all. They become ordinary
plan proposals, go through the same reviewers, and arrive in the tiers below
with a `CUT` or `TIGHTEN` badge and the mark's severity as one to three ticks.
They are accepted, skipped and audited exactly like every other candidate. The
block prints how many the run produced, and refetches the tier board after a
run, so a pass that found several never reads as a pass that found none.

In the transcript pane, a keep mark opens with a faint green rule on its first
word and tints the words it covers; a structure boundary is a hairline with the
section name above the segment it starts. Both are decoration over the text: no
mark changes what is cut, and cut, proposal and protected marks keep their own
appearance unchanged.

The AI tab still holds the older, narrower prompt under **Quick cut
suggestions**: bare spans, no summary, no structure.

## Audio QC (QC tab)

**Check source** measures the cleaned source; **Check export** measures the
saved export and stays disabled until one exists. A rendered browser preview is
never that file, so it does not enable the button. Neither button changes audio,
and nothing is measured until you ask. The table lists integrated loudness, true
peak, loudness range, sample peak, RMS, clipped samples and DC offset with the
profile target and a pass/fail dot; loudness range, sample peak and RMS are
advisory. An amber DC offset reads as a warning, never as a failure: the dot and
the words say the same thing. Long silence spans are listed and clickable: choosing one moves the
selection and the playhead to that span. Export freshness reports `current`,
`stale` with the mismatching inputs, or `unverified` when there is no receipt.

### Loudness over time

**Measure loudness** runs a second measurement pass over the whole part and
plots it: short-term (3 s) as the primary line, momentary (400 ms) muted behind
it, the integrated target on a blue rule inside its plus/minus 2 LU band, and
every window whose true peak went over the ceiling as a red tick on the time
axis. The chart is flat by design: 1 px lines, gridlines at 8 % opacity, no fills
under the data (the plus/minus 2 LU band behind the target rule is the one tinted
area). Its own source select chooses the cleaned source or the saved export, and
the export option stays disabled until an export exists. Nothing is measured on
mount and nothing rides along with a QC check: this is a separate ffmpeg pass,
cached per file so a second press is free. Under the chart a four-cell mono stat
row reads integrated, loudness range, max true peak and the delta from target,
followed by how many measured windows went over the ceiling — every window, not
the ticks, which collapse a run of overshoots that share a pixel column into one
mark. Clicking the chart moves the playhead to that second while the cleaned
source is the measured file; a chart measured on the export does not seek,
because the exported timeline is the source minus every applied cut and the
transport plays the source. When the output is mono and the run compensated for
dual-mono measurement, the panel says so beside the target it used.

### Joins

The **Joins** list is evidence from the last export, not a new measurement: it
reads the joins the render receipt recorded and is there before any check is
run. Joins with a flag or a score below 0.60 come first, because they are the
ones to listen to; the rest follow in timeline order. Each row carries a 60px
score bar with the score beside it, an amber dot titled with every flag on that
join, and a click that selects the cut on the waveform and auditions it with the
cut applied. The receipt outlives the plan, so a join whose cut is no longer in
the draft still lists and still seeks, but auditions nothing. A join with a flag
is amber whether or not it was scored. A join measured before any score exists
reads as not scored, the line about the last export's scores is hidden while
nothing on the list has one, and a part that has never been exported says so
instead of listing anything. Queue
rows carry the same score in muted mono after the confidence gauge, with the
same amber dot when the join was flagged.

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
- Preview renders are job output on the server, kept as the newest few per part
  and served through the media endpoint. The browser holds no blob for them; the
  synchronous fallback path still returns a blob that this tab owns and revokes.

## API

`GET /api/episodes/{episode}/parts/{part}/editor` returns `{plan, revision}`.
`PUT` at the same URL accepts `{revision, items, render}` and returns the saved snapshot.
`POST .../editor/preview` accepts the same draft and returns a WAV without saving it.
`POST .../editor/splice-preview` accepts `{draft, cut_id, cut_start_s, cut_end_s, pre_roll_s, post_roll_s, mode: "cut"|"original", render}` and returns localized audition WAV audio.
`pre_roll_s`/`post_roll_s` are validated to 0.1–5.0 s (422 outside that range, no silent clamp); `mode` and
`crossfade_curve` are closed sets and also 422 on an unknown value.
`GET .../plan/ai-suggest/runs` lists historical multi-CLI proposal and review runs with provenance.
`GET .../plan/ai-suggest/runs/{run_id}` retrieves detailed candidate decisions and reviewer votes.
`GET .../parts/{part}/qc?variant=source|edited` evaluates EBU R128 loudness, true peak, clipping, DC offset,
silence spans and export freshness; the QC tab calls it only on demand.
`POST .../editor/autopilot` accepts `{revision, profile, run_ai}` and returns `{plan, revision, autopilot}`;
`GET` at the same URL returns the latest autopilot record or 404 (read-only: it does not take the edit lock).
`PATCH .../editor/autopilot/declined` accepts `{revision, declined}` and returns the updated record; the
declined keys are plan item ids or `ai:<start>-<end>` ranges, and a later run tiers them no higher than
`review`. The Queue tab uses all three.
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
2. Limit a preview to the selected splice. Whole-part preview and export now run
   as cancellable jobs with progress, but there is still no way to ask for only
   the span being worked on.
3. Remove unused legacy Review implementation after migrating its remaining unit
   coverage. It is no longer a reachable application screen.
4. Add per-region gain/fades and processing bypass/A–B controls. The existing
   denoise, compressor and loudness engine is currently mostly profile-driven.
5. Move rendering/transcription jobs into stoppable processes with persistent
   job state. Heartbeats and progress are now present, but the worker remains
   thread-based, with abandoned work protected rather than forcibly terminated.

These are open engineering items, not promises of completed functionality.
